"""Chiffrement des secrets de double authentification en base (KAN-18, règles 19 à 22).

allauth stocke le secret TOTP et la graine des codes de récupération dans
``mfa_authenticator.data`` et délègue leur chiffrement à l'adaptateur (identité par défaut).
Ici : Fernet (AES-128-CBC + HMAC-SHA256), clé dédiée ``MFA_ENCRYPTION_KEY`` ; les clés
listées dans ``MFA_ENCRYPTION_KEYS_ANCIENNES`` restent lisibles (rotation, ``MultiFernet``).

Une valeur chiffrée porte le préfixe ``fernet:`` : la migration de données et la commande
``rechiffrer_mfa`` savent ainsi ce qui l'est déjà (idempotence).
"""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Iterable

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured

PREFIXE = "fernet:"
# Champs de ``Authenticator.data`` qui contiennent un secret, par type d'authentificateur.
CHAMPS_SECRETS = {"totp": ("secret",), "recovery_codes": ("seed",)}
CHAMP_LISTE_SECRETS = "migrated_codes"  # codes de récupération importés (liste)


def cle_derivee(secret_key: str) -> str:
    """Clé Fernet dérivée de ``SECRET_KEY`` : acceptée en développement et en test seulement."""
    digest = hashlib.sha256(f"mafoa-mfa-encryption:{secret_key}".encode()).digest()
    return base64.urlsafe_b64encode(digest).decode()


def _fernet(cle: str) -> Fernet:
    try:
        return Fernet(cle.encode() if isinstance(cle, str) else cle)
    except (ValueError, TypeError) as exc:
        raise ImproperlyConfigured(
            "Clé MFA invalide : attendu une clé Fernet (32 octets en base64 url-safe)."
        ) from exc


def valider_cles(principale: str, anciennes: Iterable[str]) -> None:
    """Contrôle au démarrage : lève ``ImproperlyConfigured`` si une clé est invalide."""
    for cle in [principale, *anciennes]:
        if cle:
            _fernet(cle)


def _multifernet() -> MultiFernet:
    principale = settings.MFA_ENCRYPTION_KEY or cle_derivee(settings.SECRET_KEY)
    anciennes = [c for c in settings.MFA_ENCRYPTION_KEYS_ANCIENNES if c]
    return MultiFernet([_fernet(principale), *(_fernet(c) for c in anciennes)])


def est_chiffre(valeur) -> bool:
    return isinstance(valeur, str) and valeur.startswith(PREFIXE)


def chiffrer(texte: str) -> str:
    return PREFIXE + _multifernet().encrypt(texte.encode()).decode()


def dechiffrer(valeur: str) -> str:
    """Déchiffre une valeur ``fernet:…`` ; une valeur sans préfixe (antérieure à la migration
    0002 des comptes) est rendue telle quelle."""
    if not est_chiffre(valeur):
        return valeur
    try:
        return _multifernet().decrypt(valeur[len(PREFIXE) :].encode()).decode()
    except InvalidToken as exc:
        raise ImproperlyConfigured(
            "Secret de double authentification indéchiffrable : MFA_ENCRYPTION_KEY a changé "
            "sans que l'ancienne clé soit listée dans MFA_ENCRYPTION_KEYS_ANCIENNES."
        ) from exc


def _transformer_data(type_: str, data: dict, fonction) -> tuple[dict, bool]:
    data = dict(data)
    modifie = False
    for champ in CHAMPS_SECRETS.get(type_, ()):
        if champ in data and isinstance(data[champ], str):
            nouveau = fonction(data[champ])
            modifie |= nouveau != data[champ]
            data[champ] = nouveau
    if isinstance(data.get(CHAMP_LISTE_SECRETS), list):
        nouveaux = [fonction(v) for v in data[CHAMP_LISTE_SECRETS]]
        modifie |= nouveaux != data[CHAMP_LISTE_SECRETS]
        data[CHAMP_LISTE_SECRETS] = nouveaux
    return data, modifie


def chiffrer_data(type_: str, data: dict) -> tuple[dict, bool]:
    """Chiffre les secrets encore en clair (ne rechiffre pas ce qui l'est déjà)."""
    return _transformer_data(type_, data, lambda v: v if est_chiffre(v) else chiffrer(v))


def dechiffrer_data(type_: str, data: dict) -> tuple[dict, bool]:
    return _transformer_data(type_, data, dechiffrer)


def rechiffrer_data(type_: str, data: dict) -> tuple[dict, bool]:
    """Rechiffre avec la clé principale (après rotation) ; chiffre aussi ce qui est en clair."""
    return _transformer_data(type_, data, lambda v: chiffrer(dechiffrer(v)))


def appliquer(authentificateurs, transformation) -> int:
    """Applique ``transformation`` à chaque authentificateur ; renvoie le nombre modifié."""
    nombre = 0
    for auth in authentificateurs:
        data, modifie = transformation(auth.type, auth.data or {})
        if modifie:
            auth.data = data
            auth.save(update_fields=["data"])
            nombre += 1
    return nombre


def compter_en_clair(authentificateurs) -> int:
    """Nombre de valeurs secrètes sans préfixe ``fernet:`` (lecture seule)."""
    nombre = 0
    for auth in authentificateurs:
        data = auth.data or {}
        for champ in CHAMPS_SECRETS.get(auth.type, ()):
            if isinstance(data.get(champ), str) and not est_chiffre(data[champ]):
                nombre += 1
        for valeur in data.get(CHAMP_LISTE_SECRETS) or []:
            if isinstance(valeur, str) and not est_chiffre(valeur):
                nombre += 1
    return nombre
