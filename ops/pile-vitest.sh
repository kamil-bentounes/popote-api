#!/usr/bin/env bash
# Lance une commande sur la seconde pile Supabase locale, celle de vitest : même supabase/, autre projet et
# autres ports (la CLI lit SUPABASE_<CLÉ> à la place de la clé de config.toml). Vitest règle l'heure de toute
# sa base (tests/db/helpers/horloge.ts) : sur sa pile, il joue pendant que pytest occupe l'autre (docs/ci.md).
#   bash ops/pile-vitest.sh npx supabase start
#   bash ops/pile-vitest.sh bash ops/env-local.sh /tmp/pile-vitest/.env
set -euo pipefail
export SUPABASE_PROJECT_ID=popote-vitest
export SUPABASE_API_PORT=55321
export SUPABASE_DB_PORT=55322
export SUPABASE_LOCAL_SMTP_PORT=55324
exec "$@"
