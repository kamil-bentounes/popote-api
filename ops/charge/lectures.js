// Chaque utilisateur virtuel est une personne : il lit une route de l'API en boucle, avec sa session.
// Lancé par `ops/_charge.py` (`read_load`), qui écrit les entrées et lit le bilan ; jamais à la main.
import http from 'k6/http';
import { check, sleep } from 'k6';
import { problemCode } from './probleme.js';

const inputs = JSON.parse(open(__ENV.ENTREES));

export const options = {
  scenarios: {
    lectures: { executor: 'constant-vus', vus: inputs.tokens.length, duration: inputs.duration },
  },
  thresholds: {
    http_req_duration: [`p(95)<${inputs.p95_ms}`],
    checks: ['rate==1'],
  },
};

export default function () {
  const response = http.get(`${inputs.api}${inputs.path}`, {
    headers: { Cookie: `__Host-popote_session=${inputs.tokens[__VU - 1]}` },
    tags: { name: inputs.path },
  });
  if (!check(response, { 'lecture rendue (200)': (r) => r.status === 200 })) {
    console.warn(`${inputs.path} : ${response.status} ${problemCode(response) ?? response.error}`);
  }
  sleep(inputs.pause_s);
}
