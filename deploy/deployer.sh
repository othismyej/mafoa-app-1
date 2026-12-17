#!/usr/bin/env bash
# Déploie une version de l'image sur le serveur (KAN-23). Lancé par
# .github/workflows/deploy.yml, ou à la main pour un retour arrière :
#
#   ./deploy/deployer.sh <tag>          # tag = SHA complet du commit (ex. 3f2c…), ou « main »
#
# Étapes : contrôle des fichiers de secrets, téléchargement des images, check --deploy avec
# la nouvelle image, sauvegarde de la base (si configurée), migrations, redémarrage des
# services avec attente de leur santé, enregistrement de la version, contrôle MFA.
# Aucune migration n'est annulée automatiquement : voir « Retour arrière » dans
# docs/deploiement.md.
set -euo pipefail
# shellcheck source=deploy/commun.sh
source "$(dirname "${BASH_SOURCE[0]}")/commun.sh"

TAG="${1:-}"
[[ "$TAG" =~ ^[A-Za-z0-9._-]{1,128}$ ]] || echec "usage : $0 <tag> (lettres, chiffres, . _ -)"
cd "$RACINE"
[[ -f .env ]] || echec ".env absent dans $RACINE (voir docs/deploiement.md)"
for fichier in .env .env.db .env.sauvegarde; do
	verifier_droits "$RACINE/$fichier"
done
# .env est transmis à web, worker et beat : ni secret de sauvegarde, ni mot de passe du
# superutilisateur PostgreSQL (ils vont dans .env.sauvegarde et .env.db).
if grep -qE '^(SAUVEGARDE_[A-Z_]*|POSTGRES_PASSWORD)=' .env; then
	echec ".env contient des variables SAUVEGARDE_* ou POSTGRES_PASSWORD : les déplacer dans .env.sauvegarde / .env.db"
fi

exec 9>"$RACINE/.deploiement.lock"
flock -n 9 || echec "un déploiement est déjà en cours"

export MAFOA_TAG="$TAG"
precedent="$(tag_deploye)"
journal "Déploiement de $TAG (version en place : $precedent)"

compose config --quiet || echec "docker-compose.prod.yml ou .env invalide"
# Tags = SHA de commit, immuables : seules les images absentes sont téléchargées.
compose pull --quiet --policy missing

# Services d'infrastructure (Redis, et PostgreSQL si le profil « db » est actif).
infra=(redis)
if grep -qx db < <(compose config --services); then
	infra+=(db)
fi
compose up -d --wait --wait-timeout 120 "${infra[@]}"

# Contrôle de la configuration de production avec la NOUVELLE image, avant toute écriture.
journal "Contrôle de la configuration (check --deploy)"
compose run --rm --no-deps web python manage.py check --deploy --fail-level WARNING

# Sauvegarde avant migration : obligatoire dès que les sauvegardes sont configurées.
if [[ -f "$FICHIER_ENV_SAUVEGARDE" && -n "$(lire_sauvegarde SAUVEGARDE_AGE_DESTINATAIRES)" ]]; then
	"$RACINE/deploy/sauvegarde.sh" --etiquette avant-deploiement \
		|| echec "sauvegarde avant déploiement impossible : déploiement interrompu"
else
	journal "ATTENTION : sauvegardes non configurées (.env.sauvegarde absent ou SAUVEGARDE_AGE_DESTINATAIRES vide)"
fi

journal "Migrations"
compose run --rm --no-deps web python manage.py migrate --noinput

journal "Redémarrage des services"
compose up -d --remove-orphans --wait --wait-timeout 300

# Version en service enregistrée dès que les services tournent (sains) avec la nouvelle image.
if [[ "$precedent" != "$TAG" ]]; then
	printf '%s\n' "$precedent" >"$RACINE/.tag-precedent"
fi
printf '%s\n' "$TAG" >"$RACINE/.tag-deploye"

journal "Contrôles après déploiement"
compose exec -T web python manage.py rechiffrer_mfa --verifier

# Images inutilisées de plus de 30 jours (les versions récentes restent pour un retour arrière).
docker image prune --all --force --filter "until=720h" >/dev/null || true
journal "Déploiement de $TAG terminé"
