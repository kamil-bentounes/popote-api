// Chaque utilisateur virtuel est une session de cuisine : il demande son plan, relit le travail jusqu'au bout
// comme l'écran, puis, si `start`, lance la cuisine (« C'est parti ! »). Avec `health`, d'autres lisent
// `/api/healthz` pendant les calculs : le service doit rester vif.
// Lancé par `ops/preuve_cuisine.py` (`plan_load`), qui écrit les entrées et vérifie la base ; jamais à la main.
import exec from 'k6/execution';
import http from 'k6/http';
import { check, sleep } from 'k6';
import { Counter, Trend } from 'k6/metrics';
import { write, writeHeaders } from './front.js';
import { fieldOf, problemCode } from './probleme.js';

const inputs = JSON.parse(open(__ENV.ENTREES));
const health = inputs.health;
const planned = new Counter('plans_faits');
const started = new Counter('lancees');
const computing = new Trend('calcul', true);

export const options = {
  scenarios: {
    plans: {
      executor: 'per-vu-iterations',
      vus: inputs.sessions.length,
      iterations: 1,
      maxDuration: `${inputs.deadline_s + 60}s`,
      exec: 'plan',
    },
    ...(health === null
      ? {}
      : { sante: { executor: 'constant-vus', vus: health.vus, duration: health.duration, exec: 'healthz' } }),
  },
  thresholds: {
    checks: ['rate==1'],
    ...(health === null ? {} : { 'http_req_duration{scenario:sante}': [`p(95)<${health.p95_ms}`] }),
  },
};

export function plan() {
  // Les numéros d'utilisateur virtuel courent sur les deux scénarios : une itération par session.
  const { id, token } = inputs.sessions[exec.scenario.iterationInTest];
  const session = `${inputs.api}/api/v1/cooking-sessions/${id}`;
  const job = crypto.randomUUID();
  const begun = Date.now();
  const deadline = begun + inputs.deadline_s * 1000;
  let response = write(
    'POST', `${session}/plans`, { job_id: job }, writeHeaders(inputs.origin, token, { key: job }),
  );
  // `200` sans travail : le plan courant répond déjà aux entrées.
  let state = response.status === 202 ? fieldOf(response, 'state') : null;
  let version = response.status === 200 ? fieldOf(response, 'plan_version') : null;
  while ((state === 'queued' || state === 'running') && Date.now() < deadline) {
    sleep(inputs.poll_s);
    response = http.get(`${session}/plan-jobs/${job}`, {
      headers: { Cookie: `__Host-popote_session=${token}` },
      tags: { name: 'plan-jobs' },
    });
    state = response.status === 200 ? fieldOf(response, 'state') : null;
  }
  if (state === 'done') version = fieldOf(response, 'plan_version');
  if (!check(response, { 'plan calculé': () => version !== null })) {
    console.warn(`plan : ${response.status} ${problemCode(response) ?? state}`);
    return;
  }
  planned.add(1);
  computing.add(Date.now() - begun);
  if (!inputs.start) return;
  const key = crypto.randomUUID();
  response = write(
    'POST', `${session}/starts`, { plan_version: version }, writeHeaders(inputs.origin, token, { key }),
  );
  if (check(response, { 'cuisine lancée': (r) => r.status === 200 })) started.add(1);
  else console.warn(`départ : ${response.status} ${problemCode(response)}`);
}

export function healthz() {
  const response = http.get(`${inputs.api}/api/healthz`, { tags: { name: '/api/healthz' } });
  check(response, { 'service vif': (r) => r.status === 200 });
  sleep(health.pause_s);
}
