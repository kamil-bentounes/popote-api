// Les « Fait » d'une même cuisine partent ensemble : chaque utilisateur virtuel est un téléphone d'un
// cuisinier, plusieurs par cuisinier, et appuie sur « Fait » sur sa carte en cours tant qu'il en a une. Une
// étape ne se fait qu'une fois : les autres appuis trouvent la carte passée (`409 plan_perime`, avec la
// cuisine à jour) ou la cuisine finie (`409 session_etat_incompatible`).
// Lancé par `ops/preuve_cuisine.py` (`done_race`), qui écrit les entrées et vérifie la base ; jamais à la main.
import http from 'k6/http';
import { check, sleep } from 'k6';
import { Counter } from 'k6/metrics';
import { write, writeHeaders } from './front.js';
import { fieldOf, problemCode } from './probleme.js';

const inputs = JSON.parse(open(__ENV.ENTREES));
const done = new Counter('faits');
const refused = new Counter('refus');
const EXPECTED_REFUSALS = ['plan_perime', 'session_etat_incompatible'];

export const options = {
  scenarios: {
    faits: {
      executor: 'per-vu-iterations',
      vus: inputs.pressers,
      iterations: 1,
      maxDuration: `${inputs.deadline_s + 30}s`,
    },
  },
  thresholds: { checks: ['rate==1'] },
};

function readKitchen(session, token) {
  const response = http.get(`${session}/kitchen`, {
    headers: { Cookie: `__Host-popote_session=${token}` },
    tags: { name: 'kitchen' },
  });
  if (check(response, { 'cuisine lue': (r) => r.status === 200 })) return response.json();
  console.warn(`cuisine : ${response.status} ${problemCode(response)}`);
  return null;
}

export default function () {
  const token = inputs.tokens[(__VU - 1) % inputs.tokens.length];
  const session = `${inputs.api}/api/v1/cooking-sessions/${inputs.session}`;
  const deadline = Date.now() + inputs.deadline_s * 1000;
  let kitchen = readKitchen(session, token);
  while (kitchen !== null && kitchen.session_state === 'cooking' && Date.now() < deadline) {
    if (kitchen.current === null) {
      if (kitchen.waiting_for.length === 0) return; // ses étapes sont faites
      sleep(1);
      kitchen = readKitchen(session, token);
      continue;
    }
    const key = crypto.randomUUID();
    const response = write(
      'POST',
      `${session}/gestures`,
      { key, kind: 'done', target_id: kitchen.current.step_id },
      writeHeaders(inputs.origin, token, { key }),
    );
    const code = problemCode(response);
    const refusal = response.status === 409 && EXPECTED_REFUSALS.includes(code);
    if (!check(response, { '« Fait » accepté ou refusé comme prévu': (r) => r.status === 200 || refusal })) {
      console.warn(`« Fait » : ${response.status} ${code}`);
      return;
    }
    if (response.status === 200) {
      done.add(1);
      kitchen = readKitchen(session, token);
    } else {
      refused.add(1);
      kitchen = code === 'plan_perime' ? fieldOf(response, 'kitchen') : null;
    }
  }
}
