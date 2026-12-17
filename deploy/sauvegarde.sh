#!/usr/bin/env bash
# Sauvegarde chiffrée de la base de l'application (KAN-23).
#
#   ./deploy/sauvegarde.sh [--etiquette <mot>]
#
# 1. pg_dump (format custom) de DATABASE_URL, via l'image postgres:16 (aucun client
#    PostgreSQL à installer sur le serveur) ;
# 2. chiffrement immédiat avec age et une ou plusieurs CLÉS PUBLIQUES
#    (SAUVEGARDE_AGE_DESTINATAIRES) : la clé privée n'est jamais sur le serveur, aucun dump en
#    clair n'est écrit sur disque ;
# 3. rotation locale : suppression des sauvegardes de plus de SAUVEGARDE_RETENTION_JOURS (14) ;
# 4. envoi facultatif vers un bucket S3-compatible DISTINCT du bucket du site, avec une clé
#    limitée à l'écriture (la rotation distante relève d'une règle de cycle de vie du bucket).
#
# Variables : .env.sauvegarde (chmod 600, jamais lu par un conteneur ; modèle
# deploy/env.sauvegarde.example) ; seule DATABASE_URL est lue dans .env.
# Prérequis sur le serveur : docker, age, flock.
set -euo pipefail
# shellcheck source=deploy/commun.sh
source "$(dirname "${BASH_SOURCE[0]}")/commun.sh"

ETIQUETTE="quotidienne"
while [[ $# -gt 0 ]]; do
	case "$1" in
	--etiquette)
		ETIQUETTE="${2:?--etiquette attend une valeur}"
		shift 2
		;;
	*) echec "option inconnue : $1" ;;
	esac
done
[[ "$ETIQUETTE" =~ ^[a-z0-9-]{1,40}$ ]] || echec "étiquette invalide (a-z, 0-9, -)"

command -v age >/dev/null || echec "age n'est pas installé (apt install age)"
[[ -f "$FICHIER_ENV_SAUVEGARDE" ]] || echec "$FICHIER_ENV_SAUVEGARDE introuvable (modèle : deploy/env.sauvegarde.example)"
verifier_droits "$FICHIER_ENV_SAUVEGARDE"
verifier_droits "$FICHIER_ENV"

DESTINATAIRES="$(lire_sauvegarde SAUVEGARDE_AGE_DESTINATAIRES)"
[[ -n "$DESTINATAIRES" ]] || echec "SAUVEGARDE_AGE_DESTINATAIRES vide dans .env.sauvegarde"
[[ "$DESTINATAIRES" == /* ]] || DESTINATAIRES="$RACINE/$DESTINATAIRES"
[[ -s "$DESTINATAIRES" ]] || echec "fichier de clés publiques age introuvable : $DESTINATAIRES"
if grep -q "AGE-SECRET-KEY" "$DESTINATAIRES"; then
	echec "$DESTINATAIRES contient une clé PRIVÉE age : seules les clés publiques vont sur le serveur"
fi

DOSSIER="$(lire_sauvegarde SAUVEGARDE_DOSSIER /var/backups/mafoa)"
RETENTION_JOURS="$(lire_sauvegarde SAUVEGARDE_RETENTION_JOURS 14)"
[[ "$RETENTION_JOURS" =~ ^[0-9]+$ && "$RETENTION_JOURS" -ge 1 ]] || echec "SAUVEGARDE_RETENTION_JOURS invalide"
IMAGE_PG="$(lire_sauvegarde SAUVEGARDE_IMAGE_POSTGRES postgres:16.6-alpine)"
RESEAU="$(lire_sauvegarde SAUVEGARDE_RESEAU_DOCKER mafoa_default)"
DATABASE_URL="$(lire_env DATABASE_URL)"
[[ -n "$DATABASE_URL" ]] || echec "DATABASE_URL vide dans .env"
export DATABASE_URL

# Envoi hors serveur : configuration contrôlée AVANT le dump.
BUCKET="$(lire_sauvegarde SAUVEGARDE_S3_BUCKET)"
ENDPOINT="$(lire_sauvegarde SAUVEGARDE_S3_ENDPOINT)"
if [[ -n "$BUCKET" ]]; then
	# Jamais le bucket du site (pièces des candidats) : CLAUDE.md §3.
	INTERDITS="$(lire_sauvegarde SAUVEGARDE_S3_BUCKETS_INTERDITS mafoamanagement)"
	IFS=',' read -r -a interdits <<<"$INTERDITS"
	for interdit in "${interdits[@]}"; do
		interdit="${interdit// /}"
		[[ -z "$interdit" ]] && continue
		if [[ "$BUCKET" == "$interdit" || "$ENDPOINT" == *"//$interdit."* ]]; then
			echec "SAUVEGARDE_S3_BUCKET : le bucket « $interdit » est interdit (bucket du site)"
		fi
	done
fi

exec 8>"$RACINE/.sauvegarde.lock"
flock -n 8 || echec "une sauvegarde est déjà en cours"

umask 077
mkdir -p "$DOSSIER"
chmod 700 "$DOSSIER"
horodatage="$(date -u +%Y%m%dT%H%M%SZ)"
nom="mafoa-${horodatage}-${ETIQUETTE}.dump.age"
partiel="$DOSSIER/.${nom}.partiel"
trap 'rm -f "$partiel"' EXIT

journal "Sauvegarde : $nom"
# L'URL (mot de passe compris) passe par l'environnement du conteneur, jamais en argument.
docker run --rm --network "$RESEAU" -e DATABASE_URL "$IMAGE_PG" \
	sh -c 'exec pg_dump --format=custom --compress=6 --dbname="$DATABASE_URL"' |
	age --encrypt --recipients-file "$DESTINATAIRES" >"$partiel"
[[ -s "$partiel" ]] || echec "sauvegarde vide"
mv "$partiel" "$DOSSIER/$nom"
sha256sum "$DOSSIER/$nom" | sed "s#$DOSSIER/##" >"$DOSSIER/$nom.sha256"
journal "Sauvegarde écrite : $DOSSIER/$nom ($(du -h "$DOSSIER/$nom" | cut -f1))"

# Rotation locale.
find "$DOSSIER" -maxdepth 1 -type f -name 'mafoa-*.dump.age*' \
	-mmin +$((RETENTION_JOURS * 1440)) -print -delete | sed 's#^#Rotation : suppression de #' >&2

# Envoi hors serveur (facultatif).
if [[ -n "$BUCKET" ]]; then
	PREFIXE="$(lire_sauvegarde SAUVEGARDE_S3_PREFIXE mafoa-ai)"
	AWS_ACCESS_KEY_ID="$(lire_sauvegarde SAUVEGARDE_S3_ACCESS_KEY_ID)"
	AWS_SECRET_ACCESS_KEY="$(lire_sauvegarde SAUVEGARDE_S3_SECRET_ACCESS_KEY)"
	AWS_DEFAULT_REGION="$(lire_sauvegarde SAUVEGARDE_S3_REGION us-east-1)"
	export AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_DEFAULT_REGION
	[[ -n "$AWS_ACCESS_KEY_ID" && -n "$AWS_SECRET_ACCESS_KEY" ]] || echec "clé S3 de sauvegarde incomplète"
	options=()
	[[ -n "$ENDPOINT" ]] && options+=(--endpoint-url "$ENDPOINT")
	IMAGE_AWS="$(lire_sauvegarde SAUVEGARDE_IMAGE_AWS amazon/aws-cli:2.22.0)"
	for fichier in "$nom" "$nom.sha256"; do
		docker run --rm \
			-e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY -e AWS_DEFAULT_REGION \
			-e AWS_REQUEST_CHECKSUM_CALCULATION=when_required \
			-e AWS_RESPONSE_CHECKSUM_VALIDATION=when_required \
			-v "$DOSSIER/$fichier:/sauvegarde/$fichier:ro" \
			"$IMAGE_AWS" s3 cp --only-show-errors "${options[@]}" \
			"/sauvegarde/$fichier" "s3://$BUCKET/$PREFIXE/$fichier"
	done
	journal "Sauvegarde envoyée : s3://$BUCKET/$PREFIXE/$nom"
fi
