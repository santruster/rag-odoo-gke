// Load test of rag-api from INSIDE the cluster (a port-forward would send all the load to one pod).
//
// env: TARGET (default http://rag-api.rag.svc.cluster.local), VUS, DURATION, RETRY_SLEEP (s after a 503), THINK,
//      QUESTIONS (path of a JSON array of strings, mounted from a ConfigMap).
// Every VU loops: POST /ask -> (on 503 wait RETRY_SLEEP, like a client honouring Retry-After) -> next.
// The last stdout line is "K6_SUMMARY_JSON {...}" for scripts/load_matrix.py.
import http from 'k6/http';
import { sleep } from 'k6';
import { Counter, Trend } from 'k6/metrics';

const TARGET = __ENV.TARGET || 'http://rag-api.rag.svc.cluster.local';
const VUS = parseInt(__ENV.VUS || '1', 10);
const DURATION = __ENV.DURATION || '5m';
const RETRY_SLEEP = parseFloat(__ENV.RETRY_SLEEP || '5');
const THINK = parseFloat(__ENV.THINK || '0'); // pause after a successful answer (0 = back-to-back)
const UNIQUE = (__ENV.UNIQUE || '1') === '1'; // make every prompt unique (see default())
const QUESTIONS = JSON.parse(open(__ENV.QUESTIONS || '/scripts/questions.json'));

const okLatency = new Trend('ask_ok_latency', true);
const ok = new Counter('ask_ok');
const busy = new Counter('ask_busy');
const errors = new Counter('ask_errors');
const abstained = new Counter('ask_abstained');

export const options = {
  scenarios: {
    load: {
      executor: 'constant-vus',
      vus: VUS,
      duration: DURATION,
      // Let in-flight answers finish (up to ~2 x 90 s queued): the next cell starts clean.
      gracefulStop: '6m',
    },
  },
  summaryTrendStats: ['avg', 'med', 'p(95)', 'max', 'min', 'count'],
};

export function setup() {
  const res = http.get(`${TARGET}/healthz`, { timeout: '10s' });
  if (res.status !== 200) {
    throw new Error(`rag-api not ready at ${TARGET} (healthz ${res.status}): not measuring`);
  }
}

export default function () {
  // Each request unique: an exact repeated prompt is served from Ollama's cache (~3x faster, measured
  // 16/12), which real users with different questions would not get. The suffix barely moves retrieval.
  const base = QUESTIONS[Math.floor(Math.random() * QUESTIONS.length)];
  const question = UNIQUE ? `${base} (consulta ${__VU}-${__ITER})` : base;
  const res = http.post(`${TARGET}/ask`, JSON.stringify({ question }), {
    headers: { 'Content-Type': 'application/json' },
    timeout: '360s',
  });
  if (res.status === 200) {
    ok.add(1);
    okLatency.add(res.timings.duration);
    if (res.json('abstained')) abstained.add(1);
    if (THINK > 0) sleep(THINK);
    return;
  }
  if (res.status === 503) {
    busy.add(1);
    sleep(RETRY_SLEEP);
    return;
  }
  errors.add(1);
  sleep(1);
}

export function handleSummary(data) {
  const m = (name) => (data.metrics[name] ? data.metrics[name].values : {});
  const lat = m('ask_ok_latency');
  const summary = {
    vus: VUS,
    duration: DURATION,
    ok: m('ask_ok').count || 0,
    busy_503: m('ask_busy').count || 0,
    errors: m('ask_errors').count || 0,
    abstained: m('ask_abstained').count || 0,
    latency_ms: { avg: lat.avg, med: lat.med, p95: lat['p(95)'], max: lat.max, min: lat.min },
    test_seconds: data.state.testRunDurationMs / 1000,
  };
  return { stdout: `\nK6_SUMMARY_JSON ${JSON.stringify(summary)}\n` };
}
