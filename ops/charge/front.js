// Ce que le front (popote-web) envoie avec une écriture, et comment il la reprend.
import http from 'k6/http';
import { sleep } from 'k6';
import { Counter } from 'k6/metrics';

// Comme `src/api/reprises.ts` : deux reprises au plus, avec la même clé, sur ce qu'un nouvel essai peut
// guérir. Un 503 `base_indisponible` (pool plein) n'a rien écrit.
const RETRIES = 2;
const RETRIED_STATUSES = [502, 503, 504];
const RETRY_AFTER_MAX_S = 10;
const BACKOFF_MAX_S = 5;

const retries = new Counter('reprises');

export function writeHeaders(origin, token, { key = null, ifMatch = null } = {}) {
  const headers = {
    'Content-Type': 'application/json',
    Cookie: `__Host-popote_session=${token}`,
    Origin: origin,
    'X-Popote-Client': 'web',
  };
  if (key !== null) headers['Idempotency-Key'] = `"${key}"`;
  if (ifMatch !== null) headers['If-Match'] = ifMatch;
  return headers;
}

function retryDelay(response, attempt) {
  const retryAfter = Number(response.headers['Retry-After']);
  return retryAfter > 0 ? Math.min(retryAfter, RETRY_AFTER_MAX_S) : Math.min(2 ** attempt, BACKOFF_MAX_S);
}

export function write(method, url, body, headers) {
  const send = () => http.request(method, url, JSON.stringify(body), { headers });
  let response = send();
  for (let attempt = 0; attempt < RETRIES && RETRIED_STATUSES.includes(response.status); attempt += 1) {
    retries.add(1);
    sleep(retryDelay(response, attempt));
    response = send();
  }
  return response;
}
