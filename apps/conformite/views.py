"""Écran « Droits des personnes » (KAN-22, règles 21 à 28).

Réservé au rôle ``admin`` : un autre rôle reçoit une 403 journalisée (``access_denied``), un
visiteur non connecté est renvoyé vers la connexion (middleware). L'export et la suppression
exigent une ré-authentification récente (comme la réinitialisation TOTP, KAN-18) et une case
de confirmation ; ils sont journalisés. Le terme recherché n'est jamais journalisé.
"""

from __future__ import annotations

from allauth.account.internal.flows.reauthentication import is_reauthentication_required
from allauth.core.exceptions import ReauthenticationRequired
from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_POST, require_safe

from apps.accounts.permissions import ADMIN_ROLES
from apps.audit.services import log_consultation, role_required_logged
from apps.recruitment.models import Candidat, Candidature

from . import droits
from .forms import ExportForm, SuppressionForm

TITRE = "Droits des personnes"


def _admin_only(**kwargs):
    return role_required_logged(*ADMIN_ROLES, object_repr=TITRE, **kwargs)


def _exiger_reauthentification(request) -> None:
    if is_reauthentication_required(request, app=""):
        raise ReauthenticationRequired()


@never_cache
@require_http_methods(["GET", "HEAD", "POST"])
@_admin_only()
def droits_recherche(request):
    # Recherche en POST (jeton CSRF) : le terme (nom, CIN, email…) n'apparaît jamais dans
    # l'URL, donc ni dans l'historique du navigateur, ni dans les journaux du serveur ou du
    # mandataire, ni dans l'en-tête Referer. Un ``?q=`` en GET est ignoré.
    q = (request.POST.get("q") or "").strip()[:150] if request.method == "POST" else ""
    resultats = droits.rechercher_candidats(q)
    log_consultation(
        request,
        None,
        "droits_recherche",
        object_repr=TITRE,
        # Le terme lui-même n'est jamais journalisé (nom, CIN, email…).
        recherche_appliquee=len(q) >= droits.RECHERCHE_MIN,
        nb_resultats=len(resultats),
    )
    return render(
        request,
        "conformite/droits_recherche.html",
        {
            "q": q,
            "resultats": resultats,
            "recherche_min": droits.RECHERCHE_MIN,
            "resultats_max": droits.RESULTATS_MAX,
        },
    )


def _contexte_candidat(candidat: Candidat, suppression_form=None) -> dict:
    candidatures = list(
        Candidature.objects.filter(candidat=candidat)
        .select_related("poste_concours__concours", "offre")
        .order_by("-date_candidature", "-pk")
    )
    blocages = droits.blocages_suppression(candidat)
    codes = sorted({b.code for b in blocages})
    return {
        "candidat": candidat,
        "candidatures": candidatures,
        "blocages": [droits.LIBELLES_BLOCAGES[c] for c in codes],
        "forcable": bool(codes) and all(c in droits.BLOCAGES_FORCABLES for c in codes),
        "export_form": ExportForm(),
        "suppression_form": suppression_form or SuppressionForm(),
    }


@never_cache
@require_safe
@_admin_only()
def droits_candidat(request, pk: int):
    candidat = get_object_or_404(Candidat, pk=pk)
    log_consultation(request, candidat, "droits_candidat")
    return render(request, "conformite/droits_candidat.html", _contexte_candidat(candidat))


@never_cache
@require_POST
@_admin_only()
def droits_export(request, pk: int):
    candidat = get_object_or_404(Candidat, pk=pk)
    _exiger_reauthentification(request)
    form = ExportForm(request.POST)
    if not form.is_valid():
        messages.error(request, _("Cochez la confirmation pour exporter les données."))
        return redirect("conformite:droits_candidat", pk=candidat.pk)
    donnees = droits.exporter_donnees(candidat)
    droits.journaliser_acces(candidat, donnees, acteur=request.user, request=request)
    response = HttpResponse(
        droits.export_json(donnees), content_type="application/json; charset=utf-8"
    )
    response["Content-Disposition"] = (
        f'attachment; filename="droit-acces-candidat-{candidat.pk}.json"'
    )
    return response


@never_cache
@require_POST
@_admin_only()
def droits_suppression(request, pk: int):
    candidat = get_object_or_404(Candidat, pk=pk)
    _exiger_reauthentification(request)
    form = SuppressionForm(request.POST)
    if form.is_valid():
        try:
            resultat = droits.supprimer_candidat(
                candidat,
                motif=form.cleaned_data["motif"],
                motif_forcage=form.cleaned_data.get("motif_forcage", ""),
                forcer=form.cleaned_data.get("forcer", False),
                acteur=request.user,
                request=request,
            )
        except droits.SuppressionRefusee as exc:
            form.add_error(None, exc.message)
        else:
            messages.success(
                request,
                _(
                    "Candidat n° %(id)s supprimé : %(n)s candidature(s) et toutes les données "
                    "liées. Il ne sera plus réimporté depuis le site."
                )
                % {"id": resultat.candidat_id, "n": resultat.compteurs["candidatures"]},
            )
            return redirect("conformite:droits_recherche")
    context = _contexte_candidat(candidat, suppression_form=form)
    return render(request, "conformite/droits_candidat.html", context, status=400)
