// « Tout ranger » pressé ensemble par les membres du foyer, chacun avec sa propre clé, sur la proposition que
// l'écran a lue. La base range une fois ; les autres appuis, sous une autre clé, trouvent la session rangée.
// Lancé par `ops/preuve_courses_sous_charge.py`, qui écrit les entrées, lit les comptes et vérifie la base.
import http from 'k6/http';
import { check } from 'k6';
import { Counter } from 'k6/metrics';
import { write, writeHeaders } from './front.js';
import { problemCode } from './probleme.js';

const inputs = JSON.parse(open(__ENV.ENTREES));
const stored = new Counter('ranges');
const alreadyStored = new Counter('deja_ranges');
const session = `${inputs.api}/api/v1/cooking-sessions/${inputs.session}`;

export const options = {
  scenarios: {
    course: { executor: 'per-vu-iterations', vus: inputs.presses, iterations: 1 },
  },
  thresholds: { checks: ['rate==1'] },
};

// Une seule lecture de la proposition : la lire 25 fois coûterait 25 lectures au débit de la personne.
export function setup() {
  const preview = http.get(`${session}/storage-preview`, {
    headers: { Cookie: `__Host-popote_session=${inputs.tokens[0]}` },
  });
  if (preview.status !== 200) throw new Error(`proposition : ${preview.status} ${problemCode(preview)}`);
  const read = preview.json();
  return {
    dressing_version: read.version,
    cooked_on: read.cooked_on,
    placements: read.placements,
    touch_pantry: true,
    pantry_corrections: [],
  };
}

export default function (storage) {
  const token = inputs.tokens[(__VU - 1) % inputs.tokens.length];
  const key = crypto.randomUUID();
  const headers = writeHeaders(inputs.origin, token, { key });
  const response = write('POST', `${session}/storages`, { key, ...storage }, headers);
  const already = response.status === 409 && problemCode(response) === 'session_deja_rangee';
  stored.add(response.status === 200 ? 1 : 0);
  alreadyStored.add(already ? 1 : 0);
  if (!check(response, { 'rangée, ou déjà rangée': (r) => r.status === 200 || already })) {
    console.warn(`rangement : ${response.status} ${problemCode(response)}`);
  }
}
