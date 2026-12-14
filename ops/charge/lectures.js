// Chaque utilisateur virtuel est une personne : il lit son chemin de l'API en boucle, avec sa session ; `path`
// nomme les lectures dans le bilan.
// `revalidate` : il renvoie l'`ETag` de sa dernière lecture, comme le front qui relit un écran ouvert.
// Lancé par `ops/_charge.py` (`read_load`), qui écrit les entrées et lit le bilan ; jamais à la main.
import http from 'k6/http';
import { check, sleep } from 'k6';
import { Rate } from 'k6/metrics';
import { problemCode } from './probleme.js';

const inputs = JSON.parse(open(__ENV.ENTREES));
const unchanged = new Rate('revalidees');
let etag = null; // celui de l'utilisateur virtuel : chaque VU a son propre état de module

export const options = {
  scenarios: {
    lectures: { executor: 'constant-vus', vus: inputs.tokens.length, duration: inputs.duration },
  },
  thresholds: {
    http_req_duration: [`p(95)<${inputs.p95_ms}`],
    checks: ['rate==1'],
    ...(inputs.revalidate ? { revalidees: ['rate>0.5'] } : {}),
  },
};

export default function () {
  const headers = { Cookie: `__Host-popote_session=${inputs.tokens[__VU - 1]}` };
  if (inputs.revalidate && etag !== null) headers['If-None-Match'] = etag;
  const path = inputs.paths[__VU - 1];
  const response = http.get(`${inputs.api}${path}`, { headers, tags: { name: inputs.path } });
  const revalidated = etag !== null && response.status === 304;
  if (response.status === 200) etag = response.headers.Etag ?? null;
  if (inputs.revalidate) unchanged.add(revalidated);
  if (!check(response, { 'lecture rendue (200 ou 304)': (r) => r.status === 200 || revalidated })) {
    console.warn(`${path} : ${response.status} ${problemCode(response) ?? response.error}`);
  }
  sleep(inputs.pause_s);
}
