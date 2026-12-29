"""Mise en forme de la section « Note sur grille » de la fiche candidature (KAN-47, règle 45).

Lecture seule : aucune tâche, aucun appel IA, aucune écriture (KAN-11, règle 13). Nombre de
requêtes indépendant du nombre de notations et de corrections (CA46). Valeurs inattendues
(JSON incomplet, état inconnu) affichées « — », jamais d'erreur.
"""

from __future__ import annotations

from collections import defaultdict
from decimal import Decimal

from django.db.models import Prefetch
from django.utils.translation import gettext_lazy as _

from ai.client import ia_configuree
from apps.recruitment.models import Candidature, Concours, Piece

from . import grille_calcul as calcul
from . import libelles_stockes, notation
from .models import CorrectionNote, EtatNote, Score, ScoreCritere, SourceAttendue

ETATS = {
    EtatNote.EVALUE: _("Évalué"),
    EtatNote.NON_EVALUABLE: _("Non évaluable"),
    EtatNote.A_VERIFIER: _("À vérifier"),
    EtatNote.NON_EVALUE: _("Non évalué"),
}
TYPES_DOCUMENT = {
    Piece.Type.CV: _("CV"),
    Piece.Type.DIPLOME: _("Diplôme"),
    Piece.Type.ATTESTATION_TRAVAIL: _("Attestation de travail"),
    Piece.Type.DOSSIER: _("Dossier combiné"),
}
PEREMPTION = {
    "grille": _("Grille modifiée depuis cette notation (version %(v)s active)."),
    "dossier": _("Le dossier a changé depuis cette notation."),
    "version": _(
        "Notation faite avec une version antérieure : relancez-la pour un résultat à jour."
    ),
}


def _decimal(valeur) -> Decimal | None:
    try:
        return None if valeur is None else Decimal(str(valeur))
    except Exception:  # noqa: BLE001 — valeur inattendue : « — »
        return None


def _niveau(critere, niveau) -> dict:
    echelle = critere.echelle if isinstance(critere.echelle, list) else []
    if niveau is None or not 0 <= niveau < len(echelle) or not isinstance(echelle[niveau], dict):
        return {"libelle": "", "descripteur": ""}
    return {
        "libelle": str(echelle[niveau].get("libelle") or ""),
        "descripteur": str(echelle[niveau].get("descripteur") or ""),
    }


def _extraits(ligne: ScoreCritere) -> list[dict]:
    out = []
    for x in ligne.extraits if isinstance(ligne.extraits, list) else []:
        if not isinstance(x, dict) or not x.get("citation"):
            continue
        declare = x.get("source") == SourceAttendue.DONNEES_DECLAREES
        out.append(
            {
                "citation": str(x.get("citation")),
                "declare": declare,
                "piece_id": x.get("piece_id") if not declare else None,
                "pages": str(x.get("pages") or ""),
                "type_label": TYPES_DOCUMENT.get(x.get("type"), "")
                if not declare
                else _("Données déclarées"),
            }
        )
    return out


def lignes(score: Score, corrections: dict[int, list[CorrectionNote]]) -> list[dict]:
    """Une ligne par critère : proposition IA, note retenue et origine, contribution, extraits,
    historique des corrections."""
    notes = list(score.notes.all())
    res = calcul.calculer(
        [
            calcul.NoteCritere(
                n.critere.code,
                n.etat_retenu,
                n.note_retenue,
                n.critere.bareme_max,
                n.critere.ponderation,
            )
            for n in notes
        ]
    )
    contributions = {c.code: c.contribution for c in res.criteres}
    out = []
    for n in notes:
        hist = corrections.get(n.pk, [])
        derniere = hist[0] if hist else None
        out.append(
            {
                "ligne": n,
                "critere": n.critere,
                "code": n.critere.code,
                # KAN-50 : raison stockée en français, traduite à l'affichage si elle est fixe.
                "raison": libelles_stockes.traduire(n.raison),
                "etat_ia_label": ETATS.get(n.etat_ia, "—"),
                "etat_retenu_label": ETATS.get(n.etat_retenu, "—"),
                "niveau": _niveau(n.critere, n.niveau_ia),
                "niveau_max": n.critere.niveau_max,
                "note_ia": _decimal(n.note) if n.etat_ia == EtatNote.EVALUE else None,
                "note_retenue": _decimal(n.note_retenue)
                if n.etat_retenu == EtatNote.EVALUE
                else None,
                "contribution": contributions.get(n.critere.code),
                "extraits": _extraits(n),
                "mentions": [
                    notation.MENTIONS_CRITERE[m]
                    for m in (n.mentions if isinstance(n.mentions, list) else [])
                    if m in notation.MENTIONS_CRITERE
                ],
                "derniere_correction": derniere,
                "corrections": hist,
                "derniere_correction_id": derniere.pk if derniere else 0,
            }
        )
    return out


def _partielle(score: Score) -> list[str]:
    out = []
    for d in score.documents if isinstance(score.documents, list) else []:
        if isinstance(d, dict) and d.get("non_envoye"):
            motif = notation.MOTIFS.get(d.get("motif"), d.get("motif") or "—")
            out.append(
                _("pièce n° %(n)s (%(type)s) : %(motif)s")
                % {
                    "n": d.get("piece_id"),
                    "type": TYPES_DOCUMENT.get(d.get("type"), "—"),
                    "motif": motif,
                }
            )
    return out


def fiche_context(candidature: Candidature, *, form: dict | None = None) -> dict:
    """Contexte de la section « Note sur grille » (candidatures de concours seulement)."""
    form = form or {}
    scores = list(
        Score.objects.filter(candidature_id=candidature.pk)
        .select_related("auteur", "grille")
        .order_by("-created_at", "-id")[: notation.HISTORIQUE + 3]
    )
    active = next((s for s in scores if s.active), None)
    expiree = active is not None and active.created_at < notation.delai_limite()
    en_cours = active is not None and not expiree
    closes = [s for s in scores if not s.active]
    derniere = closes[0] if closes else None
    courant = (
        derniere if derniere is not None and derniere.statut == Score.Statut.TERMINEE else None
    )
    grille = notation.grille_active(candidature.poste_concours_id)
    decisions = getattr(candidature, "_prefetched_objects_cache", {}).get("decisions")
    a_decision = bool(decisions) if decisions is not None else candidature.decisions.exists()
    n = notation.notabilite(
        candidature,
        grille=grille,
        verdict=notation.dernier_verdict(candidature.pk),
        a_decision=a_decision,
    )
    concours_termine = (
        candidature.poste_concours_id is not None
        and candidature.poste_concours.concours.statut == Concours.Statut.TERMINE
    )
    ia = ia_configuree()
    rows: list[dict] = []
    perimee: list[str] = []
    if courant is not None:
        courant_notes = (
            ScoreCritere.objects.filter(score=courant)
            .select_related("critere")
            .order_by("critere__ordre", "critere__id")
        )
        courant = (
            Score.objects.select_related("auteur", "grille", "appel_ia")
            .prefetch_related(Prefetch("notes", queryset=courant_notes))
            .get(pk=courant.pk)
        )
        corrections: dict[int, list[CorrectionNote]] = defaultdict(list)
        for c in (
            CorrectionNote.objects.filter(score_critere__score=courant)
            .select_related("auteur")
            .order_by("-created_at", "-id")
        ):
            corrections[c.score_critere_id].append(c)
        rows = lignes(courant, corrections)
        pieces = list(candidature.pieces.all())
        empreinte = notation.empreinte_dossier(candidature, pieces)
        perimee = [
            str(PEREMPTION[m] % {"v": grille.version if grille else "—"})
            if m == "grille"
            else str(PEREMPTION[m])
            for m in notation.motifs_peremption(courant, grille.pk if grille else None, empreinte)
        ]
    precedentes = [s for s in closes if courant is None or s.pk != courant.pk]
    erreurs = form.get("erreurs", {})
    valeurs = form.get("valeurs", {})
    for r in rows:
        r["erreur"] = erreurs.get(r["code"], "")
        r["valeurs"] = valeurs.get(r["code"], {})
    mentions = list(courant.mentions or []) if courant is not None else []
    return {
        "ng_aide": notation.AIDE_DECISION,
        "ng_notabilite": n,
        "ng_ia": ia,
        "ng_active": active if en_cours else None,
        "ng_expiree": expiree,
        "ng_derniere": derniere,
        "ng_motif": str(notation.MOTIFS.get(derniere.motif_echec, derniere.motif_echec or "—"))
        if derniere is not None and derniere.statut != Score.Statut.TERMINEE
        else "",
        "ng_courant": courant,
        "ng_lignes": rows,
        "ng_nb_corriges": sum(1 for r in rows if r["corrections"]),
        "ng_partielle": courant is not None
        and (courant.note_retenue is not None and courant.couverture_retenue is not None)
        and courant.couverture_retenue < calcul.COUVERTURE_PARTIELLE,
        "ng_perimee": perimee,
        "ng_mentions": [str(notation.MENTIONS[m]) for m in mentions if m in notation.MENTIONS],
        "ng_lecture_partielle": _partielle(courant) if courant is not None else [],
        "ng_precedentes": precedentes[: notation.HISTORIQUE],
        "ng_precedentes_masquees": len(precedentes) > notation.HISTORIQUE,
        "ng_lecture_seule": concours_termine,
        "ng_peut_lancer": n.ok and ia and not en_cours,
        "ng_peut_manuel": n.ok and not en_cours,
        "ng_relance": bool(scores),
        "ng_grille_active": grille,
        "ng_calcul_version": calcul.GRILLE_CALCUL_VERSION,
        "ng_motif_max": notation.MOTIF_MAX,
        "ng_message": form.get("message", ""),
        "ng_message_ton": form.get("ton", "info"),
        "ng_confirmation": form.get("confirmation"),
    }
