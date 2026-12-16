"""Mise en forme de l'analyse d'adéquation : fiche candidature et liste d'une offre
(spec KAN-43, G). Lecture seule : aucune tâche, aucun appel IA, aucune écriture.
"""

from __future__ import annotations

from django.utils.translation import gettext_lazy as _

from ai.client import ia_configuree

from . import calcul, entree
from .analyse import NON_RETROUVE
from .models import AnalyseAdequation
from .services import (
    MOTIFS,
    PROMPT_VERSION,
    contenu_change,
    delai_limite,
    derniere_close_par_candidature,
    est_perimee,
    version_anterieure,
)

#: Analyses précédentes affichées (repliées) sur la fiche ; au-delà, mention seulement.
HISTORIQUE = 20

ETATS_CRITERE = {
    calcul.EVALUE: _("Évalué"),
    calcul.A_VERIFIER: _("À vérifier"),
    calcul.NON_APPLICABLE: _("Non applicable"),
}
ORIGINES = {"deterministe": _("Calcul déterministe"), "ia": _("Proposition IA")}
STATUTS_COMPETENCE = {
    "couverte": _("Couverte"),
    "partielle": _("Partielle"),
    "non_trouvee": _("Non trouvée"),
    "attestee": _("Attestée"),
    calcul.A_VERIFIER: _("À vérifier"),
}
LIBELLES_CRITERES = {
    "competences": _("Compétences attendues"),
    "experience_pertinence": _("Pertinence des expériences"),
    "experience_duree": _("Années d’expérience"),
    "niveau": _("Niveau d’études"),
    "specialite": _("Spécialité de formation"),
    "langues": _("Langues"),
    "secteur": _("Connaissance du secteur"),
}
MENTIONS = {
    "cv_tronque": _("CV tronqué pour l’analyse."),
    "lecture_peu_fiable": _("Lecture du CV peu fiable : vérifiez le CV dans la visionneuse."),
    "questions_insuffisantes": _("Moins de 3 questions d’entretien vérifiables ont été proposées."),
    "aucune_exigence": _("Score non calculable : l’offre ne précise aucune exigence."),
    "contenu_suspect": _(
        "Contenu suspect dans le CV (instructions adressées à l’IA) : les critères évalués "
        "par l’IA sont à vérifier."
    ),
}


def _element(e: dict) -> dict:
    out = {**e, "statut_label": STATUTS_COMPETENCE.get(e.get("statut"), "—")}
    if e.get("mention") == NON_RETROUVE:
        out["extrait"] = ""  # jamais affiché, même enregistré par une version antérieure
    return out


def _critere(d: dict) -> dict:
    """Critère enregistré → affichage ; valeurs inattendues affichées « — » (jamais d'erreur).
    Un extrait non retrouvé n'est jamais affiché (seule la mention l'est)."""
    if not isinstance(d, dict):
        return {"libelle": "—", "etat_label": "—"}
    code = d.get("code")
    return {
        **d,
        "libelle": LIBELLES_CRITERES.get(code, d.get("libelle") or "—"),
        "etat_label": ETATS_CRITERE.get(d.get("etat"), "—"),
        "origine_label": ORIGINES.get(d.get("evaluation"), "—"),
        "extraits": [] if d.get("mention") == NON_RETROUVE else (d.get("extraits") or []),
        "elements": [_element(e) for e in (d.get("elements") or []) if isinstance(e, dict)],
    }


def resultat(analyse: AnalyseAdequation) -> dict:
    return {
        "analyse": analyse,
        "criteres": [_critere(d) for d in (analyse.criteres or [])],
        "partiel": analyse.couverture is not None
        and analyse.couverture < calcul.COUVERTURE_PARTIELLE,
        "mentions": [MENTIONS[m] for m in (analyse.mentions or []) if m in MENTIONS],
        "peu_fiable": "lecture_peu_fiable" in (analyse.mentions or []),
        "points_forts": _avec_libelle(analyse.points_forts),
        "ecarts": _avec_libelle(analyse.ecarts),
        "questions": _avec_libelle(analyse.questions),
    }


def _avec_libelle(items) -> list[dict]:
    return [
        {**i, "critere_libelle": LIBELLES_CRITERES.get(i.get("critere"), "—")}
        for i in (items or [])
        if isinstance(i, dict)
    ]


def fiche_context(candidature) -> dict:
    """Contexte de la section « Adéquation avec l'offre » (offres seulement). Nombre de requêtes
    indépendant du nombre d'analyses (au plus ``HISTORIQUE + 1`` lues)."""
    analyses = list(
        AnalyseAdequation.objects.filter(candidature_id=candidature.pk)
        .select_related("lance_par", "cv_piece")
        .order_by("-created_at", "-id")[: HISTORIQUE + 3]
    )
    active = next((a for a in analyses if a.active), None)
    expiree = active is not None and active.created_at < delai_limite()
    closes = [a for a in analyses if not a.active]
    derniere = closes[0] if closes else None
    cv = entree.cv_de(candidature)
    ia = ia_configuree()
    res = None
    perimee = anterieure = False
    if derniere is not None and derniere.statut == AnalyseAdequation.Statut.TERMINEE:
        res = resultat(derniere)
        perimee = contenu_change(derniere, entree.empreinte_offre(candidature.offre), cv)
        anterieure = version_anterieure(derniere)
    precedentes = [a for a in closes if a is not derniere]
    en_cours = active is not None and not expiree
    return {
        "adq_active": active if en_cours else None,
        "adq_expiree": expiree,
        "adq_derniere": derniere,
        "adq_motif": str(MOTIFS.get(derniere.motif_echec, derniere.motif_echec))
        if derniere and derniere.statut != AnalyseAdequation.Statut.TERMINEE
        else "",
        "adq_resultat": res,
        "adq_perimee": perimee,
        # KAN-46, règle 52 : analyse faite sur une version du CV remplacée depuis sur le site.
        "adq_cv_remplace_le": (
            derniere.cv_piece.remplacee_le
            if res is not None and derniere.cv_piece is not None
            else None
        ),
        "adq_version_anterieure": anterieure,
        "adq_precedentes": precedentes[:HISTORIQUE],
        "adq_precedentes_masquees": len(precedentes) > HISTORIQUE,
        "adq_ia": ia,
        "adq_cv_etat": cv.etat,
        "adq_aucun_cv": cv.etat == entree.AUCUN,
        "adq_peut_lancer": ia and cv.etat != entree.AUCUN and not en_cours,
        "adq_relance": bool(analyses),
        "adq_prompt_version": PROMPT_VERSION,
        "adq_offre_discriminatoire": entree.offre_discriminatoire(candidature.offre),
        "adq_annee_diplome": entree.offre_annee_diplome(candidature.offre),
        "adq_ponderations": calcul.PONDERATIONS_ADEQUATION,
    }


# --------------------------------------------------------------------------------------
# Liste des candidatures d'une offre (règle 34)
# --------------------------------------------------------------------------------------


def colonne_adequation(candidatures: list, offre) -> None:
    """Renseigne ``adequation_affichage`` et ``adequation_marqueurs`` sur chaque ligne (déjà
    annotée par ``annoter_adequation``) ; trois requêtes au plus, quel que soit le nombre."""
    avec_score = [c.pk for c in candidatures if getattr(c, "adequation_score", None) is not None]
    analyses = derniere_close_par_candidature(avec_score) if avec_score else {}
    pieces = entree.pieces_cv(avec_score) if avec_score else {}
    empreinte = entree.empreinte_offre(offre) if avec_score else ""
    for c in candidatures:
        c.adequation_marqueurs = []
        if getattr(c, "adequation_active", False):
            c.adequation_affichage = "en_cours"
            continue
        score = getattr(c, "adequation_score", None)
        if score is None:
            c.adequation_affichage = ""
            continue
        c.adequation_affichage = "score"
        analyse = analyses.get(c.pk)
        if analyse is None:
            continue
        if est_perimee(analyse, empreinte, entree.cv_utilise(pieces.get(c.pk, []))):
            c.adequation_marqueurs.append("perimee")
        if analyse.couverture is not None and analyse.couverture < calcul.COUVERTURE_PARTIELLE:
            c.adequation_marqueurs.append("partiel")


def lot_context(offre) -> dict:
    """Bouton « Analyser les candidatures sans analyse à jour (N) » de la page d'une offre."""
    from .services import candidatures_a_analyser

    return {
        "adq_lot_n": len(candidatures_a_analyser(offre)),
        "adq_ia": ia_configuree(),
        "adq_offre_discriminatoire": entree.offre_discriminatoire(offre),
        "adq_annee_diplome": entree.offre_annee_diplome(offre),
    }
