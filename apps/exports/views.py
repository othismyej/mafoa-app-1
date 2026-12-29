"""Exports des candidatures (KAN-37), listes officielles et courriers (KAN-49).

Réservés à ``admin`` et ``direction``. Un refus est journalisé (``access_denied``) et la 403
renvoyée ; chaque fichier produit est journalisé (``export``) avec le périmètre, le format et le
nombre de lignes, sans nom ni identifiant de candidature dans les métadonnées.

- Exports Excel des candidatures (KAN-37) : ``GET``/``HEAD`` uniquement.
- Listes officielles PDF / Excel (KAN-49) : ``GET``/``HEAD`` uniquement.
- Courriers (KAN-49) : ``POST`` (date, heure et lieu saisis pour une convocation).
"""

from __future__ import annotations

from django.conf import settings
from django.contrib import messages
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import translation
from django.utils.translation import gettext as _
from django.views.decorators.http import require_POST, require_safe

from apps.accounts.permissions import DIRECTION_ROLES
from apps.audit.models import AuditAction
from apps.audit.services import log, log_consultation, role_required_logged
from apps.recruitment.filters import filter_candidatures
from apps.recruitment.models import Concours, PosteConcours

from . import candidatures as xlsx
from . import courriers, listes, pdf
from .forms import ConvocationForm

FORMAT = "xlsx"


def _nombre(n: int) -> str:
    return f"{n:,}".replace(",", " ")


def _au_dela_du_plafond(request, total: int, retour: str):
    plafond = settings.EXPORT_CANDIDATURES_MAX_ROWS
    if total <= plafond:
        return None
    messages.warning(
        request,
        _(
            "L’export est limité à %(max)s candidatures (%(n)s correspondent) : "
            "restreignez les filtres."
        )
        % {"max": _nombre(plafond), "n": _nombre(total)},
    )
    return redirect(retour)


def _fichier(contenu: bytes, nom: str, content_type: str = xlsx.CONTENT_TYPE) -> HttpResponse:
    response = HttpResponse(contenu, content_type=content_type)
    response["Content-Disposition"] = f'attachment; filename="{nom}"'
    response["Cache-Control"] = "no-store"
    return response


@require_safe
@role_required_logged(
    *DIRECTION_ROLES,
    object_repr=lambda kw: f"Export des candidatures du poste #{kw.get('poste_pk')}",
)
def export_poste(request, concours_pk: int, poste_pk: int):
    """Candidatures d'un poste retenues par les filtres de la liste, toutes pages (règle 1)."""
    poste = get_object_or_404(
        PosteConcours.objects.select_related("concours"), pk=poste_pk, concours_id=concours_pk
    )
    queryset, flt = filter_candidatures(poste, request.GET)
    total = queryset.count()
    liste = reverse("recruitment:poste_candidatures", args=[concours_pk, poste_pk])
    query = flt.querystring()
    refus = _au_dela_du_plafond(request, total, f"{liste}?{query}" if query else liste)
    if refus is not None:
        return refus
    contenu = xlsx.classeur_poste(poste, queryset)
    log(
        AuditAction.EXPORT,
        obj=poste,
        request=request,
        metadata={
            "vue": "export_candidatures_poste",
            "format": FORMAT,
            "concours_id": poste.concours_id,
            "filtres": {
                "statuts": flt.statuts,
                "verdicts": flt.verdicts,
                "anomalies": flt.anomalies,
                "etats_note": flt.etats_note,
                "tri": flt.tri_param,
                # Jamais le terme lui-même : il peut contenir un nom (règle 9 de KAN-14).
                "recherche_appliquee": bool(flt.search_tokens),
            },
            "nb_lignes": total,
        },
    )
    return _fichier(contenu, xlsx.nom_fichier("poste", poste.pk))


@require_safe
@role_required_logged(
    *DIRECTION_ROLES, object_repr=lambda kw: f"Export des candidatures du concours #{kw.get('pk')}"
)
def export_concours(request, pk: int):
    """Onglet « Synthèse » puis un onglet par poste, sans filtre (règle 2)."""
    concours = get_object_or_404(Concours, pk=pk)
    total = xlsx.candidatures_concours(concours).count()
    refus = _au_dela_du_plafond(
        request, total, reverse("recruitment:concours_detail", args=[concours.pk])
    )
    if refus is not None:
        return refus
    contenu, nb_lignes, nb_postes = xlsx.classeur_concours(concours)
    log(
        AuditAction.EXPORT,
        obj=concours,
        request=request,
        metadata={
            "vue": "export_candidatures_concours",
            "format": FORMAT,
            "nb_lignes": nb_lignes,
            "nb_postes": nb_postes,
        },
    )
    return _fichier(contenu, xlsx.nom_fichier("concours", concours.pk))


# --------------------------------------------------------------------------------------
# Listes officielles et courriers (KAN-49)
# --------------------------------------------------------------------------------------


def _poste(concours_pk: int, poste_pk: int) -> PosteConcours:
    return get_object_or_404(
        PosteConcours.objects.select_related("concours__organisation"),
        pk=poste_pk,
        concours_id=concours_pk,
    )


def _page_listes(request, poste: PosteConcours, form: ConvocationForm | None = None):
    """Page « Listes et courriers » : affiche des noms, consultation journalisée (règle 22)."""
    comptes = listes.compter(poste)
    context = {
        "poste": poste,
        "concours": poste.concours,
        "listes": [{"type": t, "nombre": comptes[code]} for code, t in listes.LISTES.items()],
        "convoques": list(courriers.destinataires(poste, "convocation")),
        "non_retenus": list(courriers.destinataires(poste, "non_retenue")),
        "form": form or ConvocationForm(),
    }
    log_consultation(request, poste, "listes_courriers", concours_id=poste.concours_id)
    return render(request, "exports/listes_courriers.html", context)


def _retour(poste: PosteConcours) -> str:
    return reverse("exports:poste_listes", args=[poste.concours_id, poste.pk])


@require_safe
@role_required_logged(
    *DIRECTION_ROLES, object_repr=lambda kw: f"Listes et courriers du poste #{kw.get('poste_pk')}"
)
def poste_listes(request, concours_pk: int, poste_pk: int):
    return _page_listes(request, _poste(concours_pk, poste_pk))


def _liste(request, concours_pk: int, poste_pk: int, code: str, fmt: str):
    if code not in listes.LISTES:
        raise Http404
    poste = _poste(concours_pk, poste_pk)
    total = listes.decidees(poste, listes.LISTES[code].statuts).count()
    refus = _au_dela_du_plafond(request, total, _retour(poste))
    if refus is not None:
        return refus
    liste = listes.liste_officielle(poste, code)
    if fmt == "pdf":
        contenu = pdf.pdf(
            "liste.html",
            {
                "liste": liste,
                "concours": poste.concours,
                "organisation": poste.concours.organisation,
                "mention": listes.MENTION,
            },
        )
        content_type = pdf.PDF_CONTENT_TYPE
    else:
        with translation.override(pdf.LANGUE_DOCUMENTS):
            contenu = listes.classeur(liste)
        content_type = listes.XLSX_CONTENT_TYPE
    log(
        AuditAction.EXPORT,
        obj=poste,
        request=request,
        object_repr=f"Poste de concours #{poste.pk}",
        metadata={
            "vue": "liste_officielle",
            "liste": code,
            "format": fmt,
            "concours_id": poste.concours_id,
            "poste_id": poste.pk,
            "nb_lignes": len(liste.lignes),
        },
    )
    return _fichier(contenu, listes.nom_fichier_liste(code, poste.pk, fmt), content_type)


_REPR_LISTE = lambda kw: f"Liste officielle du poste #{kw.get('poste_pk')}"  # noqa: E731


@require_safe
@role_required_logged(*DIRECTION_ROLES, object_repr=_REPR_LISTE)
def liste_pdf(request, concours_pk: int, poste_pk: int, code: str):
    return _liste(request, concours_pk, poste_pk, code, "pdf")


@require_safe
@role_required_logged(*DIRECTION_ROLES, object_repr=_REPR_LISTE)
def liste_xlsx(request, concours_pk: int, poste_pk: int, code: str):
    return _liste(request, concours_pk, poste_pk, code, "xlsx")


@require_POST
@role_required_logged(
    *DIRECTION_ROLES, object_repr=lambda kw: f"Courriers du poste #{kw.get('poste_pk')}"
)
def generer_courriers(request, concours_pk: int, poste_pk: int, code: str):
    """Un PDF (``candidature`` = numéro de dossier) ou un ZIP de tous les destinataires."""
    if code not in courriers.COURRIERS:
        raise Http404
    poste = _poste(concours_pk, poste_pk)
    convocation = None
    metadata: dict = {}
    if code == "convocation":
        form = ConvocationForm(request.POST)
        if not form.is_valid():
            return _page_listes(request, poste, form)
        convocation = courriers.Convocation(**form.cleaned_data)
        metadata = {
            "date_oral": convocation.date.isoformat(),
            "heure_oral": convocation.heure.strftime("%H:%M"),
        }
    destinataires = courriers.destinataires(poste, code)
    unitaire = request.POST.get("candidature", "")
    if unitaire:
        if not unitaire.isdigit():
            raise Http404
        candidature = get_object_or_404(destinataires, pk=int(unitaire))
        ((_c, contenu),) = courriers.rendre(poste, code, [candidature], convocation)
        log(
            AuditAction.EXPORT,
            obj=candidature,
            request=request,
            object_repr=f"Candidature #{candidature.pk}",
            metadata={
                "vue": "courrier",
                "courrier": code,
                "format": "pdf",
                "mode": "unitaire",
                "concours_id": poste.concours_id,
                "poste_id": poste.pk,
                "nb_courriers": 1,
                **metadata,
            },
        )
        return _fichier(
            contenu,
            courriers.nom_fichier(code, poste.pk, candidature.pk),
            pdf.PDF_CONTENT_TYPE,
        )
    cibles = list(destinataires)
    if not cibles:
        messages.warning(request, _("Aucun destinataire pour ce courrier."))
        return redirect(_retour(poste))
    plafond = settings.EXPORT_COURRIERS_MAX
    if len(cibles) > plafond:
        messages.warning(
            request,
            _("La génération en lot est limitée à %(max)s courriers (%(n)s destinataires).")
            % {"max": _nombre(plafond), "n": _nombre(len(cibles))},
        )
        return redirect(_retour(poste))
    contenu = courriers.archive(code, courriers.rendre(poste, code, cibles, convocation))
    log(
        AuditAction.EXPORT,
        obj=poste,
        request=request,
        object_repr=f"Poste de concours #{poste.pk}",
        metadata={
            "vue": "courrier",
            "courrier": code,
            "format": "zip",
            "mode": "lot",
            "concours_id": poste.concours_id,
            "poste_id": poste.pk,
            "nb_courriers": len(cibles),
            **metadata,
        },
    )
    return _fichier(contenu, courriers.nom_archive(code, poste.pk), courriers.ZIP_CONTENT_TYPE)
