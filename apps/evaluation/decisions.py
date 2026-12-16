"""Règles des décisions humaines (spec KAN-13).

Toutes les règles sont appliquées ici, dans le service, et pas seulement dans l'interface :
valeurs permises, table des transitions, motif, révision, concours terminé, avertissements.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from django.utils.translation import gettext as _
from django.utils.translation import gettext_noop

from apps.recruitment.models import Candidature, Concours

S = Candidature.Statut

DECISIONS = (S.ELIGIBLE, S.NON_ELIGIBLE, S.PRESELECTIONNEE, S.CONVOQUEE, S.RETENUE, S.REJETEE)

# Statut courant → décisions permises (règle 4).
TRANSITIONS: dict[str, tuple[str, ...]] = {
    S.RECUE: (S.ELIGIBLE, S.NON_ELIGIBLE, S.REJETEE),
    S.EN_ANALYSE: (S.ELIGIBLE, S.NON_ELIGIBLE, S.REJETEE),
    S.A_VERIFIER: (S.ELIGIBLE, S.NON_ELIGIBLE, S.REJETEE),
    S.ELIGIBLE: (S.NON_ELIGIBLE, S.PRESELECTIONNEE, S.CONVOQUEE, S.REJETEE),
    S.NON_ELIGIBLE: (S.ELIGIBLE, S.REJETEE),
    S.PRESELECTIONNEE: (S.CONVOQUEE, S.REJETEE, S.ELIGIBLE),
    S.CONVOQUEE: (S.RETENUE, S.REJETEE, S.PRESELECTIONNEE),
    S.RETENUE: (S.REJETEE, S.CONVOQUEE),
    S.REJETEE: (S.ELIGIBLE, S.NON_ELIGIBLE),
}

# Retours en arrière dans le parcours (règle 6) : confirmation explicite requise.
REVISIONS = {
    (S.PRESELECTIONNEE, S.ELIGIBLE),
    (S.CONVOQUEE, S.PRESELECTIONNEE),
    (S.RETENUE, S.CONVOQUEE),
    (S.RETENUE, S.REJETEE),
    (S.REJETEE, S.ELIGIBLE),
    (S.REJETEE, S.NON_ELIGIBLE),
}
REQUALIFICATIONS = {(S.ELIGIBLE, S.NON_ELIGIBLE), (S.NON_ELIGIBLE, S.ELIGIBLE)}

# Candidatures spontanées (KAN-39, règle 29) : table distincte, appliquée selon le type. La table
# ci-dessus (concours et offres, KAN-13) est inchangée et ne contient jamais « vivier ».
SPONTANEE = Candidature.Type.SPONTANEE
DECISIONS_SPONTANEE = (S.VIVIER, S.REJETEE)
TRANSITIONS_SPONTANEE: dict[str, tuple[str, ...]] = {
    S.RECUE: (S.VIVIER, S.REJETEE),
    S.EN_ANALYSE: (S.VIVIER, S.REJETEE),
    S.VIVIER: (S.REJETEE,),
    S.REJETEE: (S.VIVIER,),
}
REVISIONS_SPONTANEE = {(S.REJETEE, S.VIVIER)}

MOTIF_MIN, MOTIF_MAX = 10, 2000
# Refus journalisés (Q6) : signes d'un envoi direct, pas d'une erreur de saisie.
# « hors_perimetre » (KAN-46, règle 56) : le bouton est masqué sur une spontanée figée, un envoi
# est donc anormal et tracé.
CODES_REFUS_JOURNALISES = {"transition_interdite", "valeur_interdite", "hors_perimetre"}
AVERTISSEMENT_ANOMALIE = "anomalie_haute"
AVERTISSEMENT_QUOTA = "quota_atteint"
# Candidature spontanée (KAN-39, règle 30 bis) : « vivier » sans consentement établi.
AVERTISSEMENT_CONSENTEMENT_REFUSE = "consentement_refuse"
AVERTISSEMENT_CONSENTEMENT_INCONNU = "consentement_inconnu"
# KAN-46, règle 69 : décision sur une candidature qui n'est plus présente au site.
AVERTISSEMENT_ABSENTE = "candidature_absente_du_site"
CONSENTEMENT_OUI, CONSENTEMENT_NON, CONSENTEMENT_INCONNU = "oui", "non", "inconnu"


class DecisionError(Exception):
    """Décision refusée : rien n'est enregistré."""

    def __init__(self, message: str, code: str):
        super().__init__(message)
        self.message = message
        self.code = code


@dataclass
class ConfirmationRequise(Exception):
    """Décision possible, mais une confirmation explicite est nécessaire."""

    revision: bool = False
    decision_remplacee_id: int | None = None
    avertissements: list[str] = field(default_factory=list)


def decisions_permises(statut: str, type_candidature: str | None = None) -> tuple[str, ...]:
    if type_candidature == SPONTANEE:
        return TRANSITIONS_SPONTANEE.get(statut, ())
    return TRANSITIONS.get(statut, ())


def concours_termine(candidature: Candidature) -> bool:
    poste = candidature.poste_concours
    return bool(poste and poste.concours.statut == Concours.Statut.TERMINE)


def est_revision(
    statut: str, decision: str, a_deja_une_decision: bool, type_candidature: str | None = None
) -> bool:
    if type_candidature == SPONTANEE:
        return (statut, decision) in REVISIONS_SPONTANEE
    if (statut, decision) in REVISIONS:
        return True
    return a_deja_une_decision and (statut, decision) in REQUALIFICATIONS


def nettoyer_motif(motif: str | None) -> str:
    motif = (motif or "").strip()
    if len(motif) < MOTIF_MIN:
        raise DecisionError(_("Le motif est obligatoire (10 caractères minimum)."), "motif_court")
    if len(motif) > MOTIF_MAX:
        raise DecisionError(
            _("Le motif ne peut pas dépasser 2 000 caractères (%(n)d saisis).") % {"n": len(motif)},
            "motif_long",
        )
    return motif


def verifier_transition(statut: str, decision: str, type_candidature: str | None = None) -> None:
    # Spontanée : toute valeur de statut hors de la table est une transition interdite
    # (règle 29) ; une valeur inconnue reste une « valeur interdite ».
    valeurs = S.values if type_candidature == SPONTANEE else DECISIONS
    if decision not in valeurs:
        raise DecisionError(
            _("« %(d)s » n'est pas une décision possible.") % {"d": decision}, "valeur_interdite"
        )
    if decision == statut:
        raise DecisionError(
            _("La candidature est déjà %(s)s.") % {"s": S(decision).label}, "deja_dans_ce_statut"
        )
    if decision not in decisions_permises(statut, type_candidature):
        raise DecisionError(
            _("Transition interdite : %(a)s → %(b)s.")
            % {"a": S(statut).label if statut in S.values else statut, "b": S(decision).label},
            "transition_interdite",
        )


def etat_consentement(candidature: Candidature) -> str:
    """Consentement à la conservation au vivier : « oui », « non » ou « inconnu » (KAN-39)."""
    try:
        details = candidature.details_spontanee
    except Candidature.details_spontanee.RelatedObjectDoesNotExist:
        details = None
    valeur = details.consentement_vivier if details else None
    if valeur is True:
        return CONSENTEMENT_OUI
    if valeur is False:
        return CONSENTEMENT_NON
    return CONSENTEMENT_INCONNU


def avertissements(candidature: Candidature, decision: str) -> list[str]:
    """Avertissements non bloquants (règle 10) : confirmation requise.

    Candidature spontanée (KAN-39) : ni « anomalie haute » ni « quota » (règle 30 : aucune
    décision de sélection) ; « vivier » sans consentement établi demande une confirmation
    (règle 30 bis).
    """
    absente = [AVERTISSEMENT_ABSENTE] if candidature.absente_du_site_le is not None else []
    if candidature.type == SPONTANEE:
        if decision != S.VIVIER:
            return absente
        etat = etat_consentement(candidature)
        if etat == CONSENTEMENT_NON:
            return [AVERTISSEMENT_CONSENTEMENT_REFUSE, *absente]
        if etat == CONSENTEMENT_INCONNU:
            return [AVERTISSEMENT_CONSENTEMENT_INCONNU, *absente]
        return absente
    result = []
    if (
        decision in (S.PRESELECTIONNEE, S.CONVOQUEE, S.RETENUE)
        and candidature.anomalies.filter(resolue=False, gravite="haute").exists()
    ):
        result.append(AVERTISSEMENT_ANOMALIE)
    if decision == S.RETENUE:
        cible = candidature.poste_concours or candidature.offre
        filtre = {"poste_concours": cible} if candidature.poste_concours else {"offre": cible}
        retenues = (
            Candidature.objects.filter(statut=S.RETENUE, **filtre)
            .exclude(pk=candidature.pk)
            .count()
        )
        if cible is not None and retenues >= cible.nombre_postes:
            result.append(AVERTISSEMENT_QUOTA)
    # Le verrou ne porte que sur la candidature : deux décisions « retenue » simultanées sur le
    # même poste peuvent passer ce contrôle. Acceptable, ce n'est qu'un avertissement (Q7).
    return result + absente


def verifier_perimetre(candidature: Candidature) -> None:
    """Spontanée figée (KAN-46, règles 56-57) : plus aucune décision, refus serveur."""
    if candidature.hors_perimetre_le is None:
        return
    if candidature.motif_hors_perimetre == Candidature.MotifHorsPerimetre.CV_RETIRE:
        message = _(
            "Dossier spontané hors périmètre : le CV a été retiré du site. Aucune décision "
            "n'est possible tant qu'un CV n'est pas de nouveau déposé."
        )
    else:
        message = _(
            "Dossier spontané figé : le candidat a postulé depuis à un poste ou une offre. "
            "Aucune décision n'est possible sur ce dossier."
        )
    raise DecisionError(message, "hors_perimetre")


# --------------------------------------------------------------------------------------
# Décisions en lot (spec KAN-15, règles 2 à 4) : sous-ensemble fermé de la table ci-dessus,
# décisions d'avancement uniquement, révisions exclues. Appliqué dans ``record_decision``.
# --------------------------------------------------------------------------------------

DECISIONS_LOT = (S.ELIGIBLE, S.PRESELECTIONNEE, S.CONVOQUEE)
# Décision en lot → statuts courants acceptés.
TRANSITIONS_LOT: dict[str, tuple[str, ...]] = {
    S.ELIGIBLE: (S.RECUE, S.EN_ANALYSE, S.A_VERIFIER, S.NON_ELIGIBLE),
    S.PRESELECTIONNEE: (S.ELIGIBLE,),
    S.CONVOQUEE: (S.ELIGIBLE, S.PRESELECTIONNEE),
}
# Avertissement propre aux lots (règle 14) : « éligible » sur un verdict moteur non favorable.
AVERTISSEMENT_VERDICT = "verdict_non_favorable"


def transition_lot_permise(statut: str, decision: str, a_deja_une_decision: bool) -> bool:
    """Vrai si la transition peut être traitée en lot (jamais une révision, règle 4)."""
    return statut in TRANSITIONS_LOT.get(decision, ()) and not est_revision(
        statut, decision, a_deja_une_decision
    )


def verifier_transition_lot(statut: str, decision: str, a_deja_une_decision: bool) -> None:
    if decision not in DECISIONS_LOT:
        raise DecisionError(
            _("« %(d)s » ne peut pas être décidé en lot.") % {"d": decision},
            "valeur_interdite_en_lot",
        )
    if not transition_lot_permise(statut, decision, a_deja_une_decision):
        raise DecisionError(
            _("Cette transition ne peut pas être traitée en lot : à faire depuis la fiche."),
            "transition_interdite_en_lot",
        )


AVERTISSEMENT_LIBELLES = {
    AVERTISSEMENT_ANOMALIE: gettext_noop(
        "Ce dossier a au moins une anomalie de gravité haute non résolue."
    ),
    AVERTISSEMENT_QUOTA: gettext_noop(
        "Le nombre de postes à pourvoir est déjà atteint pour cette cible."
    ),
    AVERTISSEMENT_CONSENTEMENT_REFUSE: gettext_noop(
        "Le candidat a refusé la conservation de son dossier au vivier."
    ),
    AVERTISSEMENT_CONSENTEMENT_INCONNU: gettext_noop(
        "Le consentement du candidat à la conservation au vivier n’est pas établi."
    ),
    AVERTISSEMENT_ABSENTE: gettext_noop(
        "Cette candidature n’est plus présente sur le site (retirée, ou compte supprimé ou "
        "désactivé)."
    ),
    AVERTISSEMENT_VERDICT: gettext_noop(
        "Ces dossiers n’ont pas été jugés éligibles par le moteur. En les déclarant éligibles "
        "en lot, vous attestez les avoir examinés."
    ),
}
