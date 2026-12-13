#!/usr/bin/env bash
# Écrit .env depuis la pile Supabase locale (clés de démonstration, pas des secrets).
# Usage : bash ops/env-local.sh [fichier] ; par défaut .env, un autre chemin est pris depuis la racine du dépôt
# (la CI écrit aussi celui de la pile de vitest, voir ops/pile-vitest.sh).
set -euo pipefail
cd "$(dirname "$0")/.."
fichier=${1:-.env}
eval "$(npx supabase status -o env 2>/dev/null | grep -E '^(API_URL|ANON_KEY|SERVICE_ROLE_KEY|SECRET_KEY)=')"
cat > "$fichier" <<ENV
VITE_SUPABASE_URL=$API_URL
VITE_SUPABASE_ANON_KEY=$ANON_KEY
SUPABASE_SERVICE_ROLE_KEY=$SERVICE_ROLE_KEY
POPOTE_ENV=local
POPOTE_SUPABASE_URL=$API_URL
POPOTE_SUPABASE_SECRET_KEY=$SECRET_KEY
ENV
echo "$fichier écrit pour $API_URL"
