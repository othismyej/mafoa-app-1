"""Acceptation humaine d'une nouvelle empreinte de pièce (spec KAN-48).

Après un changement de contenu à la source (anomalie ``empreinte_differente``, KAN-35), un
membre de la direction accepte la nouvelle version : la pièce est relue à la source (lecture
bornée), l'empreinte recalculée doit être celle constatée dans l'anomalie, puis, sous verrou,
l'empreinte et la taille de la pièce sont mises à jour, l'anomalie est résolue, le journal
d'audit est alimenté et la relecture IA est mise en file. Aucun effet sur le statut ni sur les
décisions (humain dans la boucle). Le contenu de la pièce n'est jamais conservé.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext as _

from apps.audit.models import AuditAction
from apps.audit.services import log
from apps.evaluation import decisions
from apps.evaluation.decisions import DecisionError
from apps.evaluation.models import Anomalie, Decision
from integrations.site_source.base import CleNonAutorisee, PieceTooLarge, get_source, lire_piece

from . import pieces as pieces_service
from .models import Candidature, Piece

logger = logging.getLogger(__name__)

OPERATION = "acceptation_empreinte"

# Issue de la mise en file de la relecture IA (règle 8).
RELECTURE_EN_FILE = "en_file"
RELECTURE_DEJA = "deja_en_cours_ou_lue"
RELECTURE_NON_CONCERNEE = "non_concernee"
RELECTURE_IA_INDISPONIBLE = "ia_indisponible"


class AcceptationError(Exception):
    """Acceptation refusée : rien n'est écrit (hors trace du refus)."""

    def __init__(self, message: str, code: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status


@dataclass(frozen=True)
class Acceptation:
    anomalie: Anomalie
    piece: Piece
    decision_existante: bool
    relecture: str


def _motif(motif: str | None) -> str:
    try:
        return decisions.nettoyer_motif(motif)
    except DecisionError as exc:
        raise AcceptationError(exc.message, exc.code) from exc


def _lire(piece: Piece) -> bytes:
    """Relecture bornée à la source (règles 4 et 6). Jamais la clé ni le nom de fichier dans
    les messages ou le journal applicatif."""
    try:
        content = lire_piece(
            get_source(),
            piece.storage_key,
            max_bytes=settings.PIECE_SYNC_MAX_BYTES,
            timeout=settings.PIECE_SOURCE_TIMEOUT,
        )
    except PieceTooLarge as exc:
        raise AcceptationError(
            _(
                "Pièce trop volumineuse pour être relue à la source : la nouvelle version ne "
                "peut pas être acceptée (on ne peut pas accepter ce qu’on ne peut pas lire)."
            ),
            "trop_volumineuse",
            status=422,
        ) from exc
    except CleNonAutorisee as exc:
        raise AcceptationError(
            _("Emplacement du fichier non autorisé à la lecture : acceptation impossible."),
            "cle_non_autorisee",
            status=422,
        ) from exc
    except FileNotFoundError as exc:
        raise AcceptationError(
            _("Fichier introuvable à la source : acceptation impossible."),
            "introuvable",
            status=422,
        ) from exc
    except Exception as exc:  # noqa: BLE001 — toute erreur de la source : 503, jamais 500
        logger.warning("Relecture de la pièce #%s impossible : %s", piece.pk, type(exc).__name__)
        raise AcceptationError(
            _("Source des pièces momentanément indisponible. Réessayez dans quelques instants."),
            "source_indisponible",
            status=503,
        ) from None
    if not content:
        raise AcceptationError(
            _("Le fichier reçu de la source est vide : acceptation impossible."),
            "vide",
            status=422,
        )
    if len(content) > settings.PIECE_SYNC_MAX_BYTES:  # source qui ne respecte pas le contrat
        raise AcceptationError(
            _(
                "Pièce trop volumineuse pour être relue à la source : la nouvelle version ne "
                "peut pas être acceptée (on ne peut pas accepter ce qu’on ne peut pas lire)."
            ),
            "trop_volumineuse",
            status=422,
        )
    return content


def _deja_resolue() -> AcceptationError:
    return AcceptationError(
        _("Cette anomalie a déjà été résolue. La fiche a été actualisée."),
        "deja_resolue",
        status=409,
    )


def _relancer_lecture(piece: Piece, candidature: Candidature, user) -> tuple[str, dict]:
    """Remise en file de la lecture IA (règle 8) ; jamais bloquant pour l'acceptation."""
    from apps.documents import lecture

    if candidature.est_spontanee or not piece.est_courante or not lecture.lisible(piece):
        return RELECTURE_NON_CONCERNEE, {}
    try:
        rapport = lecture.mettre_en_file([piece], user=user)
    except lecture.LectureIndisponible:
        return RELECTURE_IA_INDISPONIBLE, {}
    statut = RELECTURE_EN_FILE if piece.pk in rapport.en_file else RELECTURE_DEJA
    return statut, rapport.as_metadata()


def _constat_perime() -> AcceptationError:
    return AcceptationError(
        _(
            "Ce constat est périmé : l’empreinte enregistrée de la pièce a changé depuis. "
            "Rien n’a été enregistré. La fiche a été actualisée."
        ),
        "constat_perime",
        status=409,
    )


def accepter(
    anomalie_id: int,
    user,
    motif: str | None,
    confirmation: str | None,
    request=None,
    *,
    empreinte_formulaire: str | None = None,
):
    """Accepte l'empreinte constatée dans l'anomalie comme nouvelle référence de la pièce.

    ``empreinte_formulaire`` : empreinte constatée affichée à l'utilisateur (champ caché) ;
    elle doit être celle de l'anomalie au moment de l'envoi.

    Lève :class:`AcceptationError` (rien n'est écrit) ; renvoie :class:`Acceptation`.
    """
    anomalie = Anomalie.objects.select_related("piece").get(pk=anomalie_id)
    if anomalie.type != Anomalie.Type.EMPREINTE_DIFFERENTE or anomalie.piece_id is None:
        raise AcceptationError(
            _("Cette action ne concerne que les anomalies d’empreinte de pièce."),
            "type_incompatible",
        )
    motif = _motif(motif)
    if confirmation != "1":
        raise AcceptationError(
            _("Cochez la case pour confirmer avoir vérifié la nouvelle version de la pièce."),
            "confirmation_absente",
        )
    if anomalie.resolue:
        raise _deja_resolue()
    piece = anomalie.piece
    constatee = pieces_service.empreinte_constatee(anomalie)
    attendue = pieces_service.empreinte_attendue(anomalie)
    if (empreinte_formulaire or "").strip().lower() != (constatee or ""):
        # Le formulaire ne montrait pas cette empreinte : l'utilisateur n'a pas vérifié la
        # version qu'il accepterait.
        raise AcceptationError(
            _(
                "L’empreinte affichée dans le formulaire ne correspond pas à celle de "
                "l’anomalie. Rien n’a été enregistré. La fiche a été actualisée."
            ),
            "empreinte_formulaire",
            status=409,
        )
    # Contrôle anticipé (sans lecture inutile de la source), refait sous verrou ; une version
    # déjà acceptée est signalée comme telle sous verrou.
    if (piece.sha256 or "").strip().lower() not in (attendue, constatee):
        raise _constat_perime()

    content = _lire(piece)
    nouvelle = pieces_service.empreinte(content)
    taille = len(content)
    del content
    if nouvelle != constatee:
        if nouvelle == (piece.sha256 or "").strip().lower():
            message = _(
                "Le contenu à la source correspond de nouveau à l’empreinte enregistrée : il n’y "
                "a pas de nouvelle version à accepter. Résolvez l’anomalie si besoin."
            )
        elif constatee is None:
            message = _(
                "L’empreinte constatée n’avait pas pu être calculée et le contenu actuel à la "
                "source n’a pas été vérifié : relancez la synchronisation pour obtenir un "
                "nouveau constat. Rien n’a été enregistré."
            )
        else:
            message = _(
                "Le contenu de la pièce a encore changé à la source depuis le constat de "
                "l’anomalie. Rien n’a été enregistré : vérifiez de nouveau la pièce."
            )
        raise AcceptationError(message, "contenu_change", status=409)

    with transaction.atomic():
        piece = Piece.objects.select_for_update().get(pk=piece.pk)
        anomalie = Anomalie.objects.select_for_update().get(pk=anomalie.pk)
        if anomalie.resolue:
            raise _deja_resolue()
        avant = {"sha256": piece.sha256, "taille": piece.taille}
        enregistree = (piece.sha256 or "").strip().lower()
        if enregistree == nouvelle:
            raise AcceptationError(
                _("Cette version de la pièce a déjà été acceptée. La fiche a été actualisée."),
                "deja_acceptee",
                status=409,
            )
        if enregistree != attendue:
            # Constat fait sur une autre empreinte de référence (acceptation intermédiaire).
            raise _constat_perime()
        piece.sha256 = nouvelle
        piece.taille = taille
        piece.save(update_fields=["sha256", "taille"])
        anomalie.resolue = True
        anomalie.resolue_par = user
        anomalie.resolue_le = timezone.now()
        anomalie.issue_resolution = Anomalie.Issue.CONFIRMEE
        anomalie.motif_resolution = motif
        # Marque d'acceptation : borne le dédoublonnage des constats suivants (KAN-35).
        # Horodatage ISO conservé dans ``details`` : la réouverture KAN-42 efface ``resolue_le``
        # mais pas cette marque, qui reste la borne du dédoublonnage.
        anomalie.details = {
            **(anomalie.details or {}),
            pieces_service.DETAIL_ACCEPTATION: anomalie.resolue_le.isoformat(),
        }
        anomalie.save(
            update_fields=[
                "resolue",
                "resolue_par",
                "resolue_le",
                "issue_resolution",
                "motif_resolution",
                "details",
            ]
        )
        candidature = Candidature.objects.get(pk=piece.candidature_id)
        decision_existante = Decision.objects.filter(candidature_id=candidature.pk).exists()
        relecture, rapport = _relancer_lecture(piece, candidature, user)
        references = {
            "operation": OPERATION,
            "piece_id": piece.pk,
            "candidature_id": piece.candidature_id,
            "anomalie_id": anomalie.pk,
            "motif": motif,
        }
        # Avant / après limités aux empreintes et tailles : ni nom de fichier ni clé de stockage.
        log(
            AuditAction.UPDATE,
            actor=user,
            obj=piece,
            object_repr=f"Pièce #{piece.pk} (Candidature #{piece.candidature_id})",
            before=avant,
            after={"sha256": nouvelle, "taille": taille},
            request=request,
            metadata={
                **references,
                "decision_existante": decision_existante,
                "relecture_ia": relecture,
                **rapport,
            },
        )
        log(
            AuditAction.UPDATE,
            actor=user,
            obj=anomalie,
            object_repr=f"Anomalie #{anomalie.pk} (Candidature #{anomalie.candidature_id})",
            before={"resolue": False, "issue_resolution": ""},
            after={"resolue": True, "issue_resolution": str(Anomalie.Issue.CONFIRMEE)},
            request=request,
            metadata=references,
        )
    return Acceptation(anomalie, piece, decision_existante, relecture)
