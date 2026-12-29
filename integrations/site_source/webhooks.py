"""Réception des webhooks signés du site (KAN-28) : ``POST /integrations/webhooks/site/``.

Contrat (détaillé pour le développeur du site dans ``docs/site/webhooks-a-ajouter.md``) :

- en-têtes ``Content-Type: application/json``, ``X-Mafoa-Timestamp: <secondes Unix>``,
  ``X-Mafoa-Signature: v1=<hex>`` (plusieurs signatures séparées par des virgules admises,
  pour la rotation du secret) ;
- signature = HMAC-SHA256(secret, ``"<timestamp>." + corps brut``), en hexadécimal ;
- corps JSON strict, **identifiants seulement** : ``{"event_id": "<uuid>", "type":
  "candidature.created", "object_id": "CA-…"}`` ; toute autre clé est refusée (aucune donnée
  personnelle ne peut transiter par ce canal).

Contrôles, dans l'ordre : secret configuré (sinon 404), méthode POST (405), débit par adresse
IP (429 ; IPv6 comptée par réseau /64), ``application/json`` (415), taille annoncée et lue
(411 / 413), signature et horodatage (401, réponse identique quel que soit le défaut), corps
(400), rejeu (200 sans nouvelle synchronisation). Un webhook accepté (202) n'exécute rien de
lourd : il met en file, après validation de la transaction, une synchronisation incrémentale
regroupée.

Journal technique, sans donnée personnelle :

- **avant** une signature valide, aucune ligne par requête : un compteur par motif et par
  minute (``RefusWebhookAgrege``), et au-delà de ``SITE_WEBHOOK_PLAFOND_NON_SIGNEES_PAR_MINUTE``
  refus par minute (toutes adresses), réponse 429 sans aucune écriture ;
- **après** une signature valide : une ligne ``WebhookRecu`` (statut, motif, identifiant
  d'événement, type, secret utilisé) ;
- journal applicatif ``mafoa.site_source.webhooks`` : motif seulement.

Ni l'identifiant de l'objet, ni l'adresse IP, ni le corps ne sont conservés.

Redis (cache) indisponible : la limitation de débit échoue et la requête répond 500 ; le site
renvoie l'événement plus tard (le rattrapage des 15 min le couvre de toute façon).
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import logging
import re
import time
import uuid

from django.conf import settings
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.db.models import F
from django.http import Http404, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator, model_validator

from apps.audit.services import client_ip

from .models import RefusWebhookAgrege, WebhookRecu

logger = logging.getLogger("mafoa.site_source.webhooks")

EN_TETE_HORODATAGE = "HTTP_X_MAFOA_TIMESTAMP"
EN_TETE_SIGNATURE = "HTTP_X_MAFOA_SIGNATURE"
VERSION_SIGNATURE = "v1"

#: Types d'événements admis. ``ping`` : test de configuration, aucune synchronisation.
TYPES_EVENEMENTS = frozenset(
    {
        "candidature.created",
        "candidature.updated",
        "candidature.deleted",
        "piece.created",
        "piece.updated",
        "candidat.updated",
        "ping",
    }
)
#: Identifiant d'objet côté site : format court, sans espace (jamais conservé).
_OBJET_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_:-]{0,79}")
_HORODATAGE = re.compile(r"[0-9]{1,12}")
_HEX = re.compile(r"[0-9a-f]{64}")

M = WebhookRecu.Motif


class EvenementSite(BaseModel):
    """Corps d'un webhook : identifiants et type d'événement uniquement."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    event_id: str
    type: str
    object_id: str | None = None

    @field_validator("event_id")
    @classmethod
    def _uuid(cls, v: str) -> str:
        return str(uuid.UUID(v))

    @field_validator("type")
    @classmethod
    def _type(cls, v: str) -> str:
        if v not in TYPES_EVENEMENTS:
            raise ValueError("type inconnu")
        return v

    @field_validator("object_id")
    @classmethod
    def _objet(cls, v: str | None) -> str | None:
        if v is not None and not _OBJET_ID.fullmatch(v):
            raise ValueError("identifiant d'objet invalide")
        return v

    @model_validator(mode="after")
    def _objet_obligatoire(self):
        """``object_id`` obligatoire pour tout type sauf ``ping``."""
        if self.type != "ping" and self.object_id is None:
            raise ValueError("object_id obligatoire")
        return self


def signer(secret: str, horodatage: str, corps: bytes) -> str:
    """Signature ``v1`` d'un corps (hexadécimal) : HMAC-SHA256 de ``"<horodatage>." + corps``."""
    message = horodatage.encode("ascii") + b"." + corps
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def _secrets() -> list[tuple[str, str]]:
    return [
        (nom, valeur)
        for nom, valeur in (
            (WebhookRecu.Secret.COURANT, settings.SITE_WEBHOOK_SECRET),
            (WebhookRecu.Secret.PRECEDENT, settings.SITE_WEBHOOK_SECRET_PRECEDENT),
        )
        if valeur
    ]


def verifier_signature(en_tete: str, horodatage: str, corps: bytes) -> str | None:
    """Nom du secret (``courant`` / ``precedent``) dont une signature de l'en-tête est valide,
    sinon ``None``. Comparaison à temps constant ; toutes les combinaisons sont évaluées."""
    candidates = []
    for partie in en_tete.split(","):
        version, _, valeur = partie.strip().partition("=")
        if version == VERSION_SIGNATURE and _HEX.fullmatch(valeur):
            candidates.append(valeur)
    trouve = None
    for nom, secret in _secrets():
        attendue = signer(secret, horodatage, corps)
        for valeur in candidates[:4]:
            if hmac.compare_digest(attendue, valeur) and trouve is None:
                trouve = nom
    return trouve


def cle_reseau(ip: str | None) -> str:
    """Adresse comptée par la limitation de débit : l'adresse IPv4 elle-même, le réseau /64
    d'une adresse IPv6 (un hôte IPv6 dispose couramment d'un /64 entier : compter chaque
    adresse rendrait la limite contournable)."""
    try:
        adresse = ipaddress.ip_address((ip or "").strip())
    except ValueError:
        return "inconnue"
    if adresse.version == 6:
        return str(ipaddress.ip_network(f"{adresse}/64", strict=False))
    return str(adresse)


def _compter(cle: str) -> int:
    """Compteur d'une fenêtre d'une minute dans le cache partagé."""
    if cache.add(cle, 1, timeout=60):
        return 1
    try:
        return cache.incr(cle)
    except ValueError:  # expirée entre-temps
        cache.add(cle, 1, timeout=60)
        return 1


def _minute():
    return timezone.now().replace(second=0, microsecond=0)


def _debit_depasse(request) -> bool:
    """Limitation simple : ``SITE_WEBHOOK_LIMITE_PAR_MINUTE`` requêtes par adresse (IPv4) ou
    réseau /64 (IPv6) et par minute. Clé : empreinte de l'adresse, jamais l'adresse."""
    empreinte = hashlib.sha256(cle_reseau(client_ip(request)).encode()).hexdigest()[:24]
    return _compter(f"site_source:webhook:debit:{empreinte}") > (
        settings.SITE_WEBHOOK_LIMITE_PAR_MINUTE
    )


def _repondre(statut_http: int, accepte: bool) -> JsonResponse:
    """Réponse sans détail exploitable : seul le code HTTP distingue les cas."""
    reponse = JsonResponse({"statut": "accepte" if accepte else "refuse"}, status=statut_http)
    reponse["Cache-Control"] = "no-store"
    return reponse


def _refuser(motif: str, statut_http: int, **champs) -> JsonResponse:
    """Refus **après** une signature valide : une ligne ``WebhookRecu``."""
    WebhookRecu.objects.create(statut=WebhookRecu.Statut.REFUSE, motif=motif, **champs)
    logger.warning("Webhook du site refusé : %s", motif)
    return _repondre(statut_http, accepte=False)


def _compter_refus_agrege(motif: str) -> None:
    minute = _minute()
    lignes = RefusWebhookAgrege.objects.filter(minute=minute, motif=motif)
    if lignes.update(nombre=F("nombre") + 1):
        return
    try:
        with transaction.atomic():
            RefusWebhookAgrege.objects.create(minute=minute, motif=motif, nombre=1)
    except IntegrityError:  # créée entre-temps par une requête concurrente
        lignes.update(nombre=F("nombre") + 1)


def _refuser_avant_signature(motif: str, statut_http: int) -> JsonResponse:
    """Refus **avant** une signature valide : aucune ligne par requête. Compteur agrégé par
    motif et par minute ; au-delà du plafond global par minute, 429 sans aucune écriture."""
    cle = f"site_source:webhook:non_signees:{_minute():%Y%m%d%H%M}"
    if _compter(cle) > settings.SITE_WEBHOOK_PLAFOND_NON_SIGNEES_PAR_MINUTE:
        if cache.add(cle + ":signale", 1, timeout=60):
            logger.warning("Webhooks du site : plafond de requêtes non signées atteint")
        return _repondre(429, accepte=False)
    _compter_refus_agrege(motif)
    logger.warning("Webhook du site refusé : %s", motif)
    return _repondre(statut_http, accepte=False)


def _programmer_synchronisation(recu_id: int) -> None:
    """Rappel ``on_commit`` : une seule synchronisation en file à la fois (regroupement des
    webhooks rapprochés, marque dans le cache). Si la mise en file échoue (broker
    indisponible), la marque est retirée, sinon les webhooks suivants ne programmeraient plus
    rien jusqu'à son expiration."""
    from .tasks import CLE_WEBHOOK_EN_ATTENTE, sync_webhook_task

    delai = settings.SITE_WEBHOOK_DELAI_SECONDES
    if not cache.add(CLE_WEBHOOK_EN_ATTENTE, 1, timeout=delai + 300):
        return
    try:
        sync_webhook_task.apply_async(countdown=delai)
    except Exception:
        cache.delete(CLE_WEBHOOK_EN_ATTENTE)
        raise
    WebhookRecu.objects.filter(pk=recu_id).update(tache_enfilee=True)


def _mettre_en_file(recu: WebhookRecu) -> None:
    """Programme la synchronisation après validation de la transaction. ``robust`` : une
    erreur (broker ou cache indisponible) est journalisée par Django sans changer la réponse
    déjà décidée (202) ; le rattrapage des 15 min couvre l'événement."""
    transaction.on_commit(lambda: _programmer_synchronisation(recu.pk), robust=True)


@csrf_exempt
def recevoir_webhook_site(request):
    if not settings.SITE_WEBHOOK_SECRET:
        raise Http404
    if request.method != "POST":
        reponse = _repondre(405, accepte=False)
        reponse["Allow"] = "POST"
        return reponse
    if _debit_depasse(request):
        logger.warning("Webhook du site refusé : débit dépassé")
        return _repondre(429, accepte=False)
    if request.content_type != "application/json":
        return _refuser_avant_signature(M.TYPE_CONTENU, 415)
    try:
        taille = int(request.META.get("CONTENT_LENGTH") or "")
    except ValueError:
        return _refuser_avant_signature(M.TAILLE, 411)
    if not 0 < taille <= settings.SITE_WEBHOOK_MAX_OCTETS:
        return _refuser_avant_signature(M.TAILLE, 413)
    corps = request.read(settings.SITE_WEBHOOK_MAX_OCTETS + 1)
    if len(corps) > settings.SITE_WEBHOOK_MAX_OCTETS:
        return _refuser_avant_signature(M.TAILLE, 413)

    horodatage = request.META.get(EN_TETE_HORODATAGE, "").strip()
    en_tete = request.META.get(EN_TETE_SIGNATURE, "").strip()
    if not horodatage or not en_tete:
        return _refuser_avant_signature(M.SIGNATURE_ABSENTE, 401)
    if not _HORODATAGE.fullmatch(horodatage):
        return _refuser_avant_signature(M.HORODATAGE_INVALIDE, 401)
    secret = verifier_signature(en_tete[:600], horodatage, corps)
    if secret is None:
        return _refuser_avant_signature(M.SIGNATURE_INVALIDE, 401)
    if abs(time.time() - int(horodatage)) > settings.SITE_WEBHOOK_TOLERANCE_SECONDES:
        return _refuser(M.HORS_FENETRE, 401, secret_utilise=secret)

    try:
        evenement = EvenementSite.model_validate_json(corps)
    except ValidationError:
        return _refuser(M.CORPS_INVALIDE, 400, secret_utilise=secret)

    evenement_id = uuid.UUID(evenement.event_id)
    try:
        with transaction.atomic():
            recu = WebhookRecu.objects.create(
                statut=WebhookRecu.Statut.ACCEPTE,
                evenement_id=evenement_id,
                type_evenement=evenement.type,
                secret_utilise=secret,
            )
    except IntegrityError:
        # Événement déjà accepté : 200 pour que le site cesse de le renvoyer, rien de relancé.
        WebhookRecu.objects.create(
            statut=WebhookRecu.Statut.REFUSE,
            motif=M.REJEU,
            evenement_id=evenement_id,
            type_evenement=evenement.type,
            secret_utilise=secret,
        )
        logger.info("Webhook du site déjà reçu (rejeu) : ignoré")
        return _repondre(200, accepte=True)

    if evenement.type != "ping":
        _mettre_en_file(recu)
    if secret == WebhookRecu.Secret.PRECEDENT:
        logger.warning("Webhook du site signé avec le secret précédent (rotation en cours)")
    logger.info("Webhook du site accepté : %s", evenement.type)
    return _repondre(202, accepte=True)
