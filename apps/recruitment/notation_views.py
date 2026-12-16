"""Notation sur grille de la fiche candidature : lancement, état, notation manuelle, correction
(KAN-47, lot 2 : règles 24 à 26, 34, 38 à 42, 45).

Contrôle de rôle côté serveur sur chaque vue, fragment HTMX et ``POST`` (CSRF) ; refus
**renvoyés** (jamais levés) pour que la trace ``access_denied`` survive à ``ATOMIC_REQUESTS``.
Aucune vue ne crée de décision ni ne modifie un statut ; toutes les écritures passent par
``apps.evaluation.notation``.
"""

from __future__ import annotations

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.http import HttpResponseNotFound
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET, require_POST

from apps.accounts.permissions import DIRECTION_ROLES
from apps.audit.models import AuditAction
from apps.audit.services import deny, log, log_consultation, role_required_logged
from apps.evaluation import notation
from apps.evaluation import notation_presenters as presenters
from apps.evaluation.models import Score

from .models import Candidature
from .views import FRAGMENT_HEADER, _fiche_queryset

#: Refus de correction journalisés (paramètres forgés, concurrence, notation non courante).
REFUS_JOURNALISES = {"critere_inconnu", "concurrence", "score_non_courant", "concours_termine"}


def _refus_role(request, pk: int):
    if not request.user.is_authenticated:
        # Normalement déjà fait par LoginRequiredMiddleware : connexion, jamais une 403.
        return redirect_to_login(request.get_full_path(), settings.LOGIN_URL)
    if not request.user.has_role(*DIRECTION_ROLES):
        return deny(request, candidature_id=pk)
    return None


def _htmx(request) -> bool:
    return request.headers.get("HX-Request") == "true"


def _candidature(pk: int) -> Candidature:
    return get_object_or_404(_fiche_queryset(), pk=pk)


def _section(request, candidature: Candidature, *, form: dict | None = None, status: int = 200):
    """Fragment « Note sur grille ». Pendant une notation active, état seulement (aucune
    donnée du dossier, non journalisé) ; sinon section complète, journalisée (CA43)."""
    context = presenters.fiche_context(candidature, form=form)
    if context["ng_active"] is None:
        log_consultation(request, candidature, "fragment", fragment="score_grille")
    context["c"] = candidature
    response = render(request, "evaluation/_note_grille.html", context, status=status)
    response["Cache-Control"] = "no-store"
    response[FRAGMENT_HEADER] = "1"  # bloc renvoyé par l'application (decision.js)
    return response


def _hors_concours(request, pk: int, message):
    if _htmx(request):
        response = render(
            request, "components/alert.html", {"message": message, "tone": "warning"}, status=400
        )
        response[FRAGMENT_HEADER] = "1"
        return response
    messages.warning(request, message)
    return redirect("recruitment:candidature_detail", pk=pk)


def _refus_lancement(request, candidature, exc: notation.NotationIndisponible, action: str):
    if exc.code == "hors_concours":
        return _hors_concours(request, candidature.pk, exc.message)
    if not _htmx(request):
        messages.warning(request, str(exc.message))
        return redirect("recruitment:candidature_detail", pk=candidature.pk)
    form = {"message": exc.message, "ton": "warning"}
    if exc.code == "confirmation_requise":
        form = {
            "confirmation": {
                "action": action,
                "a_jour": exc.data.get("a_jour", False),
                "nb_corrections": exc.data.get("nb_corrections", 0),
            }
        }
    return _section(request, candidature, form=form, status=exc.status)


@require_POST
def notation_lancer(request, pk: int):
    """« Noter sur la grille » / « Relancer la notation » (règles 24 à 26)."""
    if (refus := _refus_role(request, pk)) is not None:
        return refus
    candidature = _candidature(pk)
    try:
        notation.lancer_notation(
            candidature,
            request.user,
            confirmer=request.POST.get("confirmer") == "1",
            request=request,
        )
    except notation.NotationIndisponible as exc:
        return _refus_lancement(request, candidature, exc, "lancer")
    if _htmx(request):
        return _section(request, candidature)
    messages.success(request, _("Notation sur la grille lancée."))
    return redirect("recruitment:candidature_detail", pk=pk)


@require_GET
@role_required_logged(*DIRECTION_ROLES, candidature_kwarg="pk")
def notation_etat(request, pk: int):
    """Fragment interrogé toutes les 3 s pendant la notation (règle 24)."""
    candidature = get_object_or_404(_fiche_queryset(), pk=pk, type=Candidature.Type.CONCOURS)
    return _section(request, candidature)


@require_POST
def notation_manuelle(request, pk: int):
    """« Noter manuellement » (règle 34) : score humain, notes saisies par corrections."""
    if (refus := _refus_role(request, pk)) is not None:
        return refus
    candidature = _candidature(pk)
    try:
        notation.noter_manuellement(
            candidature,
            request.user,
            confirmer=request.POST.get("confirmer") == "1",
            request=request,
        )
    except notation.NotationIndisponible as exc:
        return _refus_lancement(request, candidature, exc, "manuel")
    message = _("Notation manuelle créée : saisissez chaque note avec son motif.")
    if _htmx(request):
        return _section(request, candidature, form={"message": message, "ton": "success"})
    messages.success(request, message)
    return redirect("recruitment:candidature_detail", pk=pk)


def _journaliser_refus(request, pk: int, code: str, **metadata) -> None:
    """Refus anormal tracé (paramètres forgés, concurrence) : sans note ni motif saisis."""
    log(
        AuditAction.UPDATE,
        request=request,
        object_repr=f"Candidature #{pk}",
        metadata={
            "operation": "correction_note",
            "refus": code,
            "candidature_id": pk,
            **metadata,
        },
    )


def _entier(valeur) -> int | None:
    valeur = (valeur or "").strip()
    return int(valeur) if valeur.isascii() and valeur.isdigit() else None


@require_POST
def notation_corriger(request, pk: int, score_pk: int):
    """Correction d'une note de critère, motif obligatoire (règles 38 à 42)."""
    if (refus := _refus_role(request, pk)) is not None:
        return refus
    candidature = _candidature(pk)
    if candidature.type != Candidature.Type.CONCOURS:
        return _hors_concours(request, pk, str(notation.REFUS["hors_concours"][0]))
    score = Score.objects.filter(pk=score_pk, candidature_id=pk).first()
    if score is None:
        # Score d'une autre candidature ou inexistant : rien n'est écrit, refus tracé.
        _journaliser_refus(request, pk, "parametre_invalide", score_id=score_pk)
        return HttpResponseNotFound()
    data = request.POST
    code = (data.get("critere") or "").strip()[:10]
    valeurs = {
        "note": (data.get("note") or "")[:20],
        "motif": (data.get("motif") or "")[: notation.MOTIF_MAX + 100],
        "non_evaluable": data.get("mode") == "non_evaluable",
    }
    try:
        notation.corriger(
            score,
            code,
            request.user,
            note=data.get("note"),
            non_evaluable=data.get("mode") == "non_evaluable",
            motif=data.get("motif", ""),
            derniere_correction=_entier(data.get("derniere_correction")),
            request=request,
        )
    except notation.CorrectionRefusee as exc:
        if exc.code in REFUS_JOURNALISES:
            _journaliser_refus(request, pk, exc.code, score_id=score.pk, critere=code)
        if not _htmx(request):
            messages.warning(request, str(exc.message))
            return redirect("recruitment:candidature_detail", pk=pk)
        if exc.code == "concurrence":
            form = {"message": exc.message, "ton": "warning"}  # fragment rafraîchi
        else:
            form = {
                "message": exc.message,
                "ton": "warning",
                "erreurs": {code: exc.message},
                "valeurs": {code: valeurs},
            }
        return _section(request, _candidature(pk), form=form, status=exc.status)
    message = _("Note corrigée et inscrite au journal.")
    if _htmx(request):
        return _section(request, _candidature(pk), form={"message": message, "ton": "success"})
    messages.success(request, message)
    return redirect("recruitment:candidature_detail", pk=pk)
