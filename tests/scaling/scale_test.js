// Replica scaling 0 -> N -> 0 and night requests to switched-off pools (006 T011); scenarios are in README.md.
import http from 'k6/http';
import exec from 'k6/execution';
import { check, sleep } from 'k6';
import { Counter, Rate } from 'k6/metrics';

const env = __ENV;

function required(name) {
  if (!env[name]) throw new Error(`${name} is required, see tests/scaling/README.md`);
  return env[name];
}

function positive(name, fallback) {
  const value = Number(env[name] || fallback);
  if (!(value > 0)) throw new Error(`${name} must be a positive number`);
  return value;
}

const BASE_URL = required('BASE_URL');
// replica counts come from Prometheus only, so the run does not depend on Datadog
const PROMETHEUS_URL = required('PROMETHEUS_URL');
const SCENARIO = env.SCENARIO || 'cycle';
const NAMESPACE = env.NAMESPACE || 'models';
const MODEL = env.MODEL || 'code';
const DEPLOYMENT = env.DEPLOYMENT || 'deepseek';
const FALLBACK = env.FALLBACK || 'qwen-shared';
const STAGE = positive('STAGE_SECONDS', 120);
// longer than the KEDA cooldown of 30 minutes
const IDLE = positive('IDLE_SECONDS', 2100);
const WAIT = positive('WAIT_SECONDS', 1200);
// longer than the drain of a stopping replica
const TIMEOUT = env.TIMEOUT || '900s';
const LIMIT = 4;

// concurrent generations and expected replicas, scenario N1 of README.md
const STEPS = [
  { vus: 0, replicas: 0, seconds: STAGE },
  { vus: 1, replicas: 1, seconds: STAGE },
  { vus: 10, replicas: 2, seconds: STAGE },
  { vus: 17, replicas: 3, seconds: STAGE },
  { vus: 24, replicas: LIMIT, seconds: STAGE },
  { vus: 0, replicas: 0, seconds: IDLE },
];
const TOTAL = STEPS.reduce((sum, step) => sum + step.seconds, 0);

// night requests: the pool stays off and the fallback answers, only DeepSeek starts
const NIGHT = [
  { model: env.MODEL_CLOSED || 'qwen-closed', deployment: 'qwen-closed', token: 'TOKEN_HR', starts: false },
  { model: env.MODEL_CODE_POOL || 'qwen-code', deployment: 'qwen-code', token: 'TOKEN_DEVELOPER', starts: false },
  { model: MODEL, deployment: DEPLOYMENT, token: 'TOKEN_DEVELOPER', starts: true },
];

const lost = new Rate('lost_requests');
const answers = new Counter('primary_answers');

function stages() {
  const result = [];
  for (const step of STEPS) {
    result.push({ duration: '0s', target: step.vus });
    result.push({ duration: `${step.seconds}s`, target: step.vus });
  }
  return result;
}

const SCENARIOS = {
  cycle: {
    load: {
      executor: 'ramping-vus', exec: 'load', startVUs: 0, stages: stages(),
      // a request in flight at a step down is finished, not interrupted
      gracefulRampDown: TIMEOUT, gracefulStop: TIMEOUT,
    },
    watch: { executor: 'per-vu-iterations', exec: 'watch', vus: 1, iterations: 1, maxDuration: `${TOTAL + 60}s` },
  },
  night: {
    night: { executor: 'per-vu-iterations', exec: 'night', vus: 1, iterations: 1, maxDuration: '1h' },
  },
};
if (!SCENARIOS[SCENARIO]) throw new Error(`SCENARIO: cycle or night, not ${SCENARIO}`);

export const options = {
  scenarios: SCENARIOS[SCENARIO],
  thresholds: {
    lost_requests: ['rate==0'],
    checks: ['rate==1'],
    ...(SCENARIO === 'cycle' ? { primary_answers: ['count>0'] } : {}),
  },
};

// returns the model that answered, or nothing when the request is lost
function ask(model, token) {
  const headers = { 'Content-Type': 'application/json' };
  if (env[token]) headers.Authorization = `Bearer ${env[token]}`;
  const response = http.post(`${BASE_URL}/v1/chat/completions`,
    JSON.stringify({ model, messages: [{ role: 'user', content: 'Count to one hundred.' }], max_tokens: 500 }),
    { headers, timeout: TIMEOUT });
  let answered;
  if (response.status === 200) {
    const body = response.json();
    if (body.choices && body.choices[0] && body.choices[0].finish_reason) answered = body.model;
  }
  lost.add(!answered);
  return answered;
}

// kind is ready or spec; undefined when Prometheus has no such series
function replicas(kind, deployment) {
  const metric = kind === 'spec' ? 'kube_deployment_spec_replicas' : 'kube_deployment_status_replicas_ready';
  const query = `${metric}{namespace="${NAMESPACE}",deployment="${deployment}"}`;
  const response = http.get(`${PROMETHEUS_URL}/api/v1/query?query=${encodeURIComponent(query)}`);
  if (response.status !== 200) return undefined;
  const result = response.json().data.result;
  return result.length === 1 ? Number(result[0].value[1]) : undefined;
}

export function load() {
  const answered = ask(MODEL, 'TOKEN_DEVELOPER');
  if (!answered) {
    sleep(1);
    return;
  }
  check(answered, { 'answered by the model or its fallback': (name) => name === DEPLOYMENT || name === FALLBACK });
  if (answered === DEPLOYMENT) answers.add(1);
}

export function watch() {
  let end = exec.scenario.startTime;
  for (const [index, step] of STEPS.entries()) {
    end += step.seconds * 1000;
    let ready;
    let highest = 0;
    // the last sample is taken just before the load changes
    do {
      sleep(Math.min(5, Math.max(0.2, (end - 500 - Date.now()) / 1000)));
      ready = replicas('ready', DEPLOYMENT);
      highest = Math.max(highest, replicas('spec', DEPLOYMENT) || 0);
    } while (Date.now() < end - 500);
    console.log(`step ${index + 1}: ${step.vus} generations, ${ready} ready replicas`);
    check(null, {
      [`step ${index + 1}: ${step.replicas} ready replicas`]: () => ready === step.replicas,
      [`step ${index + 1}: at most ${LIMIT} replicas`]: () => highest <= LIMIT,
    });
    sleep(Math.max(0, (end - Date.now()) / 1000));
  }
}

export function night() {
  for (const request of NIGHT) {
    const name = request.model;
    check(replicas('spec', request.deployment), { [`${name}: the pool is off before the request`]: (n) => n === 0 });
    const answered = ask(name, request.token);
    if (!request.starts) {
      check(answered, { [`${name}: answered by ${FALLBACK}`]: (model) => model === FALLBACK });
      // long enough for a wrong trigger to show up
      sleep(Math.min(60, WAIT));
      check(replicas('spec', request.deployment), { [`${name}: the pool stays off`]: (n) => n === 0 });
      continue;
    }
    check(answered, { [`${name}: answered`]: (model) => model === FALLBACK || model === request.deployment });
    const deadline = Date.now() + WAIT * 1000;
    let ready = 0;
    while (!ready && Date.now() < deadline) {
      ready = replicas('ready', request.deployment);
      if (!ready) sleep(0.2);
    }
    check(ready, { [`${name}: the model starts`]: (n) => n >= 1 });
  }
}
