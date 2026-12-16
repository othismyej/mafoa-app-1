"""Actions en lot sur les candidatures d'un poste (spec KAN-15).

Trois actions : relancer le calcul d'éligibilité, enregistrer une même décision d'avancement
(éligible, présélectionnée, convoquée) avec un motif commun, ou noter sur la grille (IA) les
candidatures sans note à jour (KAN-47, règle 47 : action **sans décision**, aucun statut modifié).

Déroulé :

1. ``preparer_lot`` classe la sélection (concernées, non concernées par raison, dossiers
   signalés par un avertissement) et fige le résultat dans une charge utile ;
2. ``signer_jeton`` / ``lire_jeton`` : jeton signé (30 minutes) portant cette charge ;
3. ``executer_decisions`` / ``executer_relance`` : traitement des seules candidatures du jeton,
   une transaction par candidature (``record_decision`` / ``run_eligibility``), rapport partiel.

Aucun nom de candidat n'est écrit dans le journal : seulement des identifiants internes.
"""

from __future__ import annotations

import logging
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from types import SimpleNamespace

from django.conf import settings
from django.core import signing
from django.db import connection, transaction
from django.db.models import OuterRef, QuerySet, Subquery

from apps.audit.models import AuditAction, JournalAudit
from apps.audit.services import log
from apps.recruitment.models import Candidature, Concours, PosteConcours

from . import decisions
from .decisions import ConfirmationRequise, DecisionError
from .models import Decision, Score, Verdict, VerificationEligibilite

logger = logging.getLogger(__name__)

S = Candidature.Statut

OPERATION_DECISION = "decision"
OPERATION_RELANCE = "relance_eligibilite"
OPERATION_NOTATION = "noter_grille"
MODES = ("ids", "filtre")

# Raisons « non concernée » (règle 13).
NC_TRANSITION = "transition_interdite"
NC_DEJA = "deja"
NC_REVISION = "revision"
NC_CONCOURS_TERMINE = "concours_termine"
# Notation en lot (KAN-47, règle 47) : candidature non notable (le motif de la règle 23 est
# porté par le second élément du groupe), note à jour, notation en cours.
NC_NON_NOTABLE = "non_notable"
NC_NOTE_A_JOUR = "note_a_jour"
NC_NOTATION_EN_COURS = "notation_en_cours"

# Raisons d'échec à l'exécution (règle 21).
ECHEC_MODIFIEE = "modifiee"
ECHEC_TRANSITION = "transition"
ECHEC_CONCOURS_TERMINE = "concours_termine"
ECHEC_AVERTISSEMENT = "nouvel_avertissement"
ECHEC_TECHNIQUE = "erreur_technique"
# Notation en lot (KAN-47) : refus de ``notation.lancer_notation`` à l'exécution.
ECHEC_NOTATION_EN_COURS = "notation_en_cours"
ECHEC_GRILLE_NON_CONFORME = "grille_non_conforme"
ECHEC_IA_NON_CONFIGUREE = "ia_non_configuree"
ECHECS = (
    ECHEC_MODIFIEE,
    ECHEC_TRANSITION,
    ECHEC_CONCOURS_TERMINE,
    ECHEC_AVERTISSEMENT,
    ECHEC_NOTATION_EN_COURS,
    ECHEC_GRILLE_NON_CONFORME,
    ECHEC_IA_NON_CONFIGUREE,
    ECHEC_TECHNIQUE,
)

CHOIX_EXCLURE, CHOIX_INCLURE = "exclure", "inclure"
#: Notation en lot : score courant périmé portant des corrections humaines, qui ne seront pas
#: reprises par la nouvelle notation (KAN-47, règle 25 appliquée au lot).
AVERTISSEMENT_NOTES_CORRIGEES = "notes_corrigees"
AVERTISSEMENTS_LOT = (
    decisions.AVERTISSEMENT_ANOMALIE,
    decisions.AVERTISSEMENT_VERDICT,
    decisions.AVERTISSEMENT_ABSENTE,
    AVERTISSEMENT_NOTES_CORRIGEES,
)

JETON_SALT = "mafoa.kan15.lot"
JETON_VERSION = 1


def taille_max() -> int:
    return int(getattr(settings, "LOT_TAILLE_MAX", 500))


def seuil_synchrone() -> int:
    return int(getattr(settings, "LOT_ELIGIBILITE_SYNC_MAX", 50))


def duree_jeton() -> int:
    return int(getattr(settings, "LOT_JETON_DUREE", 30 * 60))


def notation_max() -> int:
    """Plafond de notations par lot (KAN-47, règle 47), sans troncature."""
    return int(getattr(settings, "GRILLE_LOT_MAX", 200))


class LotError(Exception):
    """Lot refusé : rien n'est fait. ``code`` sert à la journalisation des refus anormaux."""

    def __init__(self, code: str, message: str = ""):
        super().__init__(message or code)
        self.code = code
        self.message = message


class JetonInvalide(LotError):
    pass


class LotDejaExecute(LotError):
    pass


# --------------------------------------------------------------------------------------
# Sélection et classement
# --------------------------------------------------------------------------------------


def annoter_pour_lot(queryset: QuerySet[Candidature]) -> QuerySet[Candidature]:
    """Ajoute l'identifiant de la dernière décision humaine (même ordre que KAN-13)."""
    return queryset.annotate(
        derniere_decision_id=Subquery(
            Decision.objects.filter(candidature=OuterRef("pk"))
            .order_by("-created_at", "-id")
            .values("id")[:1]
        )
    )


def classer(statut: str, decision: str, a_une_decision: bool, concours_termine: bool) -> str | None:
    """Raison de non-concernement d'une candidature pour une décision en lot, ou ``None``."""
    if concours_termine:
        return NC_CONCOURS_TERMINE
    if decisions.transition_lot_permise(statut, decision, a_une_decision):
        return None
    if statut == decision:
        return NC_DEJA
    if decisions.est_revision(statut, decision, a_une_decision):
        return NC_REVISION
    return NC_TRANSITION


def avertissements_candidature(
    decision: str, gravite_max: str | None, verdict: str | None, *, absente: bool = False
):
    """Avertissements d'une décision en lot (règle 14 ; KAN-46 règle 69 : candidature absente
    du site)."""
    result = []
    if decision in (S.PRESELECTIONNEE, S.CONVOQUEE) and gravite_max == "haute":
        result.append(decisions.AVERTISSEMENT_ANOMALIE)
    if decision == S.ELIGIBLE and verdict != Verdict.ELIGIBLE:
        result.append(decisions.AVERTISSEMENT_VERDICT)
    if absente:
        result.append(decisions.AVERTISSEMENT_ABSENTE)
    return result


def filtres_sans_recherche(flt) -> dict:
    """Filtres appliqués, sans le terme de recherche (règle 29)."""
    meta = flt.as_metadata()
    return {
        "statuts": meta["statuts"],
        "verdicts": meta["verdicts"],
        "anomalies": meta["anomalies"],
        "presence": meta["presence"],
        "etats_note": meta["etats_note"],
        "tri": meta["tri"],
        "taille": meta["taille"],
    }


def preparer_lot(
    *,
    poste: PosteConcours,
    user,
    operation: str,
    decision: str,
    mode: str,
    flt,
    candidatures: list[Candidature],
) -> dict:
    """Classe la sélection et renvoie la charge utile figée du lot (règles 13 à 16).

    ``candidatures`` : objets issus de ``filter_candidatures`` (annotés ``dernier_verdict``,
    ``gravite_max``) puis ``annoter_pour_lot`` (``derniere_decision_id``).
    """
    termine = poste.concours.statut == Concours.Statut.TERMINE
    repartition = Counter(c.statut for c in candidatures)
    concernees: list[list] = []
    groupes: dict[tuple[str, str], list[int]] = defaultdict(list)
    signales: dict[str, list[int]] = defaultdict(list)
    deja_decidees: list[int] = []
    a_classer = candidatures
    if operation == OPERATION_NOTATION:
        concernees, groupes, signales = classer_notation(poste, candidatures)
        a_classer = []
    for c in sorted(a_classer, key=lambda c: c.pk):
        a_decision = c.derniere_decision_id is not None
        if operation == OPERATION_RELANCE:
            raison = NC_CONCOURS_TERMINE if termine else None
        else:
            raison = classer(c.statut, decision, a_decision, termine)
        if raison is not None:
            statut = c.statut if raison in (NC_TRANSITION, NC_DEJA) else ""
            groupes[(raison, statut)].append(c.pk)
            continue
        concernees.append([c.pk, c.statut, c.derniere_decision_id])
        if operation == OPERATION_RELANCE:
            if a_decision:
                deja_decidees.append(c.pk)
        else:
            for a in avertissements_candidature(
                decision,
                c.gravite_max,
                c.dernier_verdict,
                absente=c.absente_du_site_le is not None,
            ):
                signales[a].append(c.pk)
    return {
        "v": JETON_VERSION,
        "lot": str(uuid.uuid4()),
        "u": user.pk,
        "p": poste.pk,
        "op": operation,
        "d": decision if operation == OPERATION_DECISION else "",
        "m": mode,
        # Filtres pour l'URL de retour, sans le terme de recherche : le jeton est signé mais
        # lisible par quiconque le détient (règle 29).
        "r": flt.querystring(include_tri=True, include_q=False),
        "f": filtres_sans_recherche(flt) if mode == "filtre" else None,
        "q": bool(flt.search_tokens) if mode == "filtre" else False,
        "n": len(candidatures),
        "rep": dict(repartition),
        "c": concernees,
        "nc": [[raison, statut, ids] for (raison, statut), ids in groupes.items()],
        "w": dict(signales),
        "dd": deja_decidees,
        "ct": termine,
    }


def classer_notation(poste: PosteConcours, candidatures: list[Candidature]):
    """Notation en lot (KAN-47, règle 47) : concernées = notables (règle 23, fonction unique
    ``notation.notabilite``), sans notation en cours et sans score courant à jour (règle 37,
    ``notation.motifs_peremption``). Aucune écriture ; requêtes en nombre constant.

    ``candidatures`` : objets de ``filter_candidatures`` (annotés ``dernier_verdict`` et
    ``note_en_cours``) puis ``annoter_pour_lot`` (``derniere_decision_id``).
    """
    from . import notation, notation_liste

    grille = notation.grille_active(poste.pk)
    concernees: list[list] = []
    groupes: dict[tuple[str, str], list[int]] = defaultdict(list)
    signales: dict[str, list[int]] = defaultdict(list)
    notables: list[Candidature] = []
    for c in sorted(candidatures, key=lambda c: c.pk):
        c.poste_concours = poste  # même poste pour toutes : aucune requête par ligne
        n = notation.notabilite(
            c,
            grille=grille,
            verdict=c.dernier_verdict,
            a_decision=c.derniere_decision_id is not None,
        )
        if not n.ok:
            if n.code == "concours_termine":
                groupes[(NC_CONCOURS_TERMINE, "")].append(c.pk)
            else:
                groupes[(NC_NON_NOTABLE, n.code)].append(c.pk)
        elif getattr(c, "note_en_cours", False):
            groupes[(NC_NOTATION_EN_COURS, "")].append(c.pk)
        else:
            notables.append(c)
    courants = notation_liste.scores_courants(c.pk for c in notables)
    motifs = notation_liste.motifs_peremption(courants)
    for c in notables:
        courant = courants.get(c.pk)
        if courant is not None and not motifs.get(c.pk):
            groupes[(NC_NOTE_A_JOUR, "")].append(c.pk)
            continue
        concernees.append([c.pk, c.statut, c.derniere_decision_id])
        if courant is not None and courant.nb_corrections:
            signales[AVERTISSEMENT_NOTES_CORRIGEES].append(c.pk)
    return concernees, groupes, signales


def ids_selection(payload: dict) -> list[int]:
    ids = [c[0] for c in payload["c"]]
    for _raison, _statut, groupe in payload["nc"]:
        ids.extend(groupe)
    return ids


# --------------------------------------------------------------------------------------
# Jeton signé (règles 16 à 18)
# --------------------------------------------------------------------------------------


def signer_jeton(payload: dict) -> str:
    return signing.dumps(payload, salt=JETON_SALT, compress=True)


def lire_jeton(jeton: str, *, user, poste: PosteConcours) -> dict:
    """Vérifie signature, durée, utilisateur et poste. Lève ``JetonInvalide``.

    ``code`` : ``expire`` (jeton périmé, non journalisé) ou ``jeton_invalide`` (signature
    altérée, autre utilisateur ou autre poste : journalisé, règle 30).
    """
    try:
        payload = signing.loads(jeton or "", salt=JETON_SALT, max_age=duree_jeton())
    except signing.SignatureExpired as exc:
        raise JetonInvalide("expire") from exc
    except (signing.BadSignature, ValueError, TypeError) as exc:
        raise JetonInvalide("jeton_invalide") from exc
    if (
        not isinstance(payload, dict)
        or payload.get("v") != JETON_VERSION
        or payload.get("u") != user.pk
        or payload.get("p") != poste.pk
    ):
        raise JetonInvalide("jeton_invalide")
    return payload


# --------------------------------------------------------------------------------------
# Journal des lots (règles 29 et 30)
# --------------------------------------------------------------------------------------


def _requete_differee(user, ip: str | None, user_agent: str):
    """Substitut de requête pour une tâche Celery : IP et navigateur de la requête d'origine."""
    return SimpleNamespace(
        META={"REMOTE_ADDR": ip or "", "HTTP_USER_AGENT": user_agent or ""}, user=user
    )


def lot_deja_journalise(lot_id: str, etape: str | None = None) -> bool:
    qs = JournalAudit.objects.filter(action=AuditAction.LOT, metadata__lot_id=str(lot_id))
    if etape:
        qs = qs.filter(metadata__etape=etape)
    return qs.exists()


def meta_lot(payload: dict, *, motif: str = "", exclues: list[int], a_traiter: list[list]):
    """Métadonnées communes des entrées ``lot`` : identifiants et effectifs, jamais de nom."""
    signales_inclus = {i for ids in payload["w"].values() for i in ids} - set(exclues)
    non_concernees = Counter()
    for raison, _statut, ids in payload["nc"]:
        non_concernees[raison] += len(ids)
    meta = {
        "lot_id": payload["lot"],
        "operation": payload["op"],
        "decision": payload["d"],
        "mode": payload["m"],
        "filtres": payload["f"],
        "recherche_appliquee": payload["q"],
        "nb_selectionnees": payload["n"],
        "nb_concernees": len(payload["c"]),
        "non_concernees": dict(non_concernees),
        "avertissements": {k: len(v) for k, v in payload["w"].items()},
        "nb_exclues_avertissement": len(exclues),
        "nb_avertissements_confirmes": len(signales_inclus),
        "candidatures_ids": [c[0] for c in a_traiter],
        "exclues_ids": exclues,
    }
    if payload["op"] == OPERATION_DECISION:
        meta["motif"] = motif
    elif payload["op"] == OPERATION_NOTATION:
        meta["nb_appels_ia_prevus"] = len(a_traiter)
    else:
        meta["nb_deja_decidees"] = len(payload["dd"])
    return meta


def journaliser_lancement(poste, user, request, meta: dict) -> None:
    """Écrit l'entrée ``lot`` de lancement ; refuse un lot déjà exécuté (règle 19).

    Le verrou consultatif PostgreSQL sérialise deux envois simultanés du même jeton : le second
    voit l'entrée du premier et est refusé.
    """
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [f"lot:{meta['lot_id']}"])
        if lot_deja_journalise(meta["lot_id"]):
            raise LotDejaExecute("deja_execute")
        log(
            AuditAction.LOT,
            actor=user,
            obj=poste,
            request=request,
            metadata={**meta, "etape": "lance"},
        )


def journaliser_fin(poste, user, request, meta: dict, rapport: Rapport, *, cause: str = "") -> None:
    """Entrée ``lot`` de fin. ``cause`` : lot clos sans traitement (``file_indisponible``,
    ``utilisateur_non_autorise``), toutes les candidatures étant en erreur technique."""
    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s))", [f"lot-fin:{meta['lot_id']}"]
            )
        # Tâche relivrée (acks tardifs) : l'entrée de fin n'est écrite qu'une fois.
        if lot_deja_journalise(meta["lot_id"], "termine"):
            return
        log(
            AuditAction.LOT,
            actor=user,
            obj=poste,
            request=request,
            metadata={
                **meta,
                "etape": "termine",
                **rapport.as_metadata(),
                **({"cause": cause} if cause else {}),
            },
        )


# --------------------------------------------------------------------------------------
# Exécution
# --------------------------------------------------------------------------------------


@dataclass
class Rapport:
    operation: str
    succes: list[int] = field(default_factory=list)
    echecs: dict[str, list[int]] = field(default_factory=lambda: defaultdict(list))
    exclues: list[int] = field(default_factory=list)
    statuts_modifies: list[int] = field(default_factory=list)

    @property
    def nb_echecs(self) -> int:
        return sum(len(v) for v in self.echecs.values())

    def as_metadata(self) -> dict:
        data = {
            "nb_succes": len(self.succes),
            "echecs": {k: len(v) for k, v in self.echecs.items() if v},
            "succes_ids": self.succes,
            "echecs_ids": {k: v for k, v in self.echecs.items() if v},
        }
        if self.operation == OPERATION_RELANCE:
            data["nb_statuts_modifies"] = len(self.statuts_modifies)
        return data


CODES_ECHEC = {
    "concurrence": ECHEC_MODIFIEE,
    "concours_termine": ECHEC_CONCOURS_TERMINE,
    "transition_interdite": ECHEC_TRANSITION,
    "deja_dans_ce_statut": ECHEC_TRANSITION,
    "valeur_interdite": ECHEC_TRANSITION,
    "valeur_interdite_en_lot": ECHEC_TRANSITION,
    "transition_interdite_en_lot": ECHEC_TRANSITION,
    "hors_perimetre": ECHEC_TRANSITION,
}


def partager_signales(payload: dict, choix: dict[str, str]) -> tuple[list[int], set[int]]:
    """Dossiers exclus par l'utilisateur et dossiers signalés inclus (règle 14)."""
    exclues: set[int] = set()
    for type_, ids in payload["w"].items():
        if choix.get(type_) == CHOIX_EXCLURE:
            exclues.update(ids)
    inclus = {i for ids in payload["w"].values() for i in ids} - exclues
    return sorted(exclues), inclus


def _dernier_verdict(candidature_id: int) -> str | None:
    return (
        VerificationEligibilite.objects.filter(candidature_id=candidature_id)
        .order_by("-created_at", "-id")
        .values_list("resultat", flat=True)
        .first()
    )


def executer_decisions(
    payload: dict, *, poste, user, motif: str, choix: dict[str, str], request
) -> Rapport:
    """Enregistre une décision par candidature concernée (règles 20 à 23).

    ``motif`` doit avoir été validé par ``decisions.nettoyer_motif``. Chaque candidature est
    traitée par ``record_decision`` dans sa propre transaction, par identifiant croissant.
    """
    from .services import record_decision

    exclues, inclus = partager_signales(payload, choix)
    a_traiter = [c for c in payload["c"] if c[0] not in set(exclues)]
    meta = meta_lot(payload, motif=motif, exclues=exclues, a_traiter=a_traiter)
    journaliser_lancement(poste, user, request, meta)
    decision = payload["d"]
    signales_par_id: dict[int, list[str]] = defaultdict(list)
    for type_, ids in payload["w"].items():
        for i in ids:
            signales_par_id[i].append(type_)
    rapport = Rapport(OPERATION_DECISION, exclues=exclues)
    for pk, statut, derniere in sorted(a_traiter, key=lambda c: c[0]):
        try:
            if (
                decision == S.ELIGIBLE
                and decisions.AVERTISSEMENT_VERDICT not in signales_par_id[pk]
                and _dernier_verdict(pk) != Verdict.ELIGIBLE
            ):
                raise ConfirmationRequise(avertissements=[decisions.AVERTISSEMENT_VERDICT])
            record_decision(
                Candidature(pk=pk),
                user,
                decision,
                motif,
                request,
                statut_attendu=statut,
                derniere_decision_attendue=derniere,
                confirmer_revision=False,
                confirmer_avertissements=pk in inclus,
                lot_id=payload["lot"],
                avertissements_lot=signales_par_id[pk] if pk in inclus else (),
            )
        except ConfirmationRequise:
            rapport.echecs[ECHEC_AVERTISSEMENT].append(pk)
        except DecisionError as exc:
            rapport.echecs[CODES_ECHEC.get(exc.code, ECHEC_TECHNIQUE)].append(pk)
        except Candidature.DoesNotExist:
            rapport.echecs[ECHEC_MODIFIEE].append(pk)
        except Exception:  # noqa: BLE001 — une erreur n'interrompt jamais le lot (règle 20)
            logger.exception("Lot %s : erreur technique sur la candidature #%s", payload["lot"], pk)
            rapport.echecs[ECHEC_TECHNIQUE].append(pk)
        else:
            rapport.succes.append(pk)
    journaliser_fin(poste, user, request, meta, rapport)
    return rapport


def _relance_deja_faite(lot_id: str, candidature_id: int) -> JournalAudit | None:
    """Entrée ``update`` déjà écrite pour cette candidature et ce lot (tâche relivrée)."""
    return (
        JournalAudit.objects.filter(
            action=AuditAction.UPDATE,
            content_type__app_label="recruitment",
            content_type__model="candidature",
            object_id=str(candidature_id),
            metadata__lot_id=str(lot_id),
        )
        .only("id", "metadata")
        .first()
    )


def _relancer_une(pk: int, *, poste_id: int, lot_id: str, contexte) -> bool | None:
    """Relance une candidature dans sa propre transaction ; idempotente par (lot, candidature).

    Renvoie ``statut_modifie``. Le verrou consultatif (lot, candidature) sérialise deux
    exécutions concurrentes de la même tâche (``CELERY_TASK_ACKS_LATE``) : la seconde voit
    l'entrée ``update`` de la première et ne recalcule pas (ni 2e vérification, ni 2e entrée).
    """
    from .services import run_eligibility

    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s))", [f"lot-relance:{lot_id}:{pk}"]
            )
        deja = _relance_deja_faite(lot_id, pk)
        if deja is not None:
            return bool(deja.metadata.get("statut_modifie"))
        candidature = Candidature.objects.select_related("poste_concours", "offre").get(
            pk=pk, poste_concours_id=poste_id
        )
        return run_eligibility(candidature, lot=contexte).statut_modifie


def relancer(ids: list[int], *, poste_id: int, lot_id: str, user, request) -> Rapport:
    """Relance le moteur pour chaque candidature (règle 24), une transaction chacune."""
    from .services import ContexteLot

    contexte = ContexteLot(lot_id=lot_id, acteur=user, request=request)
    rapport = Rapport(OPERATION_RELANCE)
    concours_id = PosteConcours.objects.filter(pk=poste_id).values_list("concours_id", flat=True)[0]
    for pk in sorted(ids):
        try:
            if Concours.objects.filter(pk=concours_id, statut=Concours.Statut.TERMINE).exists():
                rapport.echecs[ECHEC_CONCOURS_TERMINE].append(pk)
                continue
            statut_modifie = _relancer_une(pk, poste_id=poste_id, lot_id=lot_id, contexte=contexte)
        except Candidature.DoesNotExist:
            rapport.echecs[ECHEC_MODIFIEE].append(pk)
        except Exception:  # noqa: BLE001 — une erreur n'interrompt jamais le lot (règle 20)
            logger.exception("Lot %s : erreur technique sur la candidature #%s", lot_id, pk)
            rapport.echecs[ECHEC_TECHNIQUE].append(pk)
        else:
            rapport.succes.append(pk)
            if statut_modifie:
                rapport.statuts_modifies.append(pk)
    return rapport


@dataclass
class ResultatRelance:
    rapport: Rapport | None
    asynchrone: bool
    nb: int
    #: La tâche n'a pas pu être mise en file (broker indisponible) : rien n'a été relancé.
    echec_file: bool = False


def executer_relance(payload: dict, *, poste, user, request) -> ResultatRelance:
    """Relance synchrone jusqu'au seuil, tâche Celery au-delà (règle 25)."""
    a_traiter = payload["c"]
    meta = meta_lot(payload, exclues=[], a_traiter=a_traiter)
    journaliser_lancement(poste, user, request, meta)
    ids = [c[0] for c in a_traiter]
    if len(ids) > seuil_synchrone():
        from .tasks import relancer_eligibilite_lot

        try:
            relancer_eligibilite_lot.delay(
                lot_id=payload["lot"],
                user_id=user.pk,
                poste_id=poste.pk,
                candidature_ids=ids,
                meta=meta,
                ip=meta_ip(request),
                user_agent=request.META.get("HTTP_USER_AGENT", "")[:255] if request else "",
            )
        except Exception:  # noqa: BLE001 — broker indisponible : lot clos en erreur technique
            logger.exception("Lot %s : mise en file de la relance impossible", payload["lot"])
            rapport = Rapport(OPERATION_RELANCE)
            rapport.echecs[ECHEC_TECHNIQUE].extend(ids)
            journaliser_fin(poste, user, request, meta, rapport, cause="file_indisponible")
            return ResultatRelance(rapport, False, len(ids), echec_file=True)
        return ResultatRelance(None, True, len(ids))
    rapport = relancer(ids, poste_id=poste.pk, lot_id=payload["lot"], user=user, request=request)
    journaliser_fin(poste, user, request, meta, rapport)
    return ResultatRelance(rapport, False, len(ids))


def meta_ip(request) -> str | None:
    from apps.audit.services import client_ip

    return client_ip(request)


def relancer_en_tache(
    *, lot_id: str, user_id: int, poste_id: int, candidature_ids, meta, ip, user_agent
) -> Rapport:
    """Corps de la tâche Celery : agit au nom de l'utilisateur, ne crée jamais de décision."""
    from django.contrib.auth import get_user_model

    from apps.accounts.permissions import DIRECTION_ROLES

    user = get_user_model().objects.get(pk=user_id)
    poste = PosteConcours.objects.get(pk=poste_id)
    request = _requete_differee(user, ip, user_agent)
    if not (user.is_active and user.has_role(*DIRECTION_ROLES)):
        # Compte désactivé ou rôle retiré depuis le lancement : rien n'est relancé.
        logger.warning("Lot %s : utilisateur #%s plus autorisé, relance annulée", lot_id, user_id)
        rapport = Rapport(OPERATION_RELANCE)
        rapport.echecs[ECHEC_TECHNIQUE].extend(sorted(candidature_ids))
        journaliser_fin(poste, user, request, meta, rapport, cause="utilisateur_non_autorise")
        return rapport
    rapport = relancer(
        list(candidature_ids), poste_id=poste_id, lot_id=lot_id, user=user, request=request
    )
    journaliser_fin(poste, user, request, meta, rapport)
    return rapport


# --------------------------------------------------------------------------------------
# Notation sur grille en lot (KAN-47, règle 47)
# --------------------------------------------------------------------------------------

#: Refus de ``notation.lancer_notation`` → raison d'échec du rapport.
CODES_ECHEC_NOTATION = {
    "deja_en_cours": ECHEC_NOTATION_EN_COURS,
    "grille_non_conforme": ECHEC_GRILLE_NON_CONFORME,
    "ia_non_configuree": ECHEC_IA_NON_CONFIGUREE,
    # Note devenue à jour, candidature devenue non notable : modifiée depuis le récapitulatif.
    "confirmation_requise": ECHEC_MODIFIEE,
    "non_notable": ECHEC_MODIFIEE,
    "hors_concours": ECHEC_MODIFIEE,
}


def _notation_deja_faite(lot_id: str, candidature_id: int) -> bool:
    """Notation déjà créée pour cette candidature par ce lot (tâche relivrée)."""
    return Score.objects.filter(candidature_id=candidature_id, lot_id=lot_id).exists()


def _noter_une(pk: int, *, poste_id: int, lot_id: str, user, request, confirmer: bool) -> str:
    """Lance la notation d'une candidature dans sa propre transaction ; idempotente par
    (lot, candidature). Renvoie ``""`` (lancée ou déjà lancée par ce lot) ou la raison
    d'échec. Le verrou consultatif (lot, candidature) sérialise deux exécutions concurrentes
    de la même tâche (``CELERY_TASK_ACKS_LATE``) : la seconde voit la notation de la première."""
    from . import notation

    with transaction.atomic():
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT pg_advisory_xact_lock(hashtext(%s))", [f"lot-notation:{lot_id}:{pk}"]
            )
        if _notation_deja_faite(lot_id, pk):
            return ""
        candidature = Candidature.objects.select_related("poste_concours__concours").get(
            pk=pk, poste_concours_id=poste_id
        )
        try:
            notation.lancer_notation(
                candidature,
                user,
                confirmer=confirmer,
                request=request,
                lot_id=uuid.UUID(str(lot_id)),
            )
        except notation.NotationIndisponible as exc:
            # Refus rendu (pas levé) : sa trace éventuelle (grille non conforme) est conservée.
            if exc.data.get("notabilite") == "concours_termine":
                return ECHEC_CONCOURS_TERMINE
            return CODES_ECHEC_NOTATION.get(exc.code, ECHEC_TECHNIQUE)
    return ""


def noter(
    items: list[list], *, poste_id: int, lot_id: str, inclus, user, request, exclues=()
) -> Rapport:
    """Lance une notation par candidature (par identifiant croissant), une transaction
    chacune ; une erreur n'interrompt jamais le lot. Aucune ``Decision``, aucun statut modifié.

    La confirmation de relance (règle 25) n'est donnée que pour les dossiers à notes corrigées
    que l'utilisateur a explicitement inclus ; une note devenue à jour entre le récapitulatif et
    l'exécution n'est pas relancée (échec « modifiée entre-temps »)."""
    inclus = set(inclus)
    rapport = Rapport(OPERATION_NOTATION, exclues=list(exclues))
    for pk, _statut, _derniere in sorted(items, key=lambda c: c[0]):
        try:
            raison = _noter_une(
                pk,
                poste_id=poste_id,
                lot_id=lot_id,
                user=user,
                request=request,
                confirmer=pk in inclus,
            )
        except Candidature.DoesNotExist:
            raison = ECHEC_MODIFIEE
        except Exception:  # noqa: BLE001 — une erreur n'interrompt jamais le lot (règle 20)
            logger.exception("Lot %s : erreur technique sur la candidature #%s", lot_id, pk)
            raison = ECHEC_TECHNIQUE
        if raison:
            rapport.echecs[raison].append(pk)
        else:
            rapport.succes.append(pk)
    return rapport


def executer_notation(
    payload: dict, *, poste, user, choix: dict[str, str], request
) -> ResultatRelance:
    """Notation sur grille en lot (KAN-47, règle 47), même schéma que la relance
    d'éligibilité (KAN-15, règle 25) : entrée ``lot`` de lancement dans la requête ; jusqu'à
    ``LOT_ELIGIBILITE_SYNC_MAX`` candidatures, création des notations et entrée ``lot`` de fin
    dans la requête ; au-delà, dans la tâche Celery ``evaluation.noter_grille_lot`` (au nom de
    l'utilisateur, revérifié ; idempotente par candidature ; fin écrite une fois).

    Chaque notation créée a le ``lot_id`` du lot et met en file sa propre tâche de notation."""
    exclues, inclus = partager_signales(payload, choix)
    a_traiter = [c for c in payload["c"] if c[0] not in set(exclues)]
    meta = meta_lot(payload, exclues=exclues, a_traiter=a_traiter)
    journaliser_lancement(poste, user, request, meta)
    if len(a_traiter) > seuil_synchrone():
        from .tasks import noter_grille_lot

        try:
            noter_grille_lot.delay(
                lot_id=payload["lot"],
                user_id=user.pk,
                poste_id=poste.pk,
                items=a_traiter,
                inclus=sorted(inclus),
                exclues=exclues,
                meta=meta,
                ip=meta_ip(request),
                user_agent=request.META.get("HTTP_USER_AGENT", "")[:255] if request else "",
            )
        except Exception:  # noqa: BLE001 — broker indisponible : lot clos en erreur technique
            logger.exception("Lot %s : mise en file de la notation impossible", payload["lot"])
            rapport = Rapport(OPERATION_NOTATION, exclues=exclues)
            rapport.echecs[ECHEC_TECHNIQUE].extend(c[0] for c in a_traiter)
            journaliser_fin(poste, user, request, meta, rapport, cause="file_indisponible")
            return ResultatRelance(rapport, False, len(a_traiter), echec_file=True)
        return ResultatRelance(None, True, len(a_traiter))
    rapport = noter(
        a_traiter,
        poste_id=poste.pk,
        lot_id=payload["lot"],
        inclus=inclus,
        user=user,
        request=request,
        exclues=exclues,
    )
    journaliser_fin(poste, user, request, meta, rapport)
    return ResultatRelance(rapport, False, len(a_traiter))


def noter_en_tache(
    *, lot_id, user_id, poste_id, items, inclus, exclues, meta, ip, user_agent
) -> Rapport:
    """Corps de la tâche Celery : agit au nom de l'utilisateur revérifié (actif, ``admin`` ou
    ``direction``) ; ne crée jamais de décision. Concours terminé entre-temps : rien n'est
    lancé."""
    from django.contrib.auth import get_user_model

    from apps.accounts.permissions import DIRECTION_ROLES

    user = get_user_model().objects.get(pk=user_id)
    poste = PosteConcours.objects.select_related("concours").get(pk=poste_id)
    request = _requete_differee(user, ip, user_agent)
    ids = sorted(c[0] for c in items)
    cause = ""
    if not (user.is_active and user.has_role(*DIRECTION_ROLES)):
        logger.warning("Lot %s : utilisateur #%s plus autorisé, notation annulée", lot_id, user_id)
        rapport = Rapport(OPERATION_NOTATION, exclues=list(exclues))
        rapport.echecs[ECHEC_TECHNIQUE].extend(ids)
        cause = "utilisateur_non_autorise"
    elif poste.concours.statut == Concours.Statut.TERMINE:
        rapport = Rapport(OPERATION_NOTATION, exclues=list(exclues))
        rapport.echecs[ECHEC_CONCOURS_TERMINE].extend(ids)
    else:
        rapport = noter(
            items,
            poste_id=poste_id,
            lot_id=lot_id,
            inclus=inclus,
            user=user,
            request=request,
            exclues=exclues,
        )
    journaliser_fin(poste, user, request, meta, rapport, cause=cause)
    return rapport
