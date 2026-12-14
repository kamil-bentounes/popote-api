// Les « Mangé » partent ensemble, un par utilisateur virtuel : seules les parts au frigo les départagent.
// Lancé par `ops/preuve_aujourdhui.py`, qui écrit les entrées, lit les compteurs et vérifie la base.
import http from 'k6/http';
import { check, sleep } from 'k6';
import { Counter } from 'k6/metrics';
import { problemCode } from './probleme.js';

// Comme le front (popote-web, `src/api/reprises.ts`) : deux reprises au plus, avec la même clé, sur ce
// qu'un nouvel essai peut guérir. Un 503 `base_indisponible` (pool plein) n'a rien écrit.
const RETRIES = 2;
const RETRIED_STATUSES = [502, 503, 504];
const RETRY_AFTER_MAX_S = 10;
const BACKOFF_MAX_S = 5;

const inputs = JSON.parse(open(__ENV.ENTREES));
const eaten = new Counter('manges');
const refused = new Counter('refuses');
const retries = new Counter('reprises');

export const options = {
  scenarios: {
    manges: { executor: 'per-vu-iterations', vus: inputs.taps.length, iterations: 1 },
  },
  thresholds: { checks: ['rate==1'] },
};

function retryDelay(response, attempt) {
  const retryAfter = Number(response.headers['Retry-After']);
  return retryAfter > 0 ? Math.min(retryAfter, RETRY_AFTER_MAX_S) : Math.min(2 ** attempt, BACKOFF_MAX_S);
}

export default function () {
  const tap = inputs.taps[__VU - 1];
  const post = () =>
    http.post(`${inputs.api}/api/v1/me/meal-entries`, JSON.stringify(tap.body), {
      headers: {
        'Content-Type': 'application/json',
        Cookie: `__Host-popote_session=${tap.token}`,
        Origin: inputs.origin,
        'X-Popote-Client': 'web',
        'Idempotency-Key': `"${tap.key}"`,
      },
    });
  let response = post();
  for (let attempt = 0; attempt < RETRIES && RETRIED_STATUSES.includes(response.status); attempt += 1) {
    retries.add(1);
    sleep(retryDelay(response, attempt));
    response = post();
  }
  const accepted = response.status === 201;
  const exhausted = response.status === 409 && problemCode(response) === 'part_plus_disponible';
  if (!accepted && !exhausted) {
    console.warn(`« Mangé » : ${response.status} ${problemCode(response)}`);
  }
  eaten.add(accepted ? 1 : 0);
  refused.add(exhausted ? 1 : 0);
  check(response, { '201, ou 409 part_plus_disponible': () => accepted || exhausted });
}
