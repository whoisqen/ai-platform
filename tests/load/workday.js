// Workday load: chat, agent, search and files together (009 US1); flows, phases and criteria are in model.md.
import http from 'k6/http';
import exec from 'k6/execution';
import { Counter, Rate, Trend } from 'k6/metrics';

const env = __ENV;

function required(name) {
  if (!env[name]) throw new Error(`${name} is required, see tests/load/README.md`);
  return env[name];
}

function positive(name, fallback) {
  const value = Number(env[name] || fallback);
  if (!(value > 0)) throw new Error(`${name} must be a positive number`);
  return value;
}

const BASE_URL = required('BASE_URL');
const MODELS = { agent: required('MODEL_AGENT'), chat: required('MODEL_CHAT') };
const INLINE_ONLY = env.INLINE_ONLY === '1';
if (!INLINE_ONLY && !(env.SEARCH_URL && env.FILES_URL)) {
  throw new Error('SEARCH_URL and FILES_URL are required; INLINE_ONLY=1 runs generations only');
}
// departments that may call only their closed model (apps/gateway/auth.yaml)
const CLOSED_GROUPS = ['hr', 'accounting', 'management'];
const CLOSED_MODEL = env.MODEL_CLOSED;
// enforce the latency targets of a prod run; evaluate.py reads the flag
const SLO = env.SLO === '1';
const REFRESH_SECONDS = positive('REFRESH_SECONDS', 600);
const TIME_SCALE = positive('TIME_SCALE', 1);
const PROMPT_SCALE = positive('PROMPT_SCALE', 1);
// timeout of one request including the queue (A11)
const TIMEOUT = env.TIMEOUT || '120s';

// concurrent generations, pool and sizes per flow (model.md); 115 in total
const FLOWS = {
  agent: { vus: 70, pool: 'agent', input: 40000, output: 1000 },
  chat: { vus: 30, pool: 'chat', input: 4000, output: 500 },
  search: { vus: 10, pool: 'chat', input: 8000, output: 500 },
  files: { vus: 5, pool: 'chat', input: 20000, output: 800 },
};

// people per group (model.md), used as synthetic user names
const GROUPS = {
  developers: 130, support: 30, sales: 25, product: 15, marketing: 10, accounting: 8, hr: 6, management: 6,
};
const USERS = Object.entries(GROUPS).flatMap(([group, count]) =>
  Array.from({ length: count }, (_, i) => `load-${group}-${i + 1}`));
const DEVELOPERS = USERS.slice(0, GROUPS.developers);

// seconds per phase; agents is whether the agent flow runs in it
const PHASES = {
  P1: { seconds: 300, agents: false, ramp: 1 },
  P2: { seconds: 600, agents: false },
  P3: { seconds: 900, agents: true },
  P4: { seconds: 600, agents: true },
  P5: { seconds: 300, agents: false, ramp: 0 },
};
const SELECTED = (env.PHASES || 'P1,P2,P3,P4,P5').split(',');
if (SELECTED.some((name) => !PHASES[name])) throw new Error(`PHASES: unknown phase in ${env.PHASES}`);
const MEASURED = SELECTED.filter((name) => ['P2', 'P3', 'P4'].includes(name));
const milliseconds = (name) => Math.round(PHASES[name].seconds * 1000 * TIME_SCALE);

function stages(flow) {
  const result = [];
  let current = 0;
  for (const name of SELECTED) {
    const phase = PHASES[name];
    let target = FLOWS[flow].vus;
    if (phase.ramp === 0 || (flow === 'agent' && !phase.agents)) target = 0;
    // a ramp phase changes gradually, any other phase starts at its target
    if (phase.ramp === undefined && target !== current) result.push({ duration: '0s', target });
    result.push({ duration: `${milliseconds(name)}ms`, target });
    current = target;
  }
  return result;
}

const runs = (flow, phase) => flow !== 'agent' || PHASES[phase].agents;

const errors = new Rate('load_errors');
const requests = new Counter('load_requests');
const chatDuration = new Trend('chat_duration', true);
const chatFirstByte = new Trend('chat_first_byte', true);
const knowledgeDuration = new Trend('knowledge_duration', true);

const thresholds = {};
for (const phase of MEASURED) {
  thresholds[`load_errors{phase:${phase}}`] = ['rate<0.01'];
  // listed so that the summary keeps the value of the phase
  thresholds[`chat_duration{phase:${phase}}`] = ['p(95)>=0'];
  thresholds[`chat_first_byte{phase:${phase}}`] = ['p(95)>=0'];
  if (!INLINE_ONLY) thresholds[`knowledge_duration{phase:${phase}}`] = ['p(95)>=0'];
  for (const flow of Object.keys(FLOWS).filter((name) => runs(name, phase))) {
    thresholds[`load_errors{phase:${phase},flow:${flow}}`] = ['rate<0.01'];
    thresholds[`load_requests{phase:${phase},flow:${flow}}`] = ['count>0'];
  }
}

export const options = {
  // k6 rejects a scenario that never has a unit, for example the agent without P3 and P4
  scenarios: Object.fromEntries(Object.keys(FLOWS).filter((flow) => SELECTED.some((name) => runs(flow, name)
    && PHASES[name].ramp !== 0)).map((flow) => [flow, {
    executor: 'ramping-vus',
    exec: flow,
    startVUs: 0,
    stages: stages(flow),
    gracefulRampDown: TIMEOUT,
    gracefulStop: TIMEOUT,
  }])),
  thresholds,
  summaryTrendStats: ['med', 'p(95)', 'max'],
  discardResponseBodies: false,
};

// one word is taken as one token; the real count depends on the tokenizer
const text = (tokens) => 'data '.repeat(Math.max(1, Math.round(tokens * PROMPT_SCALE)));
const PROMPTS = Object.fromEntries(Object.entries(FLOWS).map(([flow, spec]) => [flow, text(spec.input)]));
const DOCUMENT = text(FLOWS.files.input);

function currentPhase() {
  let end = 0;
  for (const name of SELECTED) {
    end += milliseconds(name);
    if (exec.instance.currentTestRunDuration < end) return name;
  }
  return SELECTED[SELECTED.length - 1];
}

// access tokens live 15 minutes, shorter than the run, so each unit renews its own
const cached = {};
function token(group) {
  const key = group.toUpperCase();
  const refresh = env[`REFRESH_TOKEN_${key}`];
  if (!refresh) return env[`TOKEN_${key}`] || env.TOKEN;
  if (!cached[group] || Date.now() - cached[group].at > REFRESH_SECONDS * 1000) {
    const response = http.post(required('TOKEN_URL'), {
      grant_type: 'refresh_token', client_id: required('TOKEN_CLIENT_ID'), refresh_token: refresh,
    }, { tags: { flow: 'token' } });
    // a failed renewal sends no token, and the refused request counts as an error
    if (response.status !== 200) return undefined;
    cached[group] = { value: response.json('access_token'), at: Date.now() };
  }
  return cached[group].value;
}

// synthetic users are named load-<group>-<number>; the stride spreads the few units over every group
function userOf(flow) {
  if (flow === 'agent') return DEVELOPERS[exec.vu.idInTest % DEVELOPERS.length];
  return USERS[(exec.vu.idInTest * 37) % USERS.length];
}

function params(flow, phase, headers) {
  const bearer = token(userOf(flow).split('-')[1]);
  if (bearer) headers.Authorization = `Bearer ${bearer}`;
  headers['X-Load-Flow'] = flow;
  return { headers, timeout: TIMEOUT, tags: { phase, flow } };
}

function record(ok, flow, phase) {
  requests.add(1, { phase, flow });
  errors.add(!ok, { phase, flow });
}

function generate(flow) {
  const spec = FLOWS[flow];
  const phase = currentPhase();
  const user = userOf(flow);
  const closed = CLOSED_MODEL && CLOSED_GROUPS.includes(user.split('-')[1]);
  const body = JSON.stringify({
    model: closed ? CLOSED_MODEL : MODELS[spec.pool],
    stream: true,
    max_tokens: Math.max(1, Math.round(spec.output * PROMPT_SCALE)),
    user,
    messages: [{ role: 'user', content: PROMPTS[flow] }],
  });
  const response = http.post(`${BASE_URL}/chat/completions`, body,
    params(flow, phase, { 'Content-Type': 'application/json' }));
  // a stream without the final marker is a truncated answer (A10)
  const ok = response.status === 200 && String(response.body).includes('data: [DONE]');
  record(ok, flow, phase);
  if (ok && flow === 'chat') {
    chatDuration.add(response.timings.duration, { phase });
    chatFirstByte.add(response.timings.waiting, { phase });
  }
  return ok ? response.timings.duration : undefined;
}

export function agent() {
  generate('agent');
}

export function chat() {
  generate('chat');
}

export function search() {
  let lookup;
  if (!INLINE_ONLY) {
    const phase = currentPhase();
    const call = JSON.stringify({
      jsonrpc: '2.0', id: 1, method: 'tools/call',
      params: { name: 'search_docs', arguments: { query: 'vacation policy', limit: 5 } },
    });
    const response = http.post(env.SEARCH_URL, call, params('search', phase, {
      'Content-Type': 'application/json', Accept: 'application/json, text/event-stream',
    }));
    const body = String(response.body);
    const found = response.status === 200 && body.includes('"result"') && !body.includes('"isError":true');
    record(found, 'search', phase);
    if (found) lookup = { phase, duration: response.timings.duration };
  }
  const answer = generate('search');
  // an answer from the knowledge base is the search call and the generation (007 SC-009)
  if (lookup && answer !== undefined) knowledgeDuration.add(lookup.duration + answer, { phase: lookup.phase });
}

export function files() {
  if (!INLINE_ONLY) {
    const phase = currentPhase();
    const response = http.post(env.FILES_URL, { file: http.file(DOCUMENT, 'load.txt', 'text/plain') },
      params('files', phase, {}));
    record(response.status >= 200 && response.status < 300, 'files', phase);
  }
  generate('files');
}

export function handleSummary(data) {
  data.load = {
    phases: SELECTED, models: MODELS, inlineOnly: INLINE_ONLY, timeScale: TIME_SCALE, promptScale: PROMPT_SCALE,
    slo: SLO,
  };
  return { [env.SUMMARY || 'load-summary.json']: JSON.stringify(data, null, 2) };
}
