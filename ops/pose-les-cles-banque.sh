#!/bin/bash
# Pose les clés de la banque dans le conteneur de l'API (voir ops/pose_les_cles_banque.py).
#   bash ops/pose-les-cles-banque.sh --cible essai --application production --a-blanc   (lecture seule)
#   bash ops/pose-les-cles-banque.sh --cible essai --application production             (pose)
#   bash ops/pose-les-cles-banque.sh --cible essai --application production --tourne   (clé privée)
#   ... --cle ~/.config/popote/banque/<uuid>.pem   (clé déjà enregistrée chez Enable Banking, chmod 600)
# Seules deux variables de secrets.env passent au script ; le reste n'entre pas dans son environnement.
set -euo pipefail
set -a; . ~/.config/popote/secrets.env; set +a
cd "$(dirname "$0")/.."
exec env -i HOME="$HOME" PATH="$PATH" ${SSL_CERT_FILE:+SSL_CERT_FILE="$SSL_CERT_FILE"} \
  SCW_SECRET_KEY="$SCW_SECRET_KEY" SCW_DEFAULT_PROJECT_ID="$SCW_DEFAULT_PROJECT_ID" \
  uv run python ops/pose_les_cles_banque.py "$@"
