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
// running requests of one replica that add the next one: 70% of the server slots (006 US2.1)
const BUSY = positive('SLOTS', 10) * 0.7;
const REQUESTS = positive('REQUESTS', 700);
const LONG_TOKENS = positive('LONG_TOKENS', 30000);
const LONG = 4;

// concurrent generations and expected replicas, scenario N1 of README.md
const STEPS = [
  { vus: 0, replicas: 0, seconds: STAGE },
  { vus: 1, replicas: 1, seconds: STAGE },
  ...[2, 3, LIMIT].map((replicas) => ({ vus: Math.floor(BUSY * (replicas - 1)) + 3, replicas, seconds: STAGE })),
  { vus: 0, replicas: 0, seconds: IDLE },
];
// scenario N2: just below and just above the share that adds the second replica
const THRESHOLD = [
  { vus: Math.floor(BUSY) - 2, replicas: 1, seconds: STAGE },
  { vus: Math.ceil(BUSY) + 2, replicas: 2, seconds: STAGE },
];
const PLAN = SCENARIO === 'threshold' ? THRESHOLD : STEPS;
const TOTAL = PLAN.reduce((sum, step) => sum + step.seconds, 0);

// night requests: the pool stays off and the fallback answers, only DeepSeek starts
const NIGHT = [
  { model: env.MODEL_CLOSED || 'qwen-closed', deployment: 'qwen-closed', token: 'TOKEN_HR', starts: false },
  { model: env.MODEL_CODE_POOL || 'qwen-code', deployment: 'qwen-code', token: 'TOKEN_DEVELOPER', starts: false },
  { model: MODEL, deployment: DEPLOYMENT, token: 'TOKEN_DEVELOPER', starts: true },
];

const lost = new Rate('lost_requests');
const answers = new Counter('primary_answers');
const outlived = new Counter('answers_outliving_step_down');

function stages() {
  const result = [];
  for (const step of PLAN) {
    result.push({ duration: '0s', target: step.vus });
    result.push({ duration: `${step.seconds}s`, target: step.vus });
  }
  return result;
}

const STEPPED = {
    load: {
      executor: 'ramping-vus', exec: 'load', startVUs: 0, stages: stages(),
      // a request in flight at a step down is finished, not interrupted
      gracefulRampDown: TIMEOUT, gracefulStop: TIMEOUT,
    },
    watch: { executor: 'per-vu-iterations', exec: 'watch', vus: 1, iterations: 1, maxDuration: `${TOTAL + 60}s` },
};
const once = (exec, vus, iterations = 1) => ({ executor: 'per-vu-iterations', exec, vus, iterations, maxDuration: '2h' });

const SCENARIOS = {
  cycle: STEPPED,
  threshold: STEPPED,
  limit: { burst: once('burst', REQUESTS), cap: once('cap', 1) },
  drain: {
    long: once('long', LONG),
    short: once('short', Math.floor(BUSY) + 3 - LONG),
    stepdown: once('stepdown', 1),
  },
  night: {
    night: { executor: 'per-vu-iterations', exec: 'night', vus: 1, iterations: 1, maxDuration: '1h' },
  },
};
if (!SCENARIOS[SCENARIO]) throw new Error(`SCENARIO: ${Object.keys(SCENARIOS).join(', ')}, not ${SCENARIO}`);

export const options = {
  scenarios: SCENARIOS[SCENARIO],
  thresholds: {
    lost_requests: ['rate==0'],
    checks: ['rate==1'],
    ...(SCENARIO === 'cycle' ? { primary_answers: ['count>0'] } : {}),
    ...(SCENARIO === 'drain' ? { answers_outliving_step_down: ['count>0'] } : {}),
  },
};

// returns the model that answered, or nothing when the request is lost
function ask(model, token, tokens = 500) {
  const headers = { 'Content-Type': 'application/json' };
  if (env[token]) headers.Authorization = `Bearer ${env[token]}`;
  const response = http.post(`${BASE_URL}/v1/chat/completions`,
    JSON.stringify({ model, messages: [{ role: 'user', content: 'Count to one hundred.' }], max_tokens: tokens }),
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
  for (const [index, step] of PLAN.entries()) {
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

export function burst() {
  ask(MODEL, 'TOKEN_DEVELOPER', 100);
}

// scenario N3: the burst asks for far more than the limit, which is reached and never passed
export function cap() {
  let highest = 0;
  let quiet = 0;
  // two polling intervals after the start; the burst itself may finish earlier
  const deadline = Date.now() + STAGE * 1000;
  while (Date.now() < deadline && quiet < 1) {
    const wanted = replicas('spec', DEPLOYMENT) || 0;
    highest = Math.max(highest, wanted);
    if (wanted > LIMIT) quiet = 1;
    sleep(0.2);
  }
  check(highest, {
    [`at most ${LIMIT} replicas`]: (n) => n <= LIMIT,
    [`the limit of ${LIMIT} replicas was reached, otherwise NOT VERIFIED`]: (n) => n >= LIMIT,
  });
}

// scenario N6: when a long answer arrives after the step down, the stopping replica did not cut it
export function long() {
  if (ask(MODEL, 'TOKEN_DEVELOPER', LONG_TOKENS) && replicas('ready', DEPLOYMENT) === 1) outlived.add(1);
}

export function short() {
  ask(MODEL, 'TOKEN_DEVELOPER');
}

export function stepdown() {
  const deadline = Date.now() + STAGE * 1000;
  let ready = 0;
  while (ready !== 2 && Date.now() < deadline) {
    ready = replicas('ready', DEPLOYMENT);
    if (ready !== 2) sleep(0.2);
  }
  check(ready, { 'a second replica serves the load before the step down': (n) => n === 2 });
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
