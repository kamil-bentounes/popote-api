#!/usr/bin/env bash
# Lance une passe signée de l'API, puis lit son bilan : `veille` (notifications push, docs/exploitation.md,
# « La veille quotidienne ») ou `lectures` (lectures planifiées de la banque).
# Usage : POPOTE_INTERNAL_SECRET=... bash ops/passe_interne.sh <veille|lectures> <adresse interne de l'API>
# Lancé par `push-veille.yml`, `budget-lectures.yml` et, en dépôt privé, `quotidien-prive.yml`.
# Codes de sortie : 0 rien en retard ; 1 réponse autre que 200 ou contrôle du bilan en échec (son nom, en
# `::error::`) ; 2 erreur d'utilisation. Le bilan n'est jamais imprimé : seulement le nom de chaque contrôle qui échoue.
set -euo pipefail
cd "$(dirname "$0")/.."

case "${1:-}" in
  veille)
    chemin=/internal/push/dispatch
    controles='
      if .cron_alive != true then "le réveil par pg_cron est en panne (cron_alive)" else empty end,
      if .overdue != 0 then "des notifications attendaient depuis plus de 5 minutes (overdue)" else empty end,
      if .abandoned != 0 then "des notifications ont été abandonnées en 24 h (abandoned)" else empty end,
      if .remaining != 0 then "des notifications restent échues après la passe (remaining)" else empty end'
    ;;
  lectures)
    chemin=/internal/budget/readings
    controles='
      if .cron_alive != true then "le réveil par pg_cron est en panne (cron_alive)" else empty end,
      if .remaining != 0 then "des lectures ou des fermetures restent dues après la passe (remaining)" else empty end,
      if .stale != 0 then "aucune lecture réussie depuis 48 h pour un consentement (stale)" else empty end,
      if .closure_failed != 0 then "la banque a refusé de fermer une session (closure_failed)" else empty end'
    ;;
  *)
    echo "Usage : passe_interne.sh <veille|lectures> <adresse interne de l'API>" >&2
    exit 2
    ;;
esac
adresse=${2:-}
if [ -z "${POPOTE_INTERNAL_SECRET:-}" ] || [ -z "$adresse" ]; then
  echo "::error::le secret interne ou l'adresse interne de l'API manque."
  exit 2
fi

travail=$(mktemp -d "${RUNNER_TEMP:-/tmp}/passe.XXXXXX")
trap 'rm -rf "$travail"' EXIT
# Les octets signés sont ceux envoyés : pas de saut de ligne final.
printf '{}' > "$travail/corps.json"
entete="$(uv run --frozen --no-dev python ops/signe_interne.py POST "$chemin" --corps "$travail/corps.json")"
statut="$(curl --silent --show-error --max-time 60 --retry 3 --retry-delay 10 --retry-all-errors \
  --header "Content-Type: application/json" --header "X-Popote-Signature: $entete" \
  --data-binary "@$travail/corps.json" --output "$travail/bilan.json" --write-out '%{http_code}' \
  "${adresse%/}$chemin")"
echo "HTTP $statut"
if [ "$statut" != 200 ]; then
  echo "::error::la passe $1 a répondu $statut."
  exit 1
fi
jq -r "$controles" "$travail/bilan.json" > "$travail/echecs"
if [ -s "$travail/echecs" ]; then
  sed 's/^/::error::/' "$travail/echecs"
  exit 1
fi
