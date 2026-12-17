#!/usr/bin/env bash
# docker compose de production avec le bon fichier et la version d'image déployée (KAN-23).
#
#   ./deploy/compose.sh ps
#   ./deploy/compose.sh logs -f --tail=100 web worker beat
#   ./deploy/compose.sh exec web python manage.py rechiffrer_mfa --verifier
#
# Profil PostgreSQL dans compose : COMPOSE_PROFILES=db dans .env.
set -euo pipefail
# shellcheck source=deploy/commun.sh
source "$(dirname "${BASH_SOURCE[0]}")/commun.sh"
compose "$@"
