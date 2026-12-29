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
IP (429), ``application/json`` (415), taille annoncée et lue (411 / 413), signature et
horodatage (401, réponse identique quel que soit le défaut), corps (400), rejeu (200 sans
nouvelle synchronisation). Un webhook accepté (202) n'exécute rien de lourd : il met en file,
après validation de la transaction, une synchronisation incrémentale regroupée.

Journal technique : ``WebhookRecu`` (statut, motif, identifiant d'événement, type) et
journal applicatif ``mafoa.site_source.webhooks`` (motif seulement). Ni l'identifiant de
l'objet, ni l'adresse IP, ni le corps ne sont conservés.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import re
import time
import uuid

from django.conf import settings
from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.http import Http404, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from pydantic import BaseModel, ConfigDict, ValidationError, field_validator

from apps.audit.services import client_ip

from .models import WebhookRecu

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


def _debit_depasse(request) -> bool:
    """Limitation simple : ``SITE_WEBHOOK_LIMITE_PAR_MINUTE`` requêtes par adresse IP et par
    fenêtre d'une minute (cache partagé). Clé : empreinte de l'adresse, jamais l'adresse."""
    ip = client_ip(request) or "inconnue"
    cle = "site_source:webhook:debit:" + hashlib.sha256(ip.encode()).hexdigest()[:24]
    if cache.add(cle, 1, timeout=60):
        n = 1
    else:
        try:
            n = cache.incr(cle)
        except ValueError:  # expirée entre-temps
            cache.add(cle, 1, timeout=60)
            n = 1
    return n > settings.SITE_WEBHOOK_LIMITE_PAR_MINUTE


def _repondre(statut_http: int, accepte: bool) -> JsonResponse:
    """Réponse sans détail exploitable : seul le code HTTP distingue les cas."""
    reponse = JsonResponse({"statut": "accepte" if accepte else "refuse"}, status=statut_http)
    reponse["Cache-Control"] = "no-store"
    return reponse


def _refuser(motif: str, statut_http: int, **champs) -> JsonResponse:
    WebhookRecu.objects.create(statut=WebhookRecu.Statut.REFUSE, motif=motif, **champs)
    logger.warning("Webhook du site refusé : %s", motif)
    return _repondre(statut_http, accepte=False)


def _mettre_en_file() -> bool:
    """Met en file la synchronisation après validation de la transaction, une seule à la fois
    (regroupement des webhooks rapprochés). Vrai si une nouvelle tâche est programmée."""
    from .tasks import CLE_WEBHOOK_EN_ATTENTE, sync_webhook_task

    delai = settings.SITE_WEBHOOK_DELAI_SECONDES
    if not cache.add(CLE_WEBHOOK_EN_ATTENTE, 1, timeout=delai + 300):
        return False
    # ``robust`` : broker indisponible = erreur journalisée, réponse inchangée (le rattrapage
    # des 15 min couvre l'événement).
    transaction.on_commit(lambda: sync_webhook_task.apply_async(countdown=delai), robust=True)
    return True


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
        return _refuser(M.TYPE_CONTENU, 415)
    try:
        taille = int(request.META.get("CONTENT_LENGTH") or "")
    except ValueError:
        return _refuser(M.TAILLE, 411)
    if not 0 < taille <= settings.SITE_WEBHOOK_MAX_OCTETS:
        return _refuser(M.TAILLE, 413)
    corps = request.read(settings.SITE_WEBHOOK_MAX_OCTETS + 1)
    if len(corps) > settings.SITE_WEBHOOK_MAX_OCTETS:
        return _refuser(M.TAILLE, 413)

    horodatage = request.META.get(EN_TETE_HORODATAGE, "").strip()
    en_tete = request.META.get(EN_TETE_SIGNATURE, "").strip()
    if not horodatage or not en_tete:
        return _refuser(M.SIGNATURE_ABSENTE, 401)
    if not _HORODATAGE.fullmatch(horodatage):
        return _refuser(M.HORODATAGE_INVALIDE, 401)
    secret = verifier_signature(en_tete[:600], horodatage, corps)
    if secret is None:
        return _refuser(M.SIGNATURE_INVALIDE, 401)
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

    if evenement.type != "ping" and _mettre_en_file():
        recu.tache_enfilee = True
        recu.save(update_fields=["tache_enfilee"])
    if secret == WebhookRecu.Secret.PRECEDENT:
        logger.warning("Webhook du site signé avec le secret précédent (rotation en cours)")
    logger.info("Webhook du site accepté : %s", evenement.type)
    return _repondre(202, accepte=True)
