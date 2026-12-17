#!/usr/bin/env bash
# Commande forcée de la clé SSH de déploiement (KAN-23), à installer HORS du dossier
# déployé (sinon chaque déploiement pourrait la remplacer) :
#
#   sudo install -o root -g root -m 755 deploy/ssh-commande.sh /usr/local/bin/mafoa-deploiement-ssh
#
# et dans ~deploy/.ssh/authorized_keys (une seule ligne) :
#
#   restrict,command="/usr/local/bin/mafoa-deploiement-ssh /opt/mafoa",from="<IP fixes>" ssh-ed25519 AAAA… deploiement-github
#
# (from= seulement si les connexions viennent d'adresses fixes : runner auto-hébergé, bastion ;
# les runners hébergés par GitHub n'en ont pas.)
#
# La clé ne permet alors que ces quatre opérations, sans shell, sans redirection de port :
#   recevoir                     archive tar.gz (stdin) de docker-compose.prod.yml et deploy/
#   connexion-registre <user>    docker login ghcr.io, jeton sur stdin
#   deployer <image> <tag>       vérifie MAFOA_IMAGE dans .env puis deploy/deployer.sh <tag>
#   deconnexion-registre         docker logout ghcr.io
set -euo pipefail

CHEMIN="${1:?usage : mafoa-deploiement-ssh <dossier de déploiement>}"
read -r -a commande <<<"${SSH_ORIGINAL_COMMAND:-}"

refuser() {
	printf 'Refusé : %s\n' "$*" >&2
	logger -t mafoa-deploiement "commande refusée" 2>/dev/null || true
	exit 2
}

[[ -d "$CHEMIN" ]] || refuser "dossier de déploiement absent"
cd "$CHEMIN"

case "${commande[0]:-}" in
recevoir)
	[[ ${#commande[@]} -eq 1 ]] || refuser "recevoir ne prend aucun argument"
	# Seuls ces deux membres sont extraits ; GNU tar refuse les chemins absolus et « .. ».
	exec tar --extract --gzip --file=- --no-same-owner --no-overwrite-dir \
		--directory="$CHEMIN" docker-compose.prod.yml deploy
	;;
connexion-registre)
	[[ ${#commande[@]} -eq 2 && "${commande[1]}" =~ ^[A-Za-z0-9-]{1,39}(\[bot\])?$ ]] ||
		refuser "utilisateur de registre invalide"
	exec docker login ghcr.io --username "${commande[1]}" --password-stdin
	;;
deployer)
	[[ ${#commande[@]} -eq 3 ]] || refuser "deployer <image> <tag>"
	image="${commande[1]}" tag="${commande[2]}"
	[[ "$image" =~ ^ghcr\.io/[a-z0-9._/-]{1,200}$ ]] || refuser "image invalide"
	[[ "$tag" =~ ^[0-9a-f]{40}$ ]] || refuser "tag invalide (SHA de commit attendu)"
	grep -qxF "MAFOA_IMAGE=$image" .env || refuser "MAFOA_IMAGE de .env différente de $image"
	exec ./deploy/deployer.sh "$tag"
	;;
deconnexion-registre)
	exec docker logout ghcr.io
	;;
*)
	refuser "commande non autorisée"
	;;
esac
