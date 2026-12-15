#!/bin/bash
# Pose les clés VAPID dans le conteneur de l'API (voir ops/pose_les_cles_push.py).
#   bash ops/pose-les-cles-push.sh --cible essai --a-blanc   (lecture seule : dit ce qui serait fait)
#   bash ops/pose-les-cles-push.sh --cible essai --epreuve   (seulement l'épreuve du PATCH, sur un jetable)
#   bash ops/pose-les-cles-push.sh --cible essai             (génère, pose, redéploie)
#   bash ops/pose-les-cles-push.sh --cible essai --tourne    (remplace des clés posées : abonnements à refaire)
#   ... --cible prod                                         (le conteneur de l'espace de noms popote-prod)
# Seules deux variables de secrets.env passent au script ; le reste n'entre pas dans son environnement.
set -euo pipefail
set -a
# shellcheck source=/dev/null
. ~/.config/popote/secrets.env
set +a
cd "$(dirname "$0")/.."
exec env -i HOME="$HOME" PATH="$PATH" ${SSL_CERT_FILE:+SSL_CERT_FILE="$SSL_CERT_FILE"} \
  SCW_SECRET_KEY="$SCW_SECRET_KEY" SCW_DEFAULT_PROJECT_ID="$SCW_DEFAULT_PROJECT_ID" \
  uv run python ops/pose_les_cles_push.py "$@"
