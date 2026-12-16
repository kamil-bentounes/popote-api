#!/usr/bin/env bash
# Joue pytest sur les fichiers que liste scripts/choisit_les_tests.py, ou sur toute la suite si la liste est vide :
#   SUITE=<complete|ciblee> scripts/joue_pytest.sh <liste> <arguments de pytest>...
# Une sélection ciblée peut ne contenir aucun test du marqueur demandé (des tests `serie` par exemple) : pytest
# rend alors 5, une réussite ici. Sur toute la suite, ce code reste un échec.
set -uo pipefail
mapfile -t paths < "$1"
shift
uv run pytest "$@" "${paths[@]}"
code=$?
if [ "$code" -eq 5 ] && [ "${SUITE:?}" = ciblee ]; then
  echo "Aucun test de la sélection ciblée ne porte ce marqueur."
  exit 0
fi
exit "$code"
