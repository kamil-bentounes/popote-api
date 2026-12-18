#!/usr/bin/env bash
# Réveille une cible : l'API par le relais, puis le projet Supabase (un projet gratuit inactif est mis en pause).
# Usage : bash ops/reveille.sh <essai|prod>
# Lit ESSAI_SUPABASE_URL pour l'essai ; PROD_SUPABASE_URL et PROD_SUPABASE_PUBLISHABLE_KEY pour la prod.
# Lancé par `reveil-essai.yml`, `reveil-prod.yml` et, en dépôt privé, `quotidien-prive.yml`.
# Codes de sortie : 0 les deux répondent ; 2 cible inconnue ou valeur manquante ; sinon le code de curl.
set -euo pipefail

case "${1:-}" in
  essai)
    relais=https://essai.notre-popote.fr
    supabase=${ESSAI_SUPABASE_URL:-}
    # Clé publiable du projet d'essai : PUBLIQUE par conception (elle part dans le bundle du front,
    # voir VITE_SUPABASE_ANON_KEY dans popote-web/.env.essai). Ce n'est pas un secret.
    cle=sb_publishable_i_ORdPvw0SlhaclCDoQ15Q_DHMR8jcI # gitleaks:allow
    ;;
  prod)
    relais=https://notre-popote.fr
    supabase=${PROD_SUPABASE_URL:-}
    # Clé publiable du projet de prod : publique par conception (elle part dans le bundle du front).
    cle=${PROD_SUPABASE_PUBLISHABLE_KEY:-}
    ;;
  *)
    echo "Usage : reveille.sh <essai|prod>" >&2
    exit 2
    ;;
esac
if [ -z "$supabase" ] || [ -z "$cle" ]; then
  echo "::error::l'URL ou la clé publiable du projet Supabase de $1 manque (${1^^}_SUPABASE_URL, ${1^^}_SUPABASE_PUBLISHABLE_KEY)."
  exit 2
fi

curl --silent --show-error --fail-with-body --max-time 60 --retry 3 --retry-delay 10 --retry-all-errors \
  "$relais/api/readyz"
echo
curl --silent --show-error --fail-with-body --max-time 60 --retry 3 --retry-delay 10 --retry-all-errors \
  --header "apikey: $cle" "$supabase/auth/v1/health"
echo
