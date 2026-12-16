"""Grilles d'évaluation par poste de concours (KAN-47, lot 1 — sans IA).

Seule couche d'écriture des grilles et de leurs critères (l'admin Django est en lecture seule) :

- **modèle du concours** : créé, puis modifié à tout moment ; chaque enregistrement incrémente sa
  version (règle 13) ;
- **grille d'un poste** : versions ``brouillon`` → ``active`` → ``archivee`` (règle 17), copiées
  du modèle (règles 14 et 15) ou d'une version précédente (règle 20) ; une version est figée dès
  qu'un score la référence (règle 19) ;
- contrôles déterministes des critères (règles 6 à 11), concurrence d'édition (règle 21),
  concours terminé en lecture seule (règle 22), journal d'audit complet (avant / après).

Aucune fonction de ce module n'appelle l'IA ni ne touche une candidature.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.db import transaction
from django.db.models import Count, Max
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import ngettext

from apps.adequation.confidentialite import normaliser
from apps.audit.models import AuditAction
from apps.audit.services import log
from apps.recruitment.models import Concours, PosteConcours

from . import grille_conformite as conformite
from .models import ECHELLE_PAR_DEFAUT, Critere, GrilleEvaluation, SourceAttendue

G = GrilleEvaluation.Statut

LIBELLE_MIN, LIBELLE_MAX = 3, 150
DESCRIPTION_MAX = 1000
CONSIGNES_MAX = 2000
NIVEAUX_MIN, NIVEAUX_MAX = 2, 6
NIVEAU_LIBELLE_MAX, NIVEAU_DESCRIPTEUR_MAX = 60, 300
BAREME_MIN, BAREME_MAX = Decimal("1"), Decimal("100")
BAREME_DEFAUT = Decimal("20")
PONDERATION_MAX = Decimal("100")
PONDERATION_TOTALE = Decimal("100")
SOURCES = tuple(SourceAttendue.values)
_CODE = re.compile(r"^k([1-9]\d{0,3})$")
_CENTIEME = Decimal("0.01")


def criteres_max() -> int:
    return int(getattr(settings, "GRILLE_CRITERES_MAX", 10))


# --------------------------------------------------------------------------------------
# Erreurs et confirmations
# --------------------------------------------------------------------------------------


class GrilleError(Exception):
    """Écriture refusée : rien n'est enregistré.

    ``erreurs`` : erreurs par critère ``{index: {champ: message}}`` ; ``erreurs_grille`` :
    erreurs de la grille (nombre de critères, somme des pondérations…).
    """

    def __init__(
        self,
        message: str,
        code: str,
        *,
        status: int = 400,
        erreurs: dict[int, dict[str, str]] | None = None,
        erreurs_grille: list[str] | None = None,
    ):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status
        self.erreurs = erreurs or {}
        self.erreurs_grille = erreurs_grille or []


class ConfirmationRequise(Exception):
    """Écriture possible après une confirmation explicite (règles 10 et 18)."""

    def __init__(self, code: str, message: str, **data):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data


def refus_concours_termine() -> GrilleError:
    return GrilleError(
        _("Le concours est terminé : les grilles sont en lecture seule."),
        "concours_termine",
        status=409,
    )


def conflit() -> GrilleError:
    return GrilleError(
        _("La grille a été modifiée par un autre utilisateur : rechargez-la."),
        "concurrence",
        status=409,
    )


def concours_termine(concours: Concours) -> bool:
    return concours.statut == Concours.Statut.TERMINE


# --------------------------------------------------------------------------------------
# Saisie et validation des critères (règles 6 à 11)
# --------------------------------------------------------------------------------------


@dataclass
class CritereSaisi:
    """Critère tel que saisi dans l'éditeur (chaînes brutes)."""

    code: str = ""
    libelle: str = ""
    description: str = ""
    ponderation: str = ""
    bareme_max: str = "20"
    echelle: list[dict] = field(default_factory=list)  # [{libelle, descripteur}]
    consignes_ia: str = ""
    sources: list[str] = field(default_factory=list)

    @classmethod
    def vide(cls) -> CritereSaisi:
        return cls(
            echelle=[{"libelle": lib, "descripteur": desc} for lib, desc in ECHELLE_PAR_DEFAUT]
        )

    @classmethod
    def depuis(cls, critere: Critere) -> CritereSaisi:
        return cls(
            code=critere.code,
            libelle=critere.libelle,
            description=critere.description,
            ponderation=format_nombre(critere.ponderation),
            bareme_max=format_nombre(critere.bareme_max),
            echelle=[
                {"libelle": str(n.get("libelle", "")), "descripteur": str(n.get("descripteur", ""))}
                for n in (critere.echelle or [])
                if isinstance(n, dict)
            ],
            consignes_ia=critere.consignes_ia,
            sources=[s for s in (critere.sources_attendues or []) if isinstance(s, str)],
        )


def format_nombre(valeur) -> str:
    """« 90 », « 92,5 », « 33,33 » : sans zéros inutiles, virgule décimale."""
    if valeur is None:
        return ""
    d = Decimal(valeur)
    if d == d.to_integral_value():
        return str(int(d))
    return format(d.normalize(), "f").replace(".", ",")


def lire_decimal(texte) -> Decimal | None:
    """Nombre saisi (« 30 », « 30,5 », « 30.50 ») ou ``None`` s'il est invalide."""
    texte = str(texte or "").strip().replace(" ", "").replace(",", ".")
    if not texte:
        return None
    try:
        d = Decimal(texte)
    except InvalidOperation:
        return None
    return d if d.is_finite() else None


def somme_ponderations(valeurs: Iterable) -> Decimal:
    total = Decimal("0")
    for v in valeurs:
        d = v if isinstance(v, Decimal) else lire_decimal(v)
        if d is not None and d > 0:
            total += d
    return total


def _deux_decimales(d: Decimal) -> bool:
    return d == d.quantize(_CENTIEME)


@dataclass
class Validation:
    criteres: list[dict]
    erreurs: dict[int, dict[str, str]]
    erreurs_grille: list[str]
    #: Index des critères refusés pour une catégorie discriminante, et leurs catégories.
    categories: dict[int, list[str]]
    #: Avertissements à confirmer par critère (règle 10) : ``{index: [code]}`` avec les codes
    #: ``annee_diplome`` et ``ancrage_local``.
    avertissements: dict[int, list[str]]

    @property
    def annee_diplome(self) -> list[int]:
        return [i for i, codes in self.avertissements.items() if "annee_diplome" in codes]

    @property
    def valide(self) -> bool:
        return not self.erreurs and not self.erreurs_grille


def valider(saisis: Sequence[CritereSaisi]) -> Validation:
    """Contrôle déterministe des critères saisis. Ne contrôle pas la somme des pondérations
    (un brouillon peut être incomplet, règle 8) : voir :func:`erreurs_activation`."""
    erreurs: dict[int, dict[str, str]] = {}
    erreurs_grille: list[str] = []
    categories: dict[int, list[str]] = {}
    avertissements: dict[int, list[str]] = {}
    propres: list[dict] = []
    vus: dict[str, int] = {}
    if len(saisis) > criteres_max():
        erreurs_grille.append(
            _("Une grille compte au plus %(max)d critères (%(n)d saisis).")
            % {"max": criteres_max(), "n": len(saisis)}
        )
    for i, s in enumerate(saisis):
        e: dict[str, str] = {}
        libelle = (s.libelle or "").strip()
        if not LIBELLE_MIN <= len(libelle) <= LIBELLE_MAX:
            e["libelle"] = _("Le libellé est obligatoire (%(min)d à %(max)d caractères).") % {
                "min": LIBELLE_MIN,
                "max": LIBELLE_MAX,
            }
        else:
            cle = normaliser(libelle)
            if cle in vus:
                e["libelle"] = _("Ce libellé est déjà utilisé par le critère n° %(n)d.") % {
                    "n": vus[cle] + 1
                }
            else:
                vus[cle] = i
        description = (s.description or "").strip()
        if len(description) > DESCRIPTION_MAX:
            e["description"] = _("La description ne peut pas dépasser %(max)d caractères.") % {
                "max": DESCRIPTION_MAX
            }
        consignes = (s.consignes_ia or "").strip()
        if len(consignes) > CONSIGNES_MAX:
            e["consignes_ia"] = _("Les consignes ne peuvent pas dépasser %(max)d caractères.") % {
                "max": CONSIGNES_MAX
            }
        ponderation = lire_decimal(s.ponderation)
        if ponderation is None or ponderation <= 0 or ponderation > PONDERATION_MAX:
            e["ponderation"] = _("La pondération est un nombre supérieur à 0 et au plus 100.")
        elif not _deux_decimales(ponderation):
            e["ponderation"] = _("La pondération compte au plus 2 décimales.")
        bareme = lire_decimal(s.bareme_max)
        if bareme is None or not BAREME_MIN <= bareme <= BAREME_MAX:
            e["bareme_max"] = _("Le barème maximal est un nombre de 1 à 100.")
        elif not _deux_decimales(bareme):
            e["bareme_max"] = _("Le barème maximal compte au plus 2 décimales.")
        echelle = []
        if not NIVEAUX_MIN <= len(s.echelle) <= NIVEAUX_MAX:
            e["echelle"] = _("L’échelle compte de %(min)d à %(max)d niveaux.") % {
                "min": NIVEAUX_MIN,
                "max": NIVEAUX_MAX,
            }
        for k, niveau in enumerate(s.echelle):
            lib = str(niveau.get("libelle", "")).strip()
            desc = str(niveau.get("descripteur", "")).strip()
            if not lib or len(lib) > NIVEAU_LIBELLE_MAX:
                e.setdefault(
                    "echelle",
                    _("Chaque niveau a un libellé (au plus %(max)d caractères).")
                    % {"max": NIVEAU_LIBELLE_MAX},
                )
            if len(desc) > NIVEAU_DESCRIPTEUR_MAX:
                e.setdefault(
                    "echelle",
                    _("Un descripteur de niveau compte au plus %(max)d caractères.")
                    % {"max": NIVEAU_DESCRIPTEUR_MAX},
                )
            echelle.append({"niveau": k, "libelle": lib, "descripteur": desc})
        sources = list(dict.fromkeys(s.sources))
        if not sources:
            e["sources"] = _("Choisissez au moins une source attendue.")
        elif any(src not in SOURCES for src in sources):
            e["sources"] = _("Source non autorisée : choisissez parmi la liste proposée.")
        propre = {
            "code": (s.code or "").strip(),
            "libelle": libelle,
            "description": description,
            "ponderation": ponderation,
            "bareme_max": bareme,
            "echelle": echelle,
            "consignes_ia": consignes,
            "sources_attendues": [src for src in SOURCES if src in sources],
        }
        cats = conformite.categories_critere(propre)
        if cats:
            categories[i] = cats
            e["conformite"] = conformite.message_refus(cats)
        elif codes := conformite.avertissements_critere(propre):
            avertissements[i] = codes
        if e:
            erreurs[i] = e
        propres.append(propre)
    return Validation(propres, erreurs, erreurs_grille, categories, avertissements)


def erreurs_activation(criteres: Sequence[dict]) -> list[str]:
    """Conditions d'activation de la grille (règle 8) : 1 à N critères, somme = 100."""
    out = []
    if not criteres:
        out.append(_("Ajoutez au moins un critère avant d’activer la grille."))
    elif len(criteres) > criteres_max():
        out.append(
            _("Une grille compte au plus %(max)d critères (%(n)d saisis).")
            % {"max": criteres_max(), "n": len(criteres)}
        )
    total = somme_ponderations(c["ponderation"] for c in criteres)
    if total != PONDERATION_TOTALE:
        out.append(
            _(
                "Somme des pondérations : %(somme)s / 100. La somme doit valoir exactement 100 "
                "pour activer la grille."
            )
            % {"somme": format_nombre(total)}
        )
    return out


# --------------------------------------------------------------------------------------
# Sérialisation (journal) et écriture des critères
# --------------------------------------------------------------------------------------


def _critere_dict(c: Critere) -> dict:
    return {
        "code": c.code,
        "libelle": c.libelle,
        "description": c.description,
        "ponderation": format(c.ponderation, "f"),
        "bareme_max": format(c.bareme_max, "f"),
        "echelle": c.echelle,
        "sources_attendues": c.sources_attendues,
        "consignes_ia": c.consignes_ia,
        "ordre": c.ordre,
    }


def serialiser(grille: GrilleEvaluation) -> dict:
    """Photographie de la grille pour le journal (avant / après)."""
    return {
        "id": grille.pk,
        "statut": grille.statut,
        "version": grille.version,
        "revision": grille.revision,
        "concours_id": grille.concours_id,
        "poste_id": grille.poste_concours_id,
        "modele_source_id": grille.modele_source_id,
        "version_modele": grille.version_modele,
        "figee_le": grille.figee_le.isoformat() if grille.figee_le else None,
        "criteres": [_critere_dict(c) for c in grille.criteres.order_by("ordre", "id")],
    }


def _metadata(grille: GrilleEvaluation, operation: str, **extra) -> dict:
    data = {
        "operation": operation,
        "concours_id": grille.concours_id,
        "poste_id": grille.poste_concours_id,
        "grille_id": grille.pk,
        "version": grille.version,
        "statut": grille.statut,
    }
    data.update({k: v for k, v in extra.items() if v is not None})
    return data


def _repr(grille: GrilleEvaluation) -> str:
    if grille.est_modele:
        return f"Modèle de grille #{grille.pk} (Concours #{grille.concours_id})"
    return f"Grille #{grille.pk} v{grille.version} (Poste #{grille.poste_concours_id})"


def _ecrire_criteres(grille: GrilleEvaluation, criteres: Sequence[dict]) -> None:
    """Remplace les critères d'une grille **modifiable** (aucun score ne la référence) :
    mise à jour par code, création des nouveaux (code suivant), retrait des absents."""
    existants = {c.code: c for c in grille.criteres.all()}
    numeros = [int(m.group(1)) for code in existants if (m := _CODE.match(code))]
    numeros += [int(m.group(1)) for c in criteres if (m := _CODE.match(c.get("code") or ""))]
    suivant = max(numeros, default=0) + 1
    gardes: set[str] = set()
    for ordre, data in enumerate(criteres, start=1):
        code = data.get("code") or ""
        if not _CODE.match(code) or code in gardes:
            code = f"k{suivant}"
            suivant += 1
        gardes.add(code)
        valeurs = {
            "libelle": data["libelle"],
            "description": data["description"],
            "ponderation": data["ponderation"],
            "bareme_max": data["bareme_max"],
            "echelle": data["echelle"],
            "sources_attendues": data["sources_attendues"],
            "consignes_ia": data["consignes_ia"],
            "ordre": ordre,
        }
        if code in existants:
            critere = existants[code]
            for k, v in valeurs.items():
                setattr(critere, k, v)
            critere.save()
        else:
            Critere.objects.create(grille=grille, code=code, **valeurs)
    retires = [c.pk for code, c in existants.items() if code not in gardes]
    if retires:
        Critere.objects.filter(pk__in=retires).delete()


def _copier_criteres(source: GrilleEvaluation, cible: GrilleEvaluation) -> None:
    Critere.objects.bulk_create(
        [
            Critere(
                grille=cible,
                code=c.code,
                libelle=c.libelle,
                description=c.description,
                ponderation=c.ponderation,
                bareme_max=c.bareme_max,
                echelle=c.echelle,
                sources_attendues=c.sources_attendues,
                consignes_ia=c.consignes_ia,
                ordre=c.ordre,
            )
            for c in source.criteres.order_by("ordre", "id")
        ]
    )


def _valider_ou_refuser(
    saisis: Sequence[CritereSaisi],
    *,
    acteur,
    request,
    contexte: dict,
    object_repr: str,
    confirmer_avertissements: bool,
    exiger_activable: bool = False,
) -> Validation:
    v = valider(saisis)
    if v.categories:
        journaliser_non_conformite(
            v, acteur=acteur, request=request, contexte=contexte, object_repr=object_repr
        )
    erreurs_grille = list(v.erreurs_grille)
    if exiger_activable:
        # Version active modifiée en place : elle doit rester activable (règle 8).
        erreurs_grille += [e for e in erreurs_activation(v.criteres) if e not in erreurs_grille]
    if v.erreurs or erreurs_grille:
        raise GrilleError(
            _("La grille n’a pas été enregistrée : corrigez les champs signalés."),
            "invalide",
            erreurs=v.erreurs,
            erreurs_grille=erreurs_grille,
        )
    if v.avertissements and not confirmer_avertissements:
        raise confirmation_avertissements(v)
    return v


def journaliser_non_conformite(v: Validation, *, acteur, request, contexte, object_repr):
    """Refus journalisé avec la **catégorie seule**, jamais le texte saisi (règle 9)."""
    log(
        AuditAction.UPDATE,
        actor=acteur,
        request=request,
        object_repr=object_repr,
        metadata={
            **contexte,
            "refus": "critere_non_autorise",
            "categories": sorted({c for cats in v.categories.values() for c in cats}),
            "conformite_version": conformite.CONFORMITE_VERSION,
        },
    )


def _codes_avertissement(v: Validation) -> list[str]:
    return [
        c
        for c in ("annee_diplome", "ancrage_local")
        if any(c in codes for codes in v.avertissements.values())
    ]


def confirmation_avertissements(v: Validation, **data) -> ConfirmationRequise:
    codes = _codes_avertissement(v)
    return ConfirmationRequise(
        "avertissements",
        " ".join(conformite.message_avertissement(c) for c in codes),
        avertissements=codes,
        messages=[conformite.message_avertissement(c) for c in codes],
        criteres=sorted(v.avertissements),
        **data,
    )


def _avertissements_metadata(v: Validation, grille: GrilleEvaluation | None = None) -> dict:
    """Avertissements confirmés, par code de critère (codes de la grille enregistrée : les
    critères sont écrits dans l'ordre de la saisie)."""
    if not v.avertissements:
        return {}
    if grille is not None:
        codes_grille = list(grille.criteres.order_by("ordre", "id").values_list("code", flat=True))
        for i, code in enumerate(codes_grille):
            if i < len(v.criteres):
                v.criteres[i]["code"] = code
    data = {
        "avertissements_confirmes": {
            code: [
                v.criteres[i]["code"] or f"#{i + 1}"
                for i, codes in sorted(v.avertissements.items())
                if code in codes
            ]
            for code in _codes_avertissement(v)
        },
        "conformite_version": conformite.CONFORMITE_VERSION,
    }
    if v.annee_diplome:
        data["annee_diplome_confirmee"] = True
        data["criteres_annee_diplome"] = data["avertissements_confirmes"]["annee_diplome"]
    return data


def _verrouiller_grille(grille_id: int) -> GrilleEvaluation:
    return (
        GrilleEvaluation.objects.select_for_update(of=("self",))
        .select_related("concours", "poste_concours__concours")
        .get(pk=grille_id)
    )


def _concours_de(grille: GrilleEvaluation) -> Concours:
    if grille.poste_concours_id:
        return grille.poste_concours.concours
    return grille.concours


def est_figee(grille: GrilleEvaluation) -> bool:
    """Version figée (règle 19) : ``figee_le`` renseigné ou un score la référence."""
    if grille.est_modele:
        return False
    return grille.figee_le is not None or grille.scores.exists()


def est_modifiable(grille: GrilleEvaluation) -> bool:
    if concours_termine(_concours_de(grille)):
        return False
    if grille.est_modele:
        return True
    return grille.statut in (G.BROUILLON, G.ACTIVE) and not est_figee(grille)


# --------------------------------------------------------------------------------------
# Modèle du concours (règle 13)
# --------------------------------------------------------------------------------------


def creer_modele(
    concours: Concours,
    acteur,
    saisis: Sequence[CritereSaisi],
    *,
    confirmer_avertissements: bool = False,
    request=None,
) -> GrilleEvaluation:
    """Crée le modèle de grille du concours (version 1). Refusé s'il existe déjà."""
    if concours_termine(concours):
        raise refus_concours_termine()
    contexte = {"operation": "creation_modele", "concours_id": concours.pk}
    v = _valider_ou_refuser(
        saisis,
        acteur=acteur,
        request=request,
        contexte=contexte,
        object_repr=f"Concours #{concours.pk}",
        confirmer_avertissements=confirmer_avertissements,
    )
    with transaction.atomic():
        c = Concours.objects.select_for_update().get(pk=concours.pk)
        if concours_termine(c):
            raise refus_concours_termine()
        if GrilleEvaluation.objects.filter(concours=c, statut=G.MODELE).exists():
            raise conflit()
        grille = GrilleEvaluation.objects.create(
            nom=f"Modèle — {c.intitule}"[:255],
            concours=c,
            statut=G.MODELE,
            version=1,
            revision=1,
            cree_par=acteur,
        )
        _ecrire_criteres(grille, v.criteres)
        log(
            AuditAction.CREATE,
            actor=acteur,
            obj=grille,
            request=request,
            object_repr=_repr(grille),
            after=serialiser(grille),
            metadata=_metadata(grille, "creation_modele", **_avertissements_metadata(v, grille)),
        )
    return grille


def modele_du_concours(concours: Concours) -> GrilleEvaluation | None:
    return GrilleEvaluation.objects.filter(concours=concours, statut=G.MODELE).first()


# --------------------------------------------------------------------------------------
# Enregistrement d'une grille existante (modèle ou version de poste modifiable)
# --------------------------------------------------------------------------------------


def enregistrer(
    grille_id: int,
    acteur,
    saisis: Sequence[CritereSaisi],
    *,
    revision: int | None,
    confirmer_avertissements: bool = False,
    request=None,
) -> GrilleEvaluation:
    """Enregistre les critères d'une grille : modèle (version + 1) ou version de poste
    brouillon / active non figée (modification en place, version inchangée).

    Refusé si la révision transmise n'est plus celle de la grille (règle 21), si la version
    est figée ou archivée (règle 19) ou si le concours est terminé (règle 22).
    """
    grille = GrilleEvaluation.objects.select_related("concours", "poste_concours__concours").get(
        pk=grille_id
    )
    _verifier_modifiable(grille, revision)
    v = _valider_ou_refuser(
        saisis,
        acteur=acteur,
        request=request,
        contexte=_metadata(grille, "modification"),
        object_repr=_repr(grille),
        confirmer_avertissements=confirmer_avertissements,
        exiger_activable=grille.statut == G.ACTIVE,
    )
    with transaction.atomic():
        grille = _verrouiller_grille(grille_id)
        _verifier_modifiable(grille, revision)
        avant = serialiser(grille)
        _ecrire_criteres(grille, v.criteres)
        if grille.est_modele:
            grille.version += 1
        grille.revision += 1
        grille.save(update_fields=["version", "revision", "modifiee_le"])
        operation = "modification_modele" if grille.est_modele else "modification"
        log(
            AuditAction.UPDATE,
            actor=acteur,
            obj=grille,
            request=request,
            object_repr=_repr(grille),
            before=avant,
            after=serialiser(grille),
            metadata=_metadata(grille, operation, **_avertissements_metadata(v, grille)),
        )
    return grille


def _verifier_modifiable(grille: GrilleEvaluation, revision: int | None) -> None:
    if concours_termine(_concours_de(grille)):
        raise refus_concours_termine()
    if grille.statut == G.ARCHIVEE:
        raise GrilleError(
            _("Version archivée : elle n’est plus modifiable."), "archivee", status=409
        )
    if est_figee(grille):
        raise GrilleError(
            _(
                "Version figée : des notations l’utilisent. Créez une nouvelle version avec "
                "« Modifier la grille »."
            ),
            "figee",
            status=409,
        )
    if revision is None or revision != grille.revision:
        raise conflit()


# --------------------------------------------------------------------------------------
# Initialisation des postes (règles 14 et 15)
# --------------------------------------------------------------------------------------

INIT_MODELE, INIT_VIDE = "modele", "vide"


def _nouvelle_grille_poste(
    poste: PosteConcours, acteur, version: int, modele: GrilleEvaluation | None
) -> GrilleEvaluation:
    grille = GrilleEvaluation.objects.create(
        nom=f"Grille — {poste.intitule}"[:255],
        concours_id=poste.concours_id,
        poste_concours=poste,
        statut=G.BROUILLON,
        version=version,
        revision=1,
        modele_source=modele,
        version_modele=modele.version if modele else None,
        cree_par=acteur,
    )
    return grille


def initialiser_poste(poste: PosteConcours, acteur, *, mode: str, request=None) -> GrilleEvaluation:
    """Crée la version 1 (brouillon) de la grille d'un poste qui n'en a aucune, copiée du modèle
    du concours (``mode="modele"``) ou vide (``mode="vide"``)."""
    if mode not in (INIT_MODELE, INIT_VIDE):
        raise GrilleError(_("Initialisation inconnue."), "mode_inconnu")
    with transaction.atomic():
        p = (
            PosteConcours.objects.select_for_update(of=("self",))
            .select_related("concours")
            .get(pk=poste.pk)
        )
        if concours_termine(p.concours):
            raise refus_concours_termine()
        if p.grilles.exists():
            raise GrilleError(
                _("Ce poste a déjà une grille : rien n’a été créé."), "deja_initialise", status=409
            )
        modele = None
        if mode == INIT_MODELE:
            modele = (
                GrilleEvaluation.objects.select_for_update()
                .filter(concours_id=p.concours_id, statut=G.MODELE)
                .first()
            )
            if modele is None:
                raise GrilleError(
                    _("Ce concours n’a pas de modèle de grille."), "sans_modele", status=409
                )
        grille = _nouvelle_grille_poste(p, acteur, 1, modele)
        if modele is not None:
            _copier_criteres(modele, grille)
        log(
            AuditAction.CREATE,
            actor=acteur,
            obj=grille,
            request=request,
            object_repr=_repr(grille),
            after=serialiser(grille),
            metadata=_metadata(
                grille,
                "initialisation_modele" if modele else "initialisation_vide",
                modele_id=modele.pk if modele else None,
                version_modele=grille.version_modele,
            ),
        )
    return grille


def postes_sans_grille(concours: Concours):
    return concours.postes.filter(grilles__isnull=True).order_by("reference", "intitule", "pk")


@dataclass
class RapportInitialisation:
    lot_id: uuid.UUID
    grilles: list[GrilleEvaluation]
    ignores: list[int]


def initialiser_en_lot(
    concours: Concours, acteur, *, postes_ids: Iterable[int], request=None
) -> RapportInitialisation:
    """Initialise depuis le modèle les postes **annoncés au récapitulatif** qui n'ont toujours
    aucune grille (règle 15). Ne touche jamais un poste déjà doté d'une grille ; crée des
    brouillons, jamais activés. Une entrée ``lot`` et une entrée ``create`` par grille."""
    ids = sorted({int(i) for i in postes_ids})
    lot_id = uuid.uuid4()
    with transaction.atomic():
        c = Concours.objects.select_for_update().get(pk=concours.pk)
        if concours_termine(c):
            raise refus_concours_termine()
        modele = (
            GrilleEvaluation.objects.select_for_update().filter(concours=c, statut=G.MODELE).first()
        )
        if modele is None:
            raise GrilleError(
                _("Ce concours n’a pas de modèle de grille."), "sans_modele", status=409
            )
        postes = list(
            PosteConcours.objects.select_for_update().filter(concours=c, pk__in=ids).order_by("pk")
        )
        avec_grille = set(
            GrilleEvaluation.objects.filter(poste_concours__in=postes).values_list(
                "poste_concours_id", flat=True
            )
        )
        cibles = [p for p in postes if p.pk not in avec_grille]
        ignores = [i for i in ids if i not in {p.pk for p in cibles}]
        if not cibles:
            raise GrilleError(
                _("Aucun poste à initialiser : tous les postes ont déjà une grille."),
                "rien_a_faire",
                status=409,
            )
        criteres = list(modele.criteres.order_by("ordre", "id"))
        grilles = []
        for p in cibles:
            grille = _nouvelle_grille_poste(p, acteur, 1, modele)
            Critere.objects.bulk_create(
                [
                    Critere(
                        grille=grille,
                        code=k.code,
                        libelle=k.libelle,
                        description=k.description,
                        ponderation=k.ponderation,
                        bareme_max=k.bareme_max,
                        echelle=k.echelle,
                        sources_attendues=k.sources_attendues,
                        consignes_ia=k.consignes_ia,
                        ordre=k.ordre,
                    )
                    for k in criteres
                ]
            )
            grilles.append(grille)
        log(
            AuditAction.LOT,
            actor=acteur,
            obj=c,
            request=request,
            object_repr=f"Concours #{c.pk}",
            metadata={
                "operation": "initialisation_grilles",
                "lot_id": str(lot_id),
                "concours_id": c.pk,
                "modele_id": modele.pk,
                "version_modele": modele.version,
                "postes": [p.pk for p in cibles],
                "postes_ignores": ignores,
                "nb_grilles": len(grilles),
            },
        )
        for grille in grilles:
            log(
                AuditAction.CREATE,
                actor=acteur,
                obj=grille,
                request=request,
                object_repr=_repr(grille),
                after=serialiser(grille),
                metadata=_metadata(
                    grille,
                    "initialisation_modele",
                    modele_id=modele.pk,
                    version_modele=modele.version,
                    lot_id=str(lot_id),
                ),
            )
    return RapportInitialisation(lot_id, grilles, ignores)


# --------------------------------------------------------------------------------------
# Nouvelle version (règles 16 et 20) et activation (règle 18)
# --------------------------------------------------------------------------------------

SOURCE_GRILLE, SOURCE_MODELE = "grille", "modele"


def nouvelle_version(
    poste: PosteConcours, acteur, *, source: str, request=None
) -> tuple[GrilleEvaluation, bool]:
    """Crée un brouillon V+1 copié de la version active (« Modifier la grille ») ou du modèle
    du concours (« Créer une nouvelle version depuis le modèle »). S'il existe déjà un
    brouillon pour le poste, il est renvoyé tel quel (``créé = False``)."""
    if source not in (SOURCE_GRILLE, SOURCE_MODELE):
        raise GrilleError(_("Source de la nouvelle version inconnue."), "source_inconnue")
    with transaction.atomic():
        p = (
            PosteConcours.objects.select_for_update(of=("self",))
            .select_related("concours")
            .get(pk=poste.pk)
        )
        if concours_termine(p.concours):
            raise refus_concours_termine()
        brouillon = p.grilles.filter(statut=G.BROUILLON).first()
        if brouillon is not None:
            return brouillon, False
        if source == SOURCE_MODELE:
            base = (
                GrilleEvaluation.objects.select_for_update()
                .filter(concours_id=p.concours_id, statut=G.MODELE)
                .first()
            )
            if base is None:
                raise GrilleError(
                    _("Ce concours n’a pas de modèle de grille."), "sans_modele", status=409
                )
            modele = base
        else:
            base = (
                p.grilles.filter(statut=G.ACTIVE).first() or p.grilles.order_by("-version").first()
            )
            if base is None:
                raise GrilleError(
                    _("Ce poste n’a pas encore de grille : initialisez-la."),
                    "sans_grille",
                    status=409,
                )
            modele = base.modele_source
        version = (p.grilles.aggregate(m=Max("version"))["m"] or 0) + 1
        grille = _nouvelle_grille_poste(p, acteur, version, modele)
        if source == SOURCE_GRILLE:
            # Référence du modèle conservée telle qu'à la copie d'origine.
            grille.version_modele = base.version_modele
            grille.save(update_fields=["version_modele"])
        _copier_criteres(base, grille)
        log(
            AuditAction.CREATE,
            actor=acteur,
            obj=grille,
            request=request,
            object_repr=_repr(grille),
            after=serialiser(grille),
            metadata=_metadata(
                grille,
                "nouvelle_version_modele" if source == SOURCE_MODELE else "nouvelle_version",
                source_id=base.pk,
                source_version=base.version,
            ),
        )
    return grille, True


def activer(
    grille_id: int,
    acteur,
    *,
    revision: int | None,
    confirmer: bool = False,
    request=None,
) -> GrilleEvaluation:
    """Active un brouillon valide (règles 8 à 12) ; la version active précédente passe
    ``archivee`` dans la même transaction. Une confirmation est exigée si des notations utilisent
    la version précédente (règle 18) ou si un critère porte un avertissement (règle 10, rappelé
    à l'activation). Un refus pour non-conformité est journalisé (catégories seules), hors de la
    transaction annulée."""
    non_conforme: tuple[Validation, GrilleEvaluation] | None = None
    try:
        with transaction.atomic():
            return _activer(grille_id, acteur, revision, confirmer, request)
    except _NonConforme as exc:
        non_conforme = (exc.validation, exc.grille)
        erreur = exc.erreur
    v, grille = non_conforme
    journaliser_non_conformite(
        v,
        acteur=acteur,
        request=request,
        contexte=_metadata(grille, "activation"),
        object_repr=_repr(grille),
    )
    raise erreur


class _NonConforme(Exception):
    def __init__(self, validation, grille, erreur):
        self.validation, self.grille, self.erreur = validation, grille, erreur


def _activer(grille_id, acteur, revision, confirmer, request) -> GrilleEvaluation:
    grille = _verrouiller_grille(grille_id)
    if grille.est_modele:
        raise GrilleError(_("Le modèle du concours ne s’active pas : il ne note rien."), "modele")
    if concours_termine(_concours_de(grille)):
        raise refus_concours_termine()
    if grille.statut != G.BROUILLON:
        raise GrilleError(_("Seul un brouillon peut être activé."), "pas_brouillon", status=409)
    if revision is None or revision != grille.revision:
        raise conflit()
    criteres = list(grille.criteres.order_by("ordre", "id"))
    v = valider([CritereSaisi.depuis(c) for c in criteres])
    erreurs_grille = v.erreurs_grille + erreurs_activation(v.criteres)
    for i in v.categories:
        erreurs_grille.append(
            _("Grille non conforme : corrigez le critère « %(libelle)s ».")
            % {"libelle": criteres[i].libelle}
        )
    if v.erreurs or erreurs_grille:
        erreur = GrilleError(
            _("La grille ne peut pas être activée."),
            "activation_impossible",
            erreurs=v.erreurs,
            erreurs_grille=erreurs_grille,
        )
        if v.categories:
            raise _NonConforme(v, grille, erreur)
        raise erreur
    precedente = (
        GrilleEvaluation.objects.select_for_update()
        .filter(poste_concours_id=grille.poste_concours_id, statut=G.ACTIVE)
        .first()
    )
    nb_scores = precedente.scores.count() if precedente else 0
    if (nb_scores or v.avertissements) and not confirmer:
        messages = []
        if nb_scores:
            messages.append(
                ngettext(
                    "%(n)d notation a été faite avec la version %(v)d : elle sera marquée "
                    "périmée et ne sera pas relancée automatiquement.",
                    "%(n)d notations ont été faites avec la version %(v)d : elles seront "
                    "marquées périmées et ne seront pas relancées automatiquement.",
                    nb_scores,
                )
                % {"n": nb_scores, "v": precedente.version}
            )
        if v.avertissements:
            messages += [conformite.message_avertissement(c) for c in _codes_avertissement(v)]
        raise ConfirmationRequise(
            "activation",
            " ".join(str(m) for m in messages),
            messages=messages,
            nb_scores=nb_scores,
            version=precedente.version if precedente else None,
            avertissements=_codes_avertissement(v),
            criteres=sorted(v.avertissements),
        )
    maintenant = timezone.now()
    if precedente is not None:
        avant_prec = serialiser(precedente)
        precedente.statut = G.ARCHIVEE
        precedente.revision += 1
        precedente.save(update_fields=["statut", "revision", "modifiee_le"])
        log(
            AuditAction.UPDATE,
            actor=acteur,
            obj=precedente,
            request=request,
            object_repr=_repr(precedente),
            before=avant_prec,
            after=serialiser(precedente),
            metadata=_metadata(
                precedente, "archivage", remplacee_par=grille.pk, nb_scores=nb_scores
            ),
        )
    avant = serialiser(grille)
    grille.statut = G.ACTIVE
    grille.activee_par = acteur
    grille.activee_le = maintenant
    grille.revision += 1
    grille.save(update_fields=["statut", "activee_par", "activee_le", "revision", "modifiee_le"])
    log(
        AuditAction.UPDATE,
        actor=acteur,
        obj=grille,
        request=request,
        object_repr=_repr(grille),
        before=avant,
        after=serialiser(grille),
        metadata=_metadata(
            grille,
            "activation",
            version_archivee=precedente.version if precedente else None,
            confirmation_scores=bool(nb_scores) or None,
            **_avertissements_metadata(v),
        ),
    )
    return grille


# --------------------------------------------------------------------------------------
# Lecture : état des grilles d'un concours (règle 43) et du poste (règle 44)
# --------------------------------------------------------------------------------------


def modele_modifie_depuis_copie(grille: GrilleEvaluation, modele: GrilleEvaluation | None):
    """``(version copiée, version actuelle)`` si le modèle a changé depuis la copie, sinon
    ``None`` (règle 16)."""
    if (
        modele is None
        or grille.est_modele
        or grille.modele_source_id != modele.pk
        or grille.version_modele is None
        or modele.version <= grille.version_modele
    ):
        return None
    return grille.version_modele, modele.version


@dataclass
class EtatPoste:
    poste: PosteConcours
    active: GrilleEvaluation | None = None
    brouillon: GrilleEvaluation | None = None
    signal_modele: tuple[int, int] | None = None

    @property
    def aucune(self) -> bool:
        return self.active is None and self.brouillon is None


def etat_grilles_concours(concours: Concours, postes: Sequence[PosteConcours]):
    """Modèle du concours et état de la grille de chaque poste, en nombre de requêtes
    constant."""
    modele = modele_du_concours(concours)
    grilles = GrilleEvaluation.objects.filter(
        poste_concours__in=[p.pk for p in postes], statut__in=[G.ACTIVE, G.BROUILLON]
    ).annotate(nb_scores=Count("scores"))
    par_poste: dict[int, EtatPoste] = {p.pk: EtatPoste(p) for p in postes}
    for g in grilles:
        etat = par_poste[g.poste_concours_id]
        if g.statut == G.ACTIVE:
            etat.active = g
            g.figee = g.figee_le is not None or g.nb_scores > 0
        else:
            etat.brouillon = g
            g.figee = False
    for etat in par_poste.values():
        reference = etat.active or etat.brouillon
        if reference is not None:
            etat.signal_modele = modele_modifie_depuis_copie(reference, modele)
    avec_grille = set(
        GrilleEvaluation.objects.filter(poste_concours__in=[p.pk for p in postes]).values_list(
            "poste_concours_id", flat=True
        )
    )
    a_initialiser = [p for p in postes if p.pk not in avec_grille]
    return {
        "modele": modele,
        "postes": list(par_poste.values()),
        "a_initialiser": a_initialiser,
    }
