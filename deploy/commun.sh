# shellcheck shell=bash
# Fonctions communes aux scripts de deploy/ (KAN-23). À sourcer, pas à exécuter.

RACINE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
COMPOSE_FICHIER="$RACINE/docker-compose.prod.yml"
FICHIER_ENV="${FICHIER_ENV:-$RACINE/.env}"

journal() { printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >&2; }
echec() {
	journal "ERREUR : $*"
	exit 1
}

# Lit une variable du fichier .env sans l'exécuter (jamais de « source .env » : une valeur
# peut contenir des caractères interprétés par le shell). Retire des guillemets englobants.
lire_env() {
	local nom="$1" defaut="${2:-}" valeur
	[[ -f "$FICHIER_ENV" ]] || echec "fichier .env introuvable ($FICHIER_ENV)"
	valeur="$(grep -E "^${nom}=" "$FICHIER_ENV" | tail -n 1 | cut -d= -f2- || true)"
	valeur="${valeur%$'\r'}"
	if [[ "$valeur" =~ ^\"(.*)\"$ || "$valeur" =~ ^\'(.*)\'$ ]]; then
		valeur="${BASH_REMATCH[1]}"
	fi
	printf '%s' "${valeur:-$defaut}"
}

# Version d'image déployée (écrite par deployer.sh), sinon « main ».
tag_deploye() {
	if [[ -f "$RACINE/.tag-deploye" ]]; then
		cat "$RACINE/.tag-deploye"
	else
		printf 'main'
	fi
}

compose() {
	MAFOA_TAG="${MAFOA_TAG:-$(tag_deploye)}" docker compose \
		--project-directory "$RACINE" -f "$COMPOSE_FICHIER" "$@"
}
