#!/usr/bin/env bash
# Écrit .env depuis la pile Supabase locale (clés de démonstration, pas des secrets).
# Usage : bash ops/env-local.sh [dossier] ; le dossier porte le supabase/ de la pile et reçoit son .env
# (par défaut le dépôt ; la CI en démarre une seconde ailleurs pour vitest, voir docs/ci.md).
set -euo pipefail
cd "$(dirname "$0")/.."
dossier=${1:-.}
eval "$(npx supabase status --workdir "$dossier" -o env 2>/dev/null | grep -E '^(API_URL|ANON_KEY|SERVICE_ROLE_KEY|SECRET_KEY)=')"
cat > "$dossier/.env" <<ENV
VITE_SUPABASE_URL=$API_URL
VITE_SUPABASE_ANON_KEY=$ANON_KEY
SUPABASE_SERVICE_ROLE_KEY=$SERVICE_ROLE_KEY
POPOTE_ENV=local
POPOTE_SUPABASE_URL=$API_URL
POPOTE_SUPABASE_SECRET_KEY=$SECRET_KEY
ENV
echo "$dossier/.env écrit pour $API_URL"
