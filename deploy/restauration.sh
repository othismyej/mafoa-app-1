#!/usr/bin/env bash
# Restauration d'une sauvegarde chiffrée (KAN-23). À lancer sur une machine qui détient la
# CLÉ PRIVÉE age (jamais stockée sur le serveur de production) et Docker.
#
# Test de restauration (aucune base existante touchée) : base PostgreSQL 16 jetable, sur un
# réseau Docker isolé, détruite à la fin.
#   ./deploy/restauration.sh --test --identite cle-privee.txt mafoa-….dump.age
#
# Restauration réelle : uniquement dans une base VIDE (nouvelle base, jamais par-dessus la
# base en service), puis bascule de DATABASE_URL. L'URL cible est lue dans la variable
# d'environnement CIBLE_DATABASE_URL (jamais en argument : visible dans la liste des processus).
#   CIBLE_DATABASE_URL='postgres://…/mafoa_restauree?sslmode=require' \
#     ./deploy/restauration.sh --vers-base-vide --identite cle-privee.txt mafoa-….dump.age
# SC2016 : variables volontairement développées dans le conteneur ; SC2317 et SC2329 : fonction de trap (selon la version de shellcheck).
# shellcheck disable=SC2016,SC2317,SC2329
set -euo pipefail

IMAGE_PG="${RESTAURATION_IMAGE_POSTGRES:-pgvector/pgvector:0.8.0-pg16}"
journal() { printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >&2; }
echec() {
	journal "ERREUR : $*"
	exit 1
}

MODE=""
IDENTITE=""
FICHIER=""
while [[ $# -gt 0 ]]; do
	case "$1" in
	--test | --vers-base-vide)
		MODE="$1"
		shift
		;;
	--identite)
		IDENTITE="${2:?--identite attend un fichier}"
		shift 2
		;;
	-*) echec "option inconnue : $1" ;;
	*)
		FICHIER="$1"
		shift
		;;
	esac
done
[[ -n "$MODE" ]] || echec "préciser --test ou --vers-base-vide"
[[ -f "$IDENTITE" ]] || echec "clé privée age introuvable (--identite)"
[[ -f "$FICHIER" ]] || echec "sauvegarde introuvable : $FICHIER"
command -v age >/dev/null || echec "age n'est pas installé"

if [[ -f "$FICHIER.sha256" ]]; then
	(cd "$(dirname "$FICHIER")" && sha256sum --check --quiet "$(basename "$FICHIER").sha256") ||
		echec "empreinte SHA-256 différente : sauvegarde altérée"
	journal "Empreinte SHA-256 vérifiée"
fi

# Requêtes de contrôle : volumes et dernières écritures, sans aucune donnée personnelle.
CONTROLES="
SELECT 'migrations appliquées', count(*)::text FROM django_migrations
UNION ALL SELECT 'dernière migration', max(applied)::text FROM django_migrations
UNION ALL SELECT 'comptes', count(*)::text FROM accounts_user
UNION ALL SELECT 'candidatures', count(*)::text FROM recruitment_candidature
UNION ALL SELECT 'pièces', count(*)::text FROM recruitment_piece
UNION ALL SELECT 'décisions', count(*)::text FROM evaluation_decision
UNION ALL SELECT 'journal d''audit', count(*)::text FROM audit_journalaudit
UNION ALL SELECT 'dernière entrée du journal', max(\"timestamp\")::text FROM audit_journalaudit
UNION ALL SELECT 'trigger ajout seul du journal', count(*)::text FROM pg_trigger
  WHERE tgrelid = 'audit_journalaudit'::regclass AND NOT tgisinternal;
"

dechiffrer() { age --decrypt --identity "$IDENTITE" "$FICHIER"; }

if [[ "$MODE" == "--test" ]]; then
	suffixe="$(date +%s)-$$"
	reseau="mafoa-restauration-$suffixe"
	conteneur="mafoa-restauration-$suffixe"
	mdp="$(head -c 24 /dev/urandom | base64 | tr -dc 'A-Za-z0-9')"
	nettoyer() {
		docker rm -f "$conteneur" >/dev/null 2>&1 || true
		docker network rm "$reseau" >/dev/null 2>&1 || true
	}
	trap nettoyer EXIT
	docker network create --internal "$reseau" >/dev/null
	docker run -d --name "$conteneur" --network "$reseau" \
		-e POSTGRES_PASSWORD="$mdp" -e POSTGRES_DB=restauration "$IMAGE_PG" >/dev/null
	journal "Base jetable démarrée ($IMAGE_PG)"
	for _ in $(seq 1 60); do
		docker exec "$conteneur" pg_isready -U postgres -d restauration -q 2>/dev/null && break
		sleep 1
	done
	docker exec "$conteneur" pg_isready -U postgres -d restauration -q || echec "base jetable indisponible"
	# Le script d'initialisation de l'image redémarre PostgreSQL une fois : on attend la stabilité.
	sleep 3
	docker exec "$conteneur" pg_isready -U postgres -d restauration -q || sleep 5
	debut=$(date +%s)
	dechiffrer | docker exec -i "$conteneur" pg_restore --username=postgres --dbname=restauration \
		--no-owner --no-acl --exit-on-error --single-transaction
	journal "Restauration terminée en $(($(date +%s) - debut)) s"
	docker exec -i "$conteneur" psql --username=postgres --dbname=restauration \
		--no-psqlrc --tuples-only --no-align --field-separator=' : ' -v ON_ERROR_STOP=1 \
		<<<"$CONTROLES"
	journal "Test de restauration RÉUSSI (base jetable supprimée)"
	exit 0
fi

# --vers-base-vide
[[ -n "${CIBLE_DATABASE_URL:-}" ]] || echec "CIBLE_DATABASE_URL non définie"
export CIBLE_DATABASE_URL
reseau_cible="${RESTAURATION_RESEAU_DOCKER:-bridge}"
pg() {
	docker run --rm -i --network "$reseau_cible" -e CIBLE_DATABASE_URL "$IMAGE_PG" "$@"
}
tables="$(pg sh -c 'psql "$CIBLE_DATABASE_URL" --no-psqlrc -tAc "SELECT count(*) FROM pg_tables WHERE schemaname = '"'"'public'"'"'"')"
[[ "$tables" == "0" ]] || echec "la base cible n'est pas vide ($tables tables) : restauration refusée"
dechiffrer | pg sh -c 'exec pg_restore --dbname="$CIBLE_DATABASE_URL" --no-owner --no-acl --exit-on-error --single-transaction'
pg sh -c 'psql "$CIBLE_DATABASE_URL" --no-psqlrc -tA -F " : " -v ON_ERROR_STOP=1' <<<"$CONTROLES"
journal "Restauration terminée. Basculer DATABASE_URL vers cette base puis redémarrer (docs/deploiement.md)."
