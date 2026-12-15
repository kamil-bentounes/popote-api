// Les écritures d'une course partent ensemble, une par utilisateur virtuel : chaque réponse compte pour la
// réponse attendue qu'elle est, et une réponse que rien n'attendait fait échouer la course.
// Lancé par `ops/_charge.py` (`race`), qui écrit les entrées, lit les comptes et vérifie la base.
import { check } from 'k6';
import { Counter } from 'k6/metrics';
import { write, writeHeaders } from './front.js';
import { fieldOf, problemCode } from './probleme.js';

const inputs = JSON.parse(open(__ENV.ENTREES));
const counters = inputs.outcomes.map((outcome) => [outcome, new Counter(outcome.name)]);

export const options = {
  scenarios: {
    course: { executor: 'per-vu-iterations', vus: inputs.writes.length, iterations: 1 },
  },
  thresholds: { checks: ['rate==1'] },
};

function matches(response, outcome) {
  return response.status === outcome.status
    && (outcome.field === null || outcome.values.includes(fieldOf(response, outcome.field)));
}

export default function () {
  const sent = inputs.writes[__VU - 1];
  const headers = writeHeaders(inputs.origin, sent.token, { key: sent.key, ifMatch: sent.if_match });
  const response = write(sent.method, `${inputs.api}${sent.path}`, sent.body, headers);
  const found = inputs.outcomes.find((outcome) => matches(response, outcome));
  for (const [outcome, counter] of counters) counter.add(outcome === found ? 1 : 0);
  if (!check(response, { 'réponse attendue': () => found !== undefined })) {
    console.warn(`${sent.method} ${sent.path} : ${response.status} ${problemCode(response)}`);
  }
}
