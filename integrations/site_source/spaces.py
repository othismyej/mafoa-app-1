"""Lecture des pièces du site dans DigitalOcean Spaces (KAN-27), en lecture seule.

- Client S3 (``boto3``) : endpoint, région, bucket et clés **en variables d'environnement**
  (``SPACES_*``), jamais dans le dépôt. Seules opérations appelées : ``HeadObject`` (taille
  annoncée, même droit ``s3:GetObject``) et ``GetObject``. Jamais ``ListBucket``, jamais
  d'écriture, jamais d'URL signée.
- Garde ``stockage.cle_objet_autorisee`` avant **tout** appel (préfixes des dossiers de
  candidature et des CV, ``..`` refusé), en plus de celle du chemin commun ``base.lire_piece``.
- Taille bornée (``max_bytes`` de l'appelant, plafonné par ``SPACES_LECTURE_MAX_BYTES``) : la
  taille annoncée est contrôlée avant le téléchargement, puis le corps est lu par blocs sans
  jamais dépasser ``max_bytes + 1`` octets.
- Délai total (``timeout`` de l'appelant, à défaut ``SPACES_TIMEOUT``) : ``TimeoutError``.
- Empreinte SHA-256 contrôlée quand elle est connue (``sha256_attendu``) :
  ``EmpreinteDivergente``.
- Aucune copie : le contenu est rendu en mémoire, jamais écrit sur disque.
- Jamais la clé d'objet dans un message d'erreur ni dans un journal : les anciens chemins du
  site contiennent la CIN.
"""

from __future__ import annotations

import functools
import hashlib
import time
from dataclasses import dataclass

from .base import CleNonAutorisee, PieceTooLarge
from .stockage import cle_objet_autorisee

#: Taille des blocs lus dans le corps de la réponse.
BLOC = 64 * 1024
#: Codes d'erreur S3 traduits en « objet absent ».
CODES_ABSENT = frozenset({"NoSuchKey", "404", "NotFound"})


class EmpreinteDivergente(ValueError):
    """Contenu lu dont l'empreinte SHA-256 diffère de l'empreinte attendue (KAN-27)."""

    def __init__(self, constatee: str):
        self.constatee = constatee
        super().__init__("Empreinte du fichier lu différente de l'empreinte attendue.")


class SpacesNonConfigure(RuntimeError):
    """Variables ``SPACES_*`` absentes : lecture des pièces impossible."""


class SpacesIndisponible(OSError):
    """Erreur du stockage (droits, réseau, réponse inattendue). Message sans clé d'objet."""


@dataclass(frozen=True)
class ConfigurationSpaces:
    endpoint_url: str
    bucket: str
    region: str
    access_key_id: str
    secret_access_key: str
    max_bytes: int
    timeout: float

    @classmethod
    def depuis_settings(cls) -> ConfigurationSpaces:
        from django.conf import settings

        config = cls(
            endpoint_url=settings.SPACES_ENDPOINT_URL,
            bucket=settings.SPACES_BUCKET,
            region=settings.SPACES_REGION,
            access_key_id=settings.SPACES_ACCESS_KEY_ID,
            secret_access_key=settings.SPACES_SECRET_ACCESS_KEY,
            max_bytes=settings.SPACES_LECTURE_MAX_BYTES,
            timeout=settings.SPACES_TIMEOUT,
        )
        manquantes = config.manquantes()
        if manquantes:
            raise SpacesNonConfigure(
                "Lecture des pièces impossible : variables non renseignées ("
                + ", ".join(manquantes)
                + ")."
            )
        return config

    def manquantes(self) -> list[str]:
        noms = {
            "SPACES_ENDPOINT_URL": self.endpoint_url,
            "SPACES_BUCKET": self.bucket,
            "SPACES_REGION": self.region,
            "SPACES_ACCESS_KEY_ID": self.access_key_id,
            "SPACES_SECRET_ACCESS_KEY": self.secret_access_key,
        }
        return [nom for nom, valeur in noms.items() if not (valeur or "").strip()]


def creer_client(config: ConfigurationSpaces):
    """Client S3 vers Spaces. Délais de connexion et de lecture bornés, deux tentatives au plus,
    signature v4, adressage « virtual host » (format des endpoints Spaces)."""
    import boto3
    from botocore.config import Config

    return boto3.client(
        "s3",
        endpoint_url=config.endpoint_url,
        region_name=config.region,
        aws_access_key_id=config.access_key_id,
        aws_secret_access_key=config.secret_access_key,
        config=Config(
            signature_version="s3v4",
            connect_timeout=min(config.timeout, 10),
            read_timeout=config.timeout,
            retries={"max_attempts": 2, "mode": "standard"},
            s3={"addressing_style": "virtual"},
        ),
    )


def _code_erreur(exc) -> str:
    reponse = getattr(exc, "response", None) or {}
    return str((reponse.get("Error") or {}).get("Code") or "")


class LecteurSpaces:
    """Lecteur en lecture seule d'un bucket Spaces. ``client`` : client S3 déjà construit
    (tests : client stubbé par ``botocore.stub.Stubber``), sinon construit à la demande."""

    def __init__(self, config: ConfigurationSpaces, client=None):
        self.config = config
        self._client = client

    @property
    def client(self):
        if self._client is None:
            self._client = creer_client(self.config)
        return self._client

    def lire(
        self,
        cle: str,
        *,
        max_bytes: int | None = None,
        timeout: float | None = None,
        sha256_attendu: str | None = None,
    ) -> bytes:
        """Contenu de l'objet ``cle``. Lève ``CleNonAutorisee``, ``FileNotFoundError``,
        ``PieceTooLarge``, ``TimeoutError``, ``EmpreinteDivergente`` ou
        ``SpacesIndisponible`` (jamais la clé dans le message)."""
        from botocore.exceptions import (
            BotoCoreError,
            ClientError,
            ConnectTimeoutError,
            ReadTimeoutError,
        )

        if not cle_objet_autorisee(cle):
            raise CleNonAutorisee("Clé d'objet non autorisée à la lecture.")
        plafond = self.config.max_bytes
        borne = plafond if max_bytes is None else min(max_bytes, plafond)
        delai = self.config.timeout if timeout is None else timeout
        echeance = time.monotonic() + delai
        try:
            tete = self.client.head_object(Bucket=self.config.bucket, Key=cle)
            taille = tete.get("ContentLength")
            if isinstance(taille, int) and taille > borne:
                raise PieceTooLarge(taille)
            self._verifier_delai(echeance)
            reponse = self.client.get_object(Bucket=self.config.bucket, Key=cle)
            contenu = self._lire_corps(reponse["Body"], borne, echeance)
        except (ConnectTimeoutError, ReadTimeoutError):
            raise TimeoutError("Délai de lecture de la pièce dépassé.") from None
        except ClientError as exc:
            code = _code_erreur(exc)
            if code in CODES_ABSENT:
                raise FileNotFoundError("Pièce introuvable dans le stockage.") from None
            raise SpacesIndisponible(f"Lecture de la pièce refusée ({code or 'erreur'}).") from None
        except BotoCoreError as exc:
            raise SpacesIndisponible(
                f"Stockage des pièces indisponible ({type(exc).__name__})."
            ) from None
        if sha256_attendu:
            constatee = hashlib.sha256(contenu).hexdigest()
            if constatee != sha256_attendu.strip().lower():
                raise EmpreinteDivergente(constatee)
        return contenu

    @staticmethod
    def _verifier_delai(echeance: float) -> None:
        if time.monotonic() > echeance:
            raise TimeoutError("Délai de lecture de la pièce dépassé.")

    def _lire_corps(self, corps, borne: int, echeance: float) -> bytes:
        """Lecture par blocs, jamais plus de ``borne + 1`` octets ; ``PieceTooLarge(None)`` si
        l'objet a grossi entre ``HeadObject`` et ``GetObject``."""
        morceaux, lus = [], 0
        try:
            while True:
                self._verifier_delai(echeance)
                bloc = corps.read(min(BLOC, borne + 1 - lus))
                if not bloc:
                    break
                morceaux.append(bloc)
                lus += len(bloc)
                if lus > borne:
                    raise PieceTooLarge(None)
        finally:
            fermer = getattr(corps, "close", None)
            if fermer is not None:
                fermer()
        return b"".join(morceaux)


@functools.lru_cache(maxsize=4)
def _lecteur(config: ConfigurationSpaces) -> LecteurSpaces:
    return LecteurSpaces(config)


def lecteur_par_defaut() -> LecteurSpaces:
    """Lecteur construit depuis les réglages ``SPACES_*`` (client réutilisé tant que la
    configuration ne change pas). ``SpacesNonConfigure`` si une variable manque."""
    return _lecteur(ConfigurationSpaces.depuis_settings())
