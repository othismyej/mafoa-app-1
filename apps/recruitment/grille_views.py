"""Éditeur des grilles d'évaluation : modèle du concours et grilles des postes (KAN-47, lot 1).

Contrôle des rôles côté serveur sur chaque page, fragment HTMX et ``POST`` (refus journalisé,
réponse 403 **renvoyée** pour survivre à ``ATOMIC_REQUESTS``). Toutes les écritures passent par
``apps.evaluation.grilles`` ; les actions de mise en forme du formulaire (ajouter un critère,
un niveau, réordonner…) n’écrivent rien : elles réaffichent le formulaire (sans JavaScript).
"""

from __future__ import annotations

from django.contrib import messages
from django.db.models import Count
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.cache import add_never_cache_headers
from django.utils.translation import gettext as _
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from django.views.defaults import page_not_found

from apps.accounts.permissions import DIRECTION_ROLES
from apps.audit.services import log_access_denied, role_required_logged
from apps.evaluation import grille_conformite as conformite
from apps.evaluation import grilles as service
from apps.evaluation.grilles import ConfirmationRequise, CritereSaisi, GrilleError
from apps.evaluation.models import GrilleEvaluation, SourceAttendue

from .models import Concours, PosteConcours

G = GrilleEvaluation.Statut
#: Bornes de lecture du formulaire (au-delà, la saisie est tronquée à la lecture et la
#: validation signale le dépassement du nombre de critères).
CRITERES_LUS_MAX = 30
NIVEAUX_LUS_MAX = 10


def _repr_concours(kwargs) -> str:
    return f"Concours #{kwargs.get('concours_pk')}"


direction = role_required_logged(*DIRECTION_ROLES, object_repr=_repr_concours)


# --------------------------------------------------------------------------------------
# Lecture et mise en forme du formulaire
# --------------------------------------------------------------------------------------


def _entier(valeur, defaut: int, borne: int) -> int:
    try:
        n = int(valeur)
    except (TypeError, ValueError):
        return defaut
    return max(0, min(n, borne))


def _revision(data) -> int | None:
    try:
        return int(data.get("revision", ""))
    except (TypeError, ValueError):
        return None


def lire_criteres(data) -> list[CritereSaisi]:
    """Critères saisis dans l'éditeur (``criteres-<i>-<champ>``, ``criteres-<i>-niveau-<k>-…``)."""
    out = []
    for i in range(_entier(data.get("nb_criteres"), 0, CRITERES_LUS_MAX + 1)):
        p = f"criteres-{i}-"
        nb = _entier(data.get(p + "nb_niveaux"), 0, NIVEAUX_LUS_MAX)
        out.append(
            CritereSaisi(
                code=data.get(p + "code", ""),
                libelle=data.get(p + "libelle", ""),
                description=data.get(p + "description", ""),
                ponderation=data.get(p + "ponderation", ""),
                bareme_max=data.get(p + "bareme_max", ""),
                echelle=[
                    {
                        "libelle": data.get(f"{p}niveau-{k}-libelle", ""),
                        "descripteur": data.get(f"{p}niveau-{k}-descripteur", ""),
                    }
                    for k in range(nb)
                ],
                consignes_ia=data.get(p + "consignes_ia", ""),
                sources=data.getlist(p + "sources"),
            )
        )
    return out


def manipuler(saisis: list[CritereSaisi], action: str) -> str | None:
    """Applique une action de mise en forme (aucune écriture). Renvoie un message éventuel."""
    if action == "ajouter_critere":
        if len(saisis) >= service.criteres_max():
            return _("Une grille compte au plus %(max)d critères.") % {
                "max": service.criteres_max()
            }
        saisis.append(CritereSaisi.vide())
        return None
    nom, _sep, index = action.rpartition("-")
    try:
        i = int(index)
    except ValueError:
        return None
    if not 0 <= i < len(saisis):
        return None
    if nom == "supprimer":
        saisis.pop(i)
    elif nom == "monter" and i > 0:
        saisis[i - 1], saisis[i] = saisis[i], saisis[i - 1]
    elif nom == "descendre" and i < len(saisis) - 1:
        saisis[i + 1], saisis[i] = saisis[i], saisis[i + 1]
    elif nom == "ajouter_niveau":
        if len(saisis[i].echelle) >= service.NIVEAUX_MAX:
            return _("L’échelle compte au plus %(max)d niveaux.") % {"max": service.NIVEAUX_MAX}
        saisis[i].echelle.append({"libelle": "", "descripteur": ""})
    elif nom == "retirer_niveau":
        if len(saisis[i].echelle) <= service.NIVEAUX_MIN:
            return _("L’échelle compte au moins %(min)d niveaux.") % {"min": service.NIVEAUX_MIN}
        saisis[i].echelle.pop()
    return None


def _somme(saisis) -> dict:
    total = service.somme_ponderations(s.ponderation for s in saisis)
    return {
        "somme": service.format_nombre(total),
        "somme_ok": total == service.PONDERATION_TOTALE,
    }


def _criteres_affiches(saisis, erreurs: dict | None = None) -> list[dict]:
    erreurs = erreurs or {}
    sources = dict(SourceAttendue.choices)
    return [
        {
            "i": i,
            "s": s,
            "e": erreurs.get(i, {}),
            "niveaux": list(enumerate(s.echelle)),
            "niveau_max": max(len(s.echelle) - 1, 0),
            "sources_libelles": [str(sources.get(x, x)) for x in s.sources],
            # Avertissements rappelés en permanence (règle 10) : ancienneté de diplôme, ancrage
            # local ou régional.
            "avertissements": [
                conformite.message_avertissement(code)
                for code in conformite.avertissements_critere(
                    {
                        "libelle": s.libelle,
                        "description": s.description,
                        "consignes_ia": s.consignes_ia,
                        "echelle": s.echelle,
                    }
                )
            ],
        }
        for i, s in enumerate(saisis)
    ]


def _contexte(
    request,
    *,
    concours: Concours,
    poste: PosteConcours | None,
    grille: GrilleEvaluation | None,
    saisis: list[CritereSaisi] | None = None,
    erreur: GrilleError | None = None,
    confirmation: ConfirmationRequise | None = None,
    message: str | None = None,
    revision: int | None = None,
) -> dict:
    termine = service.concours_termine(concours)
    modele = service.modele_du_concours(concours)
    if saisis is None:
        saisis = (
            [CritereSaisi.depuis(c) for c in grille.criteres.order_by("ordre", "id")]
            if grille
            else []
        )
    # Sans grille : seul le modèle peut être créé depuis l'éditeur.
    editable = service.est_modifiable(grille) if grille else (poste is None and not termine)
    ctx = {
        "concours": concours,
        "poste": poste,
        "grille": grille,
        "modele": modele,
        "termine": termine,
        "editable": editable,
        "figee": bool(grille and service.est_figee(grille)),
        "criteres": _criteres_affiches(saisis, erreur.erreurs if erreur else None),
        "nb_criteres": len(saisis),
        "criteres_max": service.criteres_max(),
        "niveaux_min": service.NIVEAUX_MIN,
        "niveaux_max": service.NIVEAUX_MAX,
        "sources_choix": SourceAttendue.choices,
        "erreur": erreur,
        "confirmation": confirmation,
        "message_forme": message,
        "revision": revision if revision is not None else (grille.revision if grille else ""),
        **_somme(saisis),
    }
    if poste is not None:
        versions = list(
            poste.grilles.select_related("cree_par", "activee_par")
            .annotate(nb_scores=Count("scores"))
            .order_by("-version")
        )
        ctx["versions"] = versions
        ctx["brouillon"] = next((v for v in versions if v.statut == G.BROUILLON), None)
        ctx["active"] = next((v for v in versions if v.statut == G.ACTIVE), None)
        ctx["signal_modele"] = (
            service.modele_modifie_depuis_copie(grille, modele) if grille else None
        )
        ctx["enregistrer_url"] = (
            reverse("recruitment:grille_poste_enregistrer", args=[concours.pk, poste.pk, grille.pk])
            if grille
            else ""
        )
    else:
        ctx["enregistrer_url"] = reverse(
            "recruitment:grille_modele_enregistrer", args=[concours.pk]
        )
        ctx["copies"] = (
            GrilleEvaluation.objects.filter(modele_source=modele).exclude(statut=G.ARCHIVEE).count()
            if modele
            else 0
        )
    return ctx


def _page(request, ctx: dict, status: int = 200):
    response = render(request, "evaluation/grille_editeur.html", ctx, status=status)
    add_never_cache_headers(response)
    return response


def _concours(concours_pk: int) -> Concours:
    return get_object_or_404(Concours.objects.select_related("organisation"), pk=concours_pk)


def _poste(concours_pk: int, poste_pk: int) -> PosteConcours:
    return get_object_or_404(
        PosteConcours.objects.select_related("concours__organisation"),
        pk=poste_pk,
        concours_id=concours_pk,
    )


def _grille_du_poste(request, poste: PosteConcours, grille_pk: int):
    """Version de la grille du poste de l'URL ; un identifiant d'un autre poste est un envoi
    forgé : 404 et trace. Renvoie ``(grille, None)`` ou ``(None, réponse)``."""
    grille = (
        GrilleEvaluation.objects.select_related("concours", "poste_concours__concours")
        .filter(pk=grille_pk)
        .first()
    )
    if grille is None:
        return None, page_not_found(request, Http404())
    if grille.poste_concours_id != poste.pk:
        log_access_denied(
            request,
            object_repr=f"Poste #{poste.pk}",
            refus="grille_hors_poste",
            concours_id=poste.concours_id,
            poste_id=poste.pk,
            grille_id=grille_pk,
        )
        return None, page_not_found(request, Http404())
    return grille, None


# --------------------------------------------------------------------------------------
# Modèle du concours
# --------------------------------------------------------------------------------------


@require_GET
@direction
def grille_modele(request, concours_pk: int):
    concours = _concours(concours_pk)
    modele = service.modele_du_concours(concours)
    return _page(request, _contexte(request, concours=concours, poste=None, grille=modele))


@require_POST
@direction
def grille_modele_enregistrer(request, concours_pk: int):
    concours = _concours(concours_pk)
    modele = service.modele_du_concours(concours)
    saisis = lire_criteres(request.POST)
    action = request.POST.get("action", "enregistrer")
    revision = _revision(request.POST)
    base = {"concours": concours, "poste": None, "grille": modele, "revision": revision}
    if action != "enregistrer":
        if service.concours_termine(concours):
            return _page(
                request,
                _contexte(request, **base, erreur=service.refus_concours_termine()),
                409,
            )
        message = manipuler(saisis, action)
        return _page(request, _contexte(request, **base, saisis=saisis, message=message))
    confirmer = request.POST.get("confirmer_avertissements") == "1"
    try:
        if modele is None and revision is None:
            grille = service.creer_modele(
                concours, request.user, saisis, confirmer_avertissements=confirmer, request=request
            )
        elif modele is None:
            raise service.conflit()
        else:
            grille = service.enregistrer(
                modele.pk,
                request.user,
                saisis,
                revision=revision,
                confirmer_avertissements=confirmer,
                request=request,
            )
    except ConfirmationRequise as exc:
        return _page(request, _contexte(request, **base, saisis=saisis, confirmation=exc))
    except GrilleError as exc:
        if exc.code != "invalide":
            # Grille rechargée dans son état courant (concurrence, concours terminé).
            saisis = None
            base["grille"] = service.modele_du_concours(concours)
            base["revision"] = None
        return _page(request, _contexte(request, **base, saisis=saisis, erreur=exc), exc.status)
    messages.success(
        request,
        _("Modèle enregistré (version %(v)d). Somme des pondérations : %(s)s / 100.")
        % {"v": grille.version, "s": _somme(saisis)["somme"]},
    )
    return redirect("recruitment:grille_modele", concours.pk)


@require_POST
@direction
def grille_somme(request, concours_pk: int):
    """Indicateur « Somme des pondérations : X / 100 » (fragment HTMX, aucune écriture)."""
    _concours(concours_pk)
    response = render(request, "evaluation/_grille_somme.html", _somme(lire_criteres(request.POST)))
    add_never_cache_headers(response)
    return response


# --------------------------------------------------------------------------------------
# Initialisation en lot (règle 15)
# --------------------------------------------------------------------------------------


@require_http_methods(["GET", "POST"])
@direction
def grilles_initialiser(request, concours_pk: int):
    """Récapitulatif (``GET`` ou ``POST`` sans confirmation : aucune écriture), puis
    initialisation des postes annoncés (``POST`` avec ``confirmer=1``)."""
    concours = _concours(concours_pk)
    modele = service.modele_du_concours(concours)
    postes = list(service.postes_sans_grille(concours))
    ctx = {
        "concours": concours,
        "modele": modele,
        "postes": postes,
        "termine": service.concours_termine(concours),
    }
    if request.method == "POST" and request.POST.get("confirmer") == "1":
        try:
            rapport = service.initialiser_en_lot(
                concours,
                request.user,
                postes_ids=[i for i in request.POST.getlist("postes") if i.isdigit()],
                request=request,
            )
        except GrilleError as exc:
            ctx["erreur"] = exc
            return render(request, "evaluation/grilles_initialiser.html", ctx, status=exc.status)
        messages.success(
            request,
            _("%(n)d grille(s) initialisée(s) en brouillon depuis le modèle (version %(v)d).")
            % {"n": len(rapport.grilles), "v": modele.version},
        )
        return redirect("recruitment:concours_detail", concours.pk)
    return render(request, "evaluation/grilles_initialiser.html", ctx)


# --------------------------------------------------------------------------------------
# Grille d'un poste
# --------------------------------------------------------------------------------------


@require_GET
@direction
def grille_poste(request, concours_pk: int, poste_pk: int):
    poste = _poste(concours_pk, poste_pk)
    grilles = poste.grilles.all()
    grille = None
    version = request.GET.get("version", "")
    if version.isdigit():
        grille = grilles.filter(version=int(version)).first()
        if grille is None:
            raise Http404
    else:
        grille = (
            grilles.filter(statut=G.BROUILLON).first()
            or grilles.filter(statut=G.ACTIVE).first()
            or grilles.order_by("-version").first()
        )
    return _page(request, _contexte(request, concours=poste.concours, poste=poste, grille=grille))


@require_POST
@direction
def grille_poste_initialiser(request, concours_pk: int, poste_pk: int):
    poste = _poste(concours_pk, poste_pk)
    mode = request.POST.get("mode", "")
    try:
        grille = service.initialiser_poste(poste, request.user, mode=mode, request=request)
    except GrilleError as exc:
        return _page(
            request,
            _contexte(request, concours=poste.concours, poste=poste, grille=None, erreur=exc),
            exc.status,
        )
    if grille.modele_source_id:
        messages.success(
            request,
            _("Grille initialisée depuis le modèle du concours (version %(v)d) : brouillon v1.")
            % {"v": grille.version_modele},
        )
    else:
        messages.success(request, _("Grille vide créée : brouillon v1."))
    return redirect("recruitment:grille_poste", concours_pk, poste_pk)


@require_POST
@direction
def grille_poste_nouvelle_version(request, concours_pk: int, poste_pk: int):
    poste = _poste(concours_pk, poste_pk)
    source = request.POST.get("source", "")
    try:
        grille, creee = service.nouvelle_version(
            poste, request.user, source=source, request=request
        )
    except GrilleError as exc:
        return _page(
            request,
            _contexte(request, concours=poste.concours, poste=poste, grille=None, erreur=exc),
            exc.status,
        )
    if creee:
        messages.success(
            request, _("Nouvelle version créée : brouillon v%(v)d.") % {"v": grille.version}
        )
    else:
        messages.info(
            request,
            _("Un brouillon existe déjà (version %(v)d) : il a été ouvert.")
            % {"v": grille.version},
        )
    url = reverse("recruitment:grille_poste", args=[concours_pk, poste_pk])
    return redirect(f"{url}?version={grille.version}")


@require_POST
@direction
def grille_poste_enregistrer(request, concours_pk: int, poste_pk: int, grille_pk: int):
    poste = _poste(concours_pk, poste_pk)
    grille, refus = _grille_du_poste(request, poste, grille_pk)
    if refus is not None:
        return refus
    saisis = lire_criteres(request.POST)
    action = request.POST.get("action", "enregistrer")
    revision = _revision(request.POST)
    base = {"concours": poste.concours, "poste": poste, "grille": grille, "revision": revision}
    if action != "enregistrer":
        if not service.est_modifiable(grille):
            return _page(request, _contexte(request, **base), 409)
        message = manipuler(saisis, action)
        return _page(request, _contexte(request, **base, saisis=saisis, message=message))
    try:
        grille = service.enregistrer(
            grille.pk,
            request.user,
            saisis,
            revision=revision,
            confirmer_avertissements=request.POST.get("confirmer_avertissements") == "1",
            request=request,
        )
    except ConfirmationRequise as exc:
        return _page(request, _contexte(request, **base, saisis=saisis, confirmation=exc))
    except GrilleError as exc:
        if exc.code != "invalide":
            saisis = None
            base["revision"] = None
        return _page(request, _contexte(request, **base, saisis=saisis, erreur=exc), exc.status)
    somme = _somme(saisis)
    if somme["somme_ok"]:
        messages.success(request, _("Grille enregistrée. Somme des pondérations : 100 / 100."))
    else:
        messages.warning(
            request,
            _(
                "Grille enregistrée. Somme des pondérations : %(s)s / 100 : la grille ne pourra "
                "être activée qu’à 100."
            )
            % {"s": somme["somme"]},
        )
    url = reverse("recruitment:grille_poste", args=[concours_pk, poste_pk])
    return redirect(f"{url}?version={grille.version}")


@require_POST
@direction
def grille_poste_activer(request, concours_pk: int, poste_pk: int, grille_pk: int):
    poste = _poste(concours_pk, poste_pk)
    grille, refus = _grille_du_poste(request, poste, grille_pk)
    if refus is not None:
        return refus
    base = {"concours": poste.concours, "poste": poste, "grille": grille}
    try:
        grille = service.activer(
            grille.pk,
            request.user,
            revision=_revision(request.POST),
            confirmer=request.POST.get("confirmer") == "1",
            request=request,
        )
    except ConfirmationRequise as exc:
        return _page(request, _contexte(request, **base, confirmation=exc))
    except GrilleError as exc:
        return _page(request, _contexte(request, **base, erreur=exc), exc.status)
    messages.success(request, _("Version %(v)d activée.") % {"v": grille.version})
    url = reverse("recruitment:grille_poste", args=[concours_pk, poste_pk])
    return redirect(f"{url}?version={grille.version}")
