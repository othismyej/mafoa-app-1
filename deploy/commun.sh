# shellcheck shell=bash
# Fonctions communes aux scripts de deploy/ (KAN-23). À sourcer, pas à exécuter.

RACINE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
COMPOSE_FICHIER="$RACINE/docker-compose.prod.yml"
FICHIER_ENV="${FICHIER_ENV:-$RACINE/.env}"
FICHIER_ENV_SAUVEGARDE="${FICHIER_ENV_SAUVEGARDE:-$RACINE/.env.sauvegarde}"

journal() { printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*" >&2; }
echec() {
	journal "ERREUR : $*"
	exit 1
}

# Lit une variable d'un fichier KEY=valeur sans l'exécuter (jamais de « source .env » : une
# valeur peut contenir des caractères interprétés par le shell). Retire des guillemets.
lire_fichier() {
	local fichier="$1" nom="$2" defaut="${3:-}" valeur
	[[ -f "$fichier" ]] || echec "fichier introuvable : $fichier"
	valeur="$(grep -E "^${nom}=" "$fichier" | tail -n 1 | cut -d= -f2- || true)"
	valeur="${valeur%$'\r'}"
	if [[ "$valeur" =~ ^\"(.*)\"$ || "$valeur" =~ ^\'(.*)\'$ ]]; then
		valeur="${BASH_REMATCH[1]}"
	fi
	printf '%s' "${valeur:-$defaut}"
}

# .env : variables de l'application (lues aussi par les conteneurs web, worker, beat).
lire_env() { lire_fichier "$FICHIER_ENV" "$@"; }

# .env.sauvegarde : variables des sauvegardes, lues par deploy/*.sh SEULEMENT.
lire_sauvegarde() { lire_fichier "$FICHIER_ENV_SAUVEGARDE" "$@"; }

# Un fichier de secrets ne doit être lisible que par son propriétaire (chmod 600).
verifier_droits() {
	local fichier="$1" droits
	[[ -f "$fichier" ]] || return 0
	droits="$(stat -c '%a' "$fichier")"
	if ((8#$droits & 8#077)); then
		echec "$fichier est lisible par d'autres comptes (droits $droits) : chmod 600 $fichier"
	fi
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
