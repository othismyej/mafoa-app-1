"""Vues de l'analyse d'adéquation (spec KAN-43, règles 23 à 29 et 32 à 34).

Refus renvoyés (jamais levés) pour que la trace ``access_denied`` survive à
``ATOMIC_REQUESTS``. Aucune vue ne crée de décision ni ne modifie un statut.
"""

from __future__ import annotations

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET, require_POST

from ai.client import ia_configuree
from apps.accounts.permissions import DIRECTION_ROLES
from apps.audit.services import deny, log_consultation, role_required_logged
from apps.recruitment.models import Candidature, OffreEmploi
from apps.recruitment.views import FRAGMENT_HEADER

from . import presenters, services


def _refus_role(request, **kwargs):
    if not request.user.is_authenticated:
        # Normalement déjà fait par LoginRequiredMiddleware : connexion, jamais une 403.
        return redirect_to_login(request.get_full_path(), settings.LOGIN_URL)
    if not request.user.has_role(*DIRECTION_ROLES):
        return deny(request, **kwargs)
    return None


def _section(request, candidature, *, message="", ton="info", status=200, confirmation=False):
    """Fragment « Adéquation avec l'offre ». Pendant une analyse active, état seulement (aucune
    donnée du dossier, non journalisé) ; sinon résultat complet, journalisé (CA40)."""
    context = presenters.fiche_context(candidature)
    if context["adq_active"] is not None:
        context.update(adq_resultat=None, adq_precedentes=[], adq_precedentes_masquees=False)
    else:
        log_consultation(request, candidature, "fragment", fragment="adequation")
    context.update(
        {
            "c": candidature,
            "adq_message": message,
            "adq_message_ton": ton,
            "adq_confirmation": confirmation,
            "adq_fragment": True,
        }
    )
    response = render(request, "adequation/_section.html", context, status=status)
    response["Cache-Control"] = "no-store"
    response[FRAGMENT_HEADER] = "1"  # bloc renvoyé par l'application (decision.js)
    return response


def _candidature(pk: int) -> Candidature:
    return get_object_or_404(
        Candidature.objects.select_related("offre__organisation", "candidat"), pk=pk
    )


@require_POST
def lancer(request, pk: int):
    """« Analyser l'adéquation » / « Relancer l'analyse » (règles 23 à 25)."""
    if (refus := _refus_role(request, candidature_id=pk)) is not None:
        return refus
    candidature = _candidature(pk)
    htmx = request.headers.get("HX-Request") == "true"
    try:
        services.lancer_analyse(
            candidature,
            request.user,
            confirmer=request.POST.get("confirmer") == "1",
            request=request,
        )
    except services.AdequationIndisponible as exc:
        if exc.code == "hors_offre":
            if htmx:
                return render(
                    request,
                    "components/alert.html",
                    {"message": exc.message, "tone": "warning"},
                    status=400,
                )
            messages.warning(request, exc.message)
            return redirect("recruitment:candidature_detail", pk=pk)
        if htmx:
            return _section(
                request,
                candidature,
                message=exc.message,
                ton="info" if exc.code == "confirmation_requise" else "warning",
                status=exc.status,
                confirmation=exc.code == "confirmation_requise",
            )
        messages.warning(request, exc.message)
        return redirect("recruitment:candidature_detail", pk=pk)
    if htmx:
        return _section(request, candidature, message=_("Analyse lancée."), ton="success")
    messages.success(request, _("Analyse d’adéquation lancée."))
    return redirect("recruitment:candidature_detail", pk=pk)


@require_GET
@role_required_logged(*DIRECTION_ROLES, candidature_kwarg="pk")
def etat(request, pk: int):
    """Fragment interrogé toutes les 3 s pendant l'analyse (règle 23)."""
    candidature = get_object_or_404(
        Candidature.objects.select_related("offre__organisation", "candidat"),
        pk=pk,
        type=Candidature.Type.OFFRE,
    )
    return _section(request, candidature)


def _repr_offre(pk) -> str:
    return f"Offre d'emploi #{pk}"


@require_POST
def lancer_offre(request, pk: int):
    """Lancement sur toute l'offre, en deux temps (règle 28) : confirmation, puis exécution du
    périmètre figé par un jeton signé (10 minutes, usage unique)."""
    if (refus := _refus_role(request, object_repr=_repr_offre(pk))) is not None:
        return refus
    offre = get_object_or_404(OffreEmploi.objects.select_related("organisation"), pk=pk)
    if not ia_configuree():
        messages.warning(request, str(services.REFUS["ia_non_configuree"][0]))
        return redirect("recruitment:offre_detail", pk=pk)
    jeton = request.POST.get("jeton", "")
    if not jeton:
        prep = services.preparer_lot(offre)
        return render(
            request,
            "adequation/lot_confirmation.html",
            {
                "offre": offre,
                "prep": prep,
                "plafond": settings.ADEQUATION_LOT_MAX,
                "jeton": services.signer_jeton(offre, request.user, prep) if prep.ids else "",
            },
        )
    try:
        payload = services.lire_jeton(jeton, offre=offre, user=request.user)
        rapport = services.executer_lot(offre, request.user, payload, request=request)
    except services.JetonInvalide:
        messages.warning(
            request,
            _(
                "Confirmation expirée, déjà utilisée ou invalide : aucune analyse n’a été "
                "lancée. Recommencez depuis la page de l’offre."
            ),
        )
        return redirect("recruitment:offre_detail", pk=pk)
    message = _("%(n)d analyse(s) lancée(s).") % {"n": len(rapport.lances)}
    if rapport.ignores:
        message += " " + _("%(n)d candidature(s) ignorée(s) (déjà analysée(s) ou en cours).") % {
            "n": len(rapport.ignores)
        }
    if rapport.total > rapport.plafond:
        message += " " + _(
            "Plafond atteint : seules les %(p)d candidatures les plus anciennes ont été "
            "lancées sur %(t)d ; relancez pour les suivantes."
        ) % {"p": rapport.plafond, "t": rapport.total}
    messages.success(request, message)
    return redirect("recruitment:offre_detail", pk=pk)
