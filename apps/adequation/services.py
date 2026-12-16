"""Analyse d'adéquation CV / offre : lancement, exécution, péremption, lancement sur l'offre
(spec KAN-43, E et F).

Aide à la décision seulement : aucune fonction de ce module ne crée de ``Decision``, ne modifie
``Candidature.statut`` ni ne touche à ``VerificationEligibilite`` (règle 1).
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import timedelta

from django.conf import settings
from django.core import signing
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from ai.client import AIClient, AIError, ia_configuree
from ai.prompts import Prompt, load_prompt
from ai.schemas import AdequationCV
from apps.audit.models import AuditAction
from apps.audit.services import log
from apps.documents.lecture import MOTIFS as MOTIFS_LECTURE
from apps.documents.lecture import _noms_connus
from apps.evaluation.eligibility.engine import ENGINE_VERSION
from apps.recruitment.models import Candidature, OffreEmploi

from . import calcul, entree
from .analyse import consigne, contenu_suspect, interpreter, profil_cv, textes_reponse
from .confidentialite import (
    LEXIQUES_VERSION,
    retirer_donnees_sensibles,
    termes_interdits,
    valeurs_candidat,
)
from .models import AnalyseAdequation

logger = logging.getLogger(__name__)

PROMPT_NOM, PROMPT_VERSION = "adequation_cv", "2"
TACHE_IA = "adequation_cv"
CONFIANCE_PEU_FIABLE = 0.6
TEXTE_CV_MIN = 20

Statut = AnalyseAdequation.Statut

#: Refus de lancement (règles 4, 24, 25, 29, 33) : code → (message, statut HTTP).
REFUS = {
    "hors_offre": (
        _("L’analyse d’adéquation ne concerne que les candidatures à une offre d’emploi."),
        400,
    ),
    "ia_non_configuree": (_("Analyse IA indisponible : service non configuré."), 503),
    "aucun_cv": (_("Aucun CV reçu : l’analyse d’adéquation est impossible."), 400),
    "deja_en_cours": (_("Une analyse est déjà en cours pour cette candidature."), 409),
    "confirmation_requise": (
        _(
            "Le résultat actuel est à jour ; une nouvelle analyse sera créée et remplacera "
            "l’affichage."
        ),
        200,
    ),
}
#: Motifs d'échec affichés sur la fiche (jamais de contenu du dossier).
MOTIFS = {
    "cv_illisible": _("CV illisible : vérification humaine du CV requise."),
    "delai_depasse": _("Délai dépassé : l’analyse n’a pas abouti ; vous pouvez la relancer."),
    "controle_conformite": _(
        "Résultat écarté par le contrôle de conformité. Relancez l’analyse ; si le problème "
        "persiste, signalez-le à un administrateur."
    ),
    "file_indisponible": _("File de traitement indisponible : relancez l’analyse."),
    "erreur_interne": _(
        "L’analyse n’a pas abouti à la suite d’une erreur interne : vous pouvez la relancer."
    ),
    "hors_offre": REFUS["hors_offre"][0],
    **MOTIFS_LECTURE,
}


class AdequationIndisponible(Exception):
    """Lancement refusé : rien n'a été créé (sauf ``deja_en_cours`` : l'analyse active)."""

    def __init__(self, code: str, analyse: AnalyseAdequation | None = None):
        message, status = REFUS[code]
        super().__init__(str(message))
        self.code = code
        self.message = message
        self.status = status
        self.analyse = analyse


def get_client() -> AIClient:
    """Client IA de l'analyse (remplacé par un client simulé dans les tests et la démo)."""
    return AIClient()


def prompt() -> Prompt:
    return load_prompt(PROMPT_NOM, PROMPT_VERSION)


def delai_limite():
    return timezone.now() - timedelta(minutes=settings.ADEQUATION_DELAI_MINUTES)


# --------------------------------------------------------------------------------------
# Péremption (règle 27) — calculée à l'affichage, aucune écriture
# --------------------------------------------------------------------------------------


def contenu_change(analyse: AnalyseAdequation, empreinte: str, cv: entree.CVUtilise) -> bool:
    """L'offre ou le CV a changé depuis l'analyse (extraction supprimée comprise)."""
    if analyse.statut != Statut.TERMINEE:
        return False
    return (
        analyse.empreinte_offre != empreinte
        or analyse.extraction_id is None
        or analyse.extraction_id != cv.extraction_id
    )


def version_anterieure(analyse: AnalyseAdequation) -> bool:
    """Analyse terminée faite avec une version antérieure du prompt, des pondérations ou des
    lexiques (règles 36 à 37 bis)."""
    return analyse.statut == Statut.TERMINEE and (
        analyse.prompt_version != PROMPT_VERSION
        or analyse.ponderations_version != calcul.PONDERATIONS_VERSION
        or analyse.lexiques_version != LEXIQUES_VERSION
    )


def est_perimee(analyse: AnalyseAdequation, empreinte: str, cv: entree.CVUtilise) -> bool:
    """Offre ou CV changés, ou analyse faite avec une version antérieure (règle 27)."""
    return contenu_change(analyse, empreinte, cv) or version_anterieure(analyse)


def a_jour(analyse: AnalyseAdequation | None, empreinte: str, cv: entree.CVUtilise) -> bool:
    """Analyse terminée, non périmée (contenu et versions courants)."""
    return (
        analyse is not None
        and analyse.statut == Statut.TERMINEE
        and not est_perimee(analyse, empreinte, cv)
    )


def derniere_close(candidature_id: int) -> AnalyseAdequation | None:
    return (
        AnalyseAdequation.objects.filter(candidature_id=candidature_id)
        .exclude(statut__in=AnalyseAdequation.STATUTS_ACTIFS)
        .order_by("-created_at", "-id")
        .first()
    )


# --------------------------------------------------------------------------------------
# Lancement (règles 23 à 25, 28, 29, 33)
# --------------------------------------------------------------------------------------


def expirer_actives(candidature_id: int) -> int:
    """Analyses actives depuis plus de 20 minutes → échec « délai dépassé » (règle 24). Appelé
    au lancement (et par la tâche), jamais par un affichage."""
    return AnalyseAdequation.objects.filter(
        candidature_id=candidature_id,
        statut__in=AnalyseAdequation.STATUTS_ACTIFS,
        created_at__lt=delai_limite(),
    ).update(statut=Statut.ECHEC, motif_echec="delai_depasse", terminee_le=timezone.now())


def lancer_lecture(piece, user) -> None:
    """Demande la lecture du CV par l'IA (KAN-41) ; sans effet si elle est déjà faite ou en
    cours pour la même empreinte (``mettre_en_file``)."""
    from apps.documents.lecture import mettre_en_file

    mettre_en_file([piece], user=user)


def _envoyer(analyse_ids: list[int]) -> None:
    from .tasks import analyser_adequation

    for pk in analyse_ids:
        try:
            analyser_adequation.delay(pk)
        except Exception:  # noqa: BLE001 — broker indisponible : échec visible
            logger.exception("Analyse d'adéquation #%s : mise en file impossible", pk)
            AnalyseAdequation.objects.filter(pk=pk, statut=Statut.EN_ATTENTE).update(
                statut=Statut.ECHEC, motif_echec="file_indisponible", terminee_le=timezone.now()
            )


def _creer(
    candidature: Candidature,
    user,
    *,
    confirmer: bool,
    lot_id: uuid.UUID | None,
    request=None,
    empreinte: str | None = None,
) -> AnalyseAdequation:
    """Crée une analyse « en attente » (verrou sur la candidature). Lève ``AdequationIndisponible``."""
    if candidature.type != Candidature.Type.OFFRE or candidature.offre_id is None:
        raise AdequationIndisponible("hors_offre")
    if not ia_configuree():
        raise AdequationIndisponible("ia_non_configuree")
    with transaction.atomic():
        Candidature.objects.select_for_update().only("pk").get(pk=candidature.pk)
        expirer_actives(candidature.pk)
        active = (
            AnalyseAdequation.objects.filter(
                candidature_id=candidature.pk, statut__in=AnalyseAdequation.STATUTS_ACTIFS
            )
            .order_by("-created_at")
            .first()
        )
        if active is not None:
            raise AdequationIndisponible("deja_en_cours", active)
        cv = entree.cv_de(candidature)
        if cv.etat == entree.AUCUN:
            raise AdequationIndisponible("aucun_cv")
        offre = candidature.offre
        empreinte = empreinte or entree.empreinte_offre(offre)
        precedente = derniere_close(candidature.pk)
        if a_jour(precedente, empreinte, cv) and not confirmer:
            raise AdequationIndisponible("confirmation_requise", precedente)
        attente = cv.etat in (entree.NON_LU, entree.EN_LECTURE)
        try:
            with transaction.atomic():
                analyse = AnalyseAdequation.objects.create(
                    candidature=candidature,
                    offre_id=candidature.offre_id,
                    attente_lecture=attente,
                    ponderations_version=calcul.PONDERATIONS_VERSION,
                    adequation_version=calcul.ADEQUATION_VERSION,
                    moteur_version=ENGINE_VERSION,
                    prompt_version=PROMPT_VERSION,
                    lexiques_version=LEXIQUES_VERSION,
                    lance_par=user,
                    lot_id=lot_id,
                )
        except IntegrityError as exc:  # lancement concurrent (contrainte d'unicité)
            raise AdequationIndisponible("deja_en_cours") from exc
        log(
            AuditAction.CREATE,
            actor=user,
            obj=analyse,
            request=request,
            object_repr=str(analyse),
            metadata={
                "operation": "analyse_adequation",
                "candidature_id": candidature.pk,
                "offre_id": candidature.offre_id,
                "analyse_id": analyse.pk,
                "relance": precedente is not None
                or AnalyseAdequation.objects.filter(candidature_id=candidature.pk)
                .exclude(pk=analyse.pk)
                .exists(),
                "attente_lecture": attente,
                **({"lot_id": str(lot_id)} if lot_id else {}),
            },
        )
        if cv.etat == entree.NON_LU:
            lancer_lecture(cv.piece, user)
        # Toujours mise en file, même en attente de lecture : si la lecture se termine avant la
        # validation de cette transaction, ``reprendre_apres_lecture`` ne voit pas encore
        # l'analyse ; la tâche, idempotente, s'exécute alors ici (sinon elle attend la reprise).
        transaction.on_commit(lambda: _envoyer([analyse.pk]))
    return analyse


def lancer_analyse(candidature: Candidature, user, *, confirmer: bool = False, request=None):
    """Bouton « Analyser l'adéquation » / « Relancer l'analyse » de la fiche (règle 23)."""
    return _creer(candidature, user, confirmer=confirmer, lot_id=None, request=request)


def reprendre_apres_lecture(candidature_id: int) -> None:
    """Appelé à la fin d'une lecture de pièce (KAN-41) : met en file les analyses qui
    attendaient la lecture du CV (règle 6, Q7)."""
    ids = list(
        AnalyseAdequation.objects.filter(
            candidature_id=candidature_id, statut=Statut.EN_ATTENTE, attente_lecture=True
        ).values_list("pk", flat=True)
    )
    if ids:
        transaction.on_commit(lambda: _envoyer(ids))


# --------------------------------------------------------------------------------------
# Exécution (règle 26) — tâche Celery idempotente
# --------------------------------------------------------------------------------------


class _Arret(Exception):
    def __init__(self, statut: str, motif: str = ""):
        super().__init__(motif)
        self.statut = statut
        self.motif = motif


def _reserver(analyse_id: int) -> AnalyseAdequation | None:
    """``UPDATE … WHERE statut='en_attente'`` : une seule exécution, même relivrée (CA17)."""
    if not AnalyseAdequation.objects.filter(pk=analyse_id, statut=Statut.EN_ATTENTE).update(
        statut=Statut.EN_COURS, demarree_le=timezone.now()
    ):
        return None
    return (
        AnalyseAdequation.objects.select_related(
            "candidature__candidat", "offre__organisation", "lance_par"
        )
        .filter(pk=analyse_id, statut=Statut.EN_COURS)
        .first()
    )


_CHAMPS_CLOTURE = (
    "statut",
    "motif_echec",
    "score_global",
    "couverture",
    "criteres",
    "points_forts",
    "ecarts",
    "questions",
    "nb_elements_ecartes",
    "mentions",
    "empreinte_offre",
    "extraction",
    "cv_piece",
    "cv_pages",
    "piece_sha256",
    "cv_confiance",
    "source_experience",
    "appel_ia",
    "modele",
    "prompt_version",
    "terminee_le",
)


def _cloturer(analyse: AnalyseAdequation) -> bool:
    champs = {f: getattr(analyse, f) for f in _CHAMPS_CLOTURE}
    return bool(
        AnalyseAdequation.objects.filter(pk=analyse.pk, statut=Statut.EN_COURS).update(**champs)
    )


def executer_analyse(analyse_id: int, *, client: AIClient | None = None):
    """Exécute une analyse « en attente ». Sans effet (``None``) si elle n'est plus en attente
    (relivraison) ou si la lecture du CV qu'elle attend est encore en cours."""
    attente = (
        AnalyseAdequation.objects.filter(pk=analyse_id, statut=Statut.EN_ATTENTE)
        .only("pk", "candidature_id", "attente_lecture", "created_at")
        .first()
    )
    if attente is None:
        return None
    if attente.created_at < delai_limite():
        expirer_actives(attente.candidature_id)
        return None
    if attente.attente_lecture:
        cv = entree.cv_de(attente.candidature)
        if cv.etat == entree.EN_LECTURE:
            return None  # reprise par ``reprendre_apres_lecture``
    analyse = _reserver(analyse_id)
    if analyse is None:
        return None
    try:
        _analyser(analyse, client or get_client())
    except _Arret as arret:
        analyse.statut, analyse.motif_echec = arret.statut, arret.motif
    except Exception as exc:  # noqa: BLE001 — jamais d'analyse bloquée « en cours »
        # Message neutre ; journal technique sans contenu du dossier (type et identifiants).
        # Pas de trace (exc_info) : elle pourrait contenir des données du dossier.
        logger.error(
            "Analyse d'adéquation #%s (candidature #%s) : erreur interne %s",
            analyse.pk,
            analyse.candidature_id,
            type(exc).__name__,
        )
        _vider_resultat(analyse)
        analyse.statut, analyse.motif_echec = Statut.ECHEC, "erreur_interne"
    analyse.terminee_le = timezone.now()
    if not _cloturer(analyse):
        logger.warning("Analyse d'adéquation #%s close pendant l'exécution", analyse.pk)
        return None
    _journaliser(analyse)
    return analyse


def _vider_resultat(analyse: AnalyseAdequation) -> None:
    """Aucun résultat partiel n'est conservé après une erreur interne (l'appel IA éventuel,
    lui, reste rattaché pour l'enquête)."""
    analyse.score_global = analyse.couverture = None
    analyse.criteres, analyse.points_forts, analyse.ecarts, analyse.questions = [], [], [], []
    analyse.mentions, analyse.nb_elements_ecartes = [], 0


def _analyser(analyse: AnalyseAdequation, client: AIClient) -> None:
    from apps.evaluation.services import profil_from_declared

    candidature = analyse.candidature
    offre = analyse.offre
    if candidature.type != Candidature.Type.OFFRE or candidature.offre_id != analyse.offre_id:
        # Défense en profondeur (KAN-40, règle 9) : revérifié à l'exécution, quel que soit le
        # chemin de création ; aucun appel IA pour une spontanée ou un concours.
        raise _Arret(Statut.ECHEC, "hors_offre")
    cv = entree.cv_de(candidature, avec_texte=True)
    analyse.empreinte_offre = entree.empreinte_offre(offre)
    if cv.piece is not None:
        analyse.cv_piece = cv.piece
        analyse.piece_sha256 = cv.piece.sha256 or ""
    analyse.extraction = cv.extraction
    analyse.cv_pages = cv.pages
    if cv.extraction is not None:
        analyse.cv_confiance = cv.document.confiance if cv.document else cv.extraction.confiance
    texte_brut = cv.texte()
    if (
        cv.etat != entree.LU
        or cv.donnees is None
        or len("".join(texte_brut.split())) < TEXTE_CV_MIN
    ):
        raise _Arret(Statut.ECHEC, "cv_illisible")

    candidat = candidature.candidat

    def nettoyer(texte: str) -> str:
        """Retrait des données sensibles, plus la ville, la région et la date de naissance
        connues du candidat (texte du CV et données structurées, règles 35 et 36)."""
        return retirer_donnees_sensibles(
            texte,
            date_naissance=candidat.date_naissance,
            valeurs=[v for v in (candidat.ville, candidat.region) if v],
        )

    texte_cv = nettoyer(texte_brut)
    mentions = []
    if len(texte_cv) > settings.ADEQUATION_TEXTE_MAX:
        texte_cv = texte_cv[: settings.ADEQUATION_TEXTE_MAX]
        mentions.append("cv_tronque")
    if analyse.cv_confiance is not None and analyse.cv_confiance < CONFIANCE_PEU_FIABLE:
        mentions.append("lecture_peu_fiable")
    suspect = contenu_suspect(texte_cv)
    if suspect:
        mentions.append("contenu_suspect")

    # Nom de l'organisation et ses variantes retirés de **tous** les champs envoyés (règle 7).
    exigences = entree.exigences_sans_organisation(entree.exigences_offre(offre), offre)
    # Le maximum d'expérience n'est jamais envoyé : il ne pénalise pas (règle 14) et pourrait
    # servir de substitut de l'âge. Il reste dans l'empreinte de l'offre.
    exigences.pop("experience_max_annees", None)
    # Segments discriminatoires de l'offre retirés avant envoi : jamais une exigence reconnue
    # ni une compétence notée (règle 37 bis). Le texte retiré n'est ni stocké ni journalisé.
    exigences, discriminatoire = entree.exigences_sans_discrimination(exigences)
    if discriminatoire:
        mentions.append("offre_discriminatoire")
    texte_fiche = exigences["fiche_de_poste"]
    reference = offre.date_limite or timezone.localdate()
    exigences["date_reference"] = reference.isoformat()
    envoyees = {c["libelle"] for c in exigences["competences"]}
    competences = [
        entree.CompetenceOffre(libelle, c.souhaitee)
        for c in entree.competences_offre(offre)
        if (libelle := entree.sans_organisation(c.libelle, offre)) in envoyees
    ]
    declare = profil_from_declared(candidature.donnees_declarees or {})
    profil = profil_cv(cv.donnees, cv.document.non_sources, declare)
    analyse.source_experience = profil.source_experience

    reponse = None
    if entree.a_des_exigences(offre) and entree.a_des_exigences_envoyees(exigences):
        p = prompt()
        noms, valeurs = _noms_connus_candidature(cv, candidat)
        analyse.modele = client.model
        try:
            reponse, appel = client.structured(
                task=TACHE_IA,
                prompt=p,
                user_text=consigne(exigences, cv.donnees, texte_cv, nettoyer),
                schema=AdequationCV,
                known_names=noms,
                known_values=valeurs,
                candidature_id=candidature.pk,
            )
        except AIError as exc:
            analyse.appel_ia = exc.appel
            if exc.appel is not None:  # KAN-21 : modèle qui a refusé en dernier (repli)
                analyse.modele = exc.appel.modele
            raise _Arret(Statut.ECHEC, exc.code) from exc
        analyse.appel_ia = appel
        analyse.modele = appel.modele  # modèle réellement utilisé (repli éventuel)
        analyse.prompt_version = p.version
        if termes_interdits(textes_reponse(reponse), valeurs_candidat(candidat)):
            # Toute l'analyse est écartée (Q11) ; l'appel IA reste tracé pour l'enquête.
            raise _Arret(Statut.ECARTEE, "controle_conformite")
    else:
        mentions.append("aucune_exigence")

    resultat = interpreter(
        reponse,
        offre=offre,
        competences=competences,
        profil=profil,
        reference=reference,
        texte_cv=texte_cv,
        texte_fiche=texte_fiche,
        champs_offre=_textes_offre(exigences),
        piece_id=cv.piece.pk if cv.piece else None,
        suspect=suspect,
    )
    score = calcul.calculer_score({code: (c.etat, c.note) for code, c in resultat.criteres.items()})
    analyse.criteres = [
        resultat.criteres[cc.code].as_dict(cc.ponderation, cc.contribution) for cc in score.criteres
    ]
    analyse.score_global = score.score
    analyse.couverture = score.couverture
    analyse.points_forts = resultat.points_forts
    analyse.ecarts = resultat.ecarts
    analyse.questions = resultat.questions
    analyse.nb_elements_ecartes = resultat.nb_ecartes
    if reponse is not None and resultat.questions_insuffisantes:
        mentions.append("questions_insuffisantes")
    analyse.mentions = mentions
    analyse.statut = Statut.TERMINEE


def _textes_offre(exigences: dict) -> list[str]:
    """Textes de l'offre envoyés (sans organisation ni segment discriminatoire) : exigences
    reconnues pour rattacher points forts, écarts et questions."""
    return [
        exigences["intitule"],
        exigences["fonction"],
        exigences["secteur"],
        exigences["fiche_de_poste"],
        *(c["libelle"] for c in exigences["competences"]),
        *exigences["specialites_acceptees"],
    ]


def _noms_connus_candidature(cv: entree.CVUtilise, candidat):
    """Noms et identifiants à pseudonymiser (KAN-41), plus le nom lu sur le CV."""
    noms, valeurs = _noms_connus(cv.piece)
    titulaire = getattr(cv.donnees, "nom_titulaire", None)
    if titulaire and "[" not in titulaire:
        noms.append(titulaire)
    noms.append(candidat.nom_affiche)  # nom complet ou « NOM Prénom » (KAN-46, règle 40)
    return noms, valeurs


def _journaliser(analyse: AnalyseAdequation) -> None:
    """Entrée ``ai_call`` au nom de l'utilisateur ayant lancé (CA38), sans donnée nominative."""
    user = analyse.lance_par
    duree = analyse.appel_ia.duree_ms if analyse.appel_ia_id and analyse.appel_ia else None
    log(
        AuditAction.AI_CALL,
        actor=user,
        actor_repr=f"{user.email} via analyse d’adéquation",
        obj=analyse,
        object_repr=str(analyse),
        metadata={
            "operation": "analyse_adequation",
            "analyse_id": analyse.pk,
            "appel_ia_id": analyse.appel_ia_id,
            "candidature_id": analyse.candidature_id,
            "offre_id": analyse.offre_id,
            "modele": analyse.modele,
            "prompt": PROMPT_NOM,
            "prompt_version": analyse.prompt_version,
            "lexiques_version": analyse.lexiques_version,
            "statut": analyse.statut,
            "motif": analyse.motif_echec,
            "duree_ms": duree,
            # Booléen seulement : le texte discriminatoire de l'offre n'est jamais recopié.
            "offre_discriminatoire": "offre_discriminatoire" in (analyse.mentions or []),
            **({"lot_id": str(analyse.lot_id)} if analyse.lot_id else {}),
        },
    )


# --------------------------------------------------------------------------------------
# Lancement sur toute l'offre (règle 28, Q9)
# --------------------------------------------------------------------------------------

JETON_SALT = "adequation.lot"


class JetonInvalide(Exception):
    pass


@dataclass
class PreparationLot:
    ids: list[int]
    total: int

    @property
    def plafonne(self) -> bool:
        return self.total > len(self.ids)


@dataclass
class RapportLot:
    lot_id: uuid.UUID
    lances: list[int] = field(default_factory=list)
    ignores: list[int] = field(default_factory=list)
    plafond: int = 0
    total: int = 0


def candidatures_a_analyser(offre: OffreEmploi) -> list[int]:
    """Candidatures de l'offre avec un CV, sans analyse active ni analyse terminée à jour,
    des plus anciennes aux plus récentes (nombre de requêtes constant)."""
    actives = AnalyseAdequation.objects.filter(
        candidature=OuterRef("pk"), statut__in=AnalyseAdequation.STATUTS_ACTIFS
    )
    candidatures = list(
        Candidature.objects.filter(offre=offre, type=Candidature.Type.OFFRE)
        .annotate(active=Exists(actives))
        .order_by("date_candidature", "id")
        .values_list("pk", "active")
    )
    ids = [pk for pk, active in candidatures if not active]
    if not ids:
        return []
    pieces = entree.pieces_cv(ids)
    dernieres = derniere_close_par_candidature(ids)
    empreinte = entree.empreinte_offre(offre)
    out = []
    for pk in ids:
        cv = entree.cv_utilise(pieces.get(pk, []))
        if cv.etat == entree.AUCUN:
            continue
        if a_jour(dernieres.get(pk), empreinte, cv):
            continue
        out.append(pk)
    return out


def derniere_close_par_candidature(ids: list[int]) -> dict[int, AnalyseAdequation]:
    """Dernière analyse close de chaque candidature (une requête, ``DISTINCT ON``)."""
    qs = (
        AnalyseAdequation.objects.filter(candidature_id__in=ids)
        .exclude(statut__in=AnalyseAdequation.STATUTS_ACTIFS)
        .order_by("candidature_id", "-created_at", "-id")
        .distinct("candidature_id")
        .defer("criteres", "points_forts", "ecarts", "questions")
    )
    return {a.candidature_id: a for a in qs}


def preparer_lot(offre: OffreEmploi) -> PreparationLot:
    ids = candidatures_a_analyser(offre)
    return PreparationLot(ids[: settings.ADEQUATION_LOT_MAX], len(ids))


def signer_jeton(offre: OffreEmploi, user, prep: PreparationLot) -> str:
    payload = {
        "o": offre.pk,
        "u": user.pk,
        "ids": prep.ids,
        "t": prep.total,
        "lot": str(uuid.uuid4()),
    }
    return signing.dumps(payload, salt=JETON_SALT, compress=True)


def lire_jeton(jeton: str, *, offre: OffreEmploi, user) -> dict:
    try:
        payload = signing.loads(
            jeton or "", salt=JETON_SALT, max_age=settings.ADEQUATION_JETON_DUREE
        )
    except (signing.BadSignature, ValueError, TypeError) as exc:  # expiré compris
        raise JetonInvalide from exc
    if payload.get("o") != offre.pk or payload.get("u") != user.pk:
        raise JetonInvalide
    try:
        payload["lot"] = uuid.UUID(payload["lot"])
    except (KeyError, ValueError, TypeError) as exc:
        raise JetonInvalide from exc
    return payload


def executer_lot(offre: OffreEmploi, user, payload: dict, *, request=None) -> RapportLot:
    """Crée une analyse par candidature du jeton encore à analyser (rejeu refusé : un lot
    déjà exécuté ne l'est jamais deux fois)."""
    lot_id = payload["lot"]
    rapport = RapportLot(lot_id, plafond=len(payload["ids"]), total=payload.get("t", 0))
    with transaction.atomic():
        OffreEmploi.objects.select_for_update().only("pk").get(pk=offre.pk)
        if AnalyseAdequation.objects.filter(lot_id=lot_id).exists() or _lot_journalise(lot_id):
            raise JetonInvalide
        encore = set(candidatures_a_analyser(offre))
        empreinte = entree.empreinte_offre(offre)
        candidatures = {
            c.pk: c
            for c in Candidature.objects.filter(pk__in=payload["ids"], offre=offre).select_related(
                "offre"
            )
        }
        lancees = []
        for pk in payload["ids"]:
            c = candidatures.get(pk)
            if c is None or pk not in encore:
                rapport.ignores.append(pk)
                continue
            try:
                lancees.append(
                    _creer(
                        c,
                        user,
                        confirmer=True,
                        lot_id=lot_id,
                        request=request,
                        empreinte=empreinte,
                    )
                )
            except AdequationIndisponible:
                rapport.ignores.append(pk)
                continue
            rapport.lances.append(pk)
        log(
            AuditAction.LOT,
            obj=offre,
            actor=user,
            request=request,
            object_repr=f"Offre d'emploi #{offre.pk}",
            metadata={
                "operation": "analyse_adequation",
                "lot_id": str(lot_id),
                "offre_id": offre.pk,
                "nb_lances": len(rapport.lances),
                "nb_ignores": len(rapport.ignores),
                "nb_hors_plafond": max(0, rapport.total - rapport.plafond),
                "candidature_ids": rapport.lances,
            },
        )
    return rapport


def _lot_journalise(lot_id: uuid.UUID) -> bool:
    from apps.audit.models import JournalAudit

    return JournalAudit.objects.filter(
        action=AuditAction.LOT,
        metadata__operation="analyse_adequation",
        metadata__lot_id=str(lot_id),
    ).exists()
