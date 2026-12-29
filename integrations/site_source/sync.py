"""Import idempotent des données d'une ``SiteSource`` vers les modèles de l'application.

La clé de rapprochement est ``source_id``. Le site reste la source de vérité pour les
données importées ; les statuts et évaluations propres à l'application ne sont pas écrasés.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import asdict, dataclass, field

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from apps.audit.models import AuditAction
from apps.audit.services import log
from apps.conformite.exclusions import (
    CleExclusionIncoherente,
    Exclusions,
    TypeObjet,
    verifier_cle,
)
from apps.conformite.verrous import verrouiller_sync_suppression
from apps.evaluation.eligibility import referentiels
from apps.langue import en_langue_de_stockage
from apps.recruitment.models import (
    Candidat,
    Candidature,
    Concours,
    DetailsSpontanee,
    OffreEmploi,
    Organisation,
    Piece,
    PosteConcours,
    PublicationPoste,
    ReferentielSite,
)

from . import correspondance, identifiants, spontanees
from .base import PieceTooLarge, SiteSource, lire_piece
from .identifiants import IDENTIFIANT_INVALIDE

#: Motif de refus d'un objet dont le parent (concours, poste, offre, candidat) a été refusé.
PARENT_REFUSE = "parent_refuse"
#: Deux candidatures du même compte au même poste (KAN-46, règle 30) : la seconde est refusée.
DOUBLON_POSTE = "doublon_poste"
#: Acteur des entrées d'audit écrites par la synchronisation.
ACTEUR_SYNC = "synchronisation"
#: Type de référentiel inconnu de l'application.
REFERENTIEL_INCONNU = "referentiel_inconnu"

#: Modèle → type d'objet des formats d'identifiant (KAN-46, règles 1 et 5).
TYPES_OBJETS = {
    Organisation: identifiants.ORGANISATION,
    Concours: identifiants.CONCOURS,
    PosteConcours: identifiants.POSTE,
    OffreEmploi: identifiants.OFFRE,
    Candidat: identifiants.CANDIDAT,
    Candidature: identifiants.CANDIDATURE,
    Piece: identifiants.PIECE,
    PublicationPoste: identifiants.PUBLICATION,
}

#: Nombre maximal d'identifiants listés dans l'entrée d'audit pour chaque écart (les nombres
#: restent exacts).
MAX_IDS_AUDIT = 200

#: États du contrôle des disparitions (KAN-46, règles 66 et 71).
ETAT_NON_VERIFIEES = "non_verifiees"  # la source ne sait pas lister ses identifiants
ETAT_INCREMENTALE = "incrementale"  # synchronisation incrémentale : rien n'est marqué
ETAT_APPLIQUEES = "appliquees"
ETAT_SUSPENDUES = "suspendues"
ETAT_FORCEES = "forcees"  # garde-fou levé par un humain (``--forcer-disparitions``)


class SyncError(LookupError):
    """Donnée de la source inutilisable : la synchronisation échoue, transaction annulée."""


@dataclass
class SyncReport:
    created: dict[str, int] = field(default_factory=dict)
    updated: dict[str, int] = field(default_factory=dict)
    # KAN-39, règle 16 : candidatures créées / mises à jour par type, DTO refusés, conflits.
    candidatures_par_type: dict[str, dict[str, int]] = field(
        default_factory=lambda: {t: {"created": 0, "updated": 0} for t in Candidature.Type.values}
    )
    refusees: list[dict] = field(default_factory=list)
    conflits_type: list[dict] = field(default_factory=list)
    souhaits_ignores: list[str] = field(default_factory=list)
    pieces_ignorees: list[str] = field(default_factory=list)
    # KAN-27 : pièces présentes au site dont la clé de stockage est refusée à la lecture
    # (identifiants côté site, jamais la clé) ; une anomalie par pièce sur sa candidature.
    pieces_cle_refusee: list[str] = field(default_factory=list)
    # KAN-42, règle 22 : état de la détection d'anomalies mise en file après validation
    # (``programmee`` tant que la transaction n'est pas validée ; rapport joint en mode immédiat).
    detection: dict = field(default_factory=dict)
    # KAN-41, règle 18 : pièces créées ou dont l'empreinte a changé (à lire par l'IA).
    pieces_nouvelles_ou_modifiees: list[int] = field(default_factory=list)
    lecture_ia_en_file: int = 0
    #: KAN-35 : pièces (identifiants internes) dont le contenu lu ne correspond plus à
    #: l'empreinte enregistrée (empreinte initiale conservée, anomalie créée).
    empreintes_differentes: list[int] = field(default_factory=list)
    #: KAN-36 : pièces au-delà de ``PIECE_SYNC_MAX_BYTES``, importées sans empreinte.
    pieces_trop_volumineuses: list[str] = field(default_factory=list)
    # KAN-46 (règles 2, 18, 28 et 74) : refus par motif (tous objets), objets refusés hors
    # candidatures, référentiels et publications.
    refus_par_motif: Counter = field(default_factory=Counter)
    objets_refuses: list[dict] = field(default_factory=list)
    referentiels: dict[str, int] = field(
        default_factory=lambda: {"crees": 0, "mis_a_jour": 0, "desactives": 0}
    )
    publications: dict[str, int] = field(
        default_factory=lambda: {"importees": 0, "non_publiees": 0, "retirees": 0}
    )
    # KAN-46, lot 2 (règles 46, 48 et 74) : CV remplacés (pièces marquées), dossiers modifiés à
    # la source (identifiants internes des candidatures), moteur relancé.
    cv_remplaces: int = 0
    cv_remplaces_detail: list[int] = field(default_factory=list)
    #: Anciennes pièces séparées (``-ancien-``, migration du lot 1) retirées du site : le site
    #: ne connaît que le dossier unique ou le CV versionné (règles 47, 48 et 67).
    pieces_anciennes_retirees: int = 0
    dossiers_modifies_source: list[int] = field(default_factory=list)
    eligibilite_relancee: list[int] = field(default_factory=list)
    # KAN-46, lot 3 (règles 56, 57, 65 à 71 et 74) : spontanées sorties du périmètre ou
    # réintégrées ; contrôle des disparitions (état global, détail par type d'objet).
    spontanees: dict[str, int] = field(
        default_factory=lambda: {
            "sorties_a_postule": 0,
            "sorties_cv_retire": 0,
            "reintegrees": 0,
            "figees_ignorees": 0,
        }
    )
    disparitions: str = ETAT_NON_VERIFIEES
    disparitions_detail: dict[str, dict] = field(default_factory=dict)
    forcer_disparitions: bool = False
    motif_forcage: str = ""
    #: Identifiants (``source_id``) des candidatures marquées absentes ou réapparues.
    absences_detail: list[dict] = field(default_factory=list)
    #: KAN-22 : objets purgés ou supprimés (liste d'exclusion), jamais réimportés ; une
    #: exclusion de candidat n'est levée que par une nouvelle candidature déposée après elle,
    #: une fois cette candidature effectivement créée (sinon le candidat n'est pas gardé).
    #: ``nouvelles_candidatures_en_attente`` : synchronisation incrémentale, nouvelle
    #: candidature d'un candidat exclu dont le profil n'est pas dans le lot (rien n'est
    #: importé ; la prochaine synchronisation complète la traitera).
    exclusions: dict[str, int] = field(
        default_factory=lambda: {
            "candidats": 0,
            "candidatures": 0,
            "candidatures_candidat_exclu": 0,
            "nouvelles_candidatures_en_attente": 0,
            "levees": 0,
            "levees_annulees": 0,
            "detectees_a_la_reverification": 0,
        }
    )
    #: Identifiants bruts refusés (jamais journalisés : un identifiant invalide peut contenir
    #: n'importe quoi), pour écarter les objets qui en dépendent.
    refuses_bruts: set = field(default_factory=set, repr=False)
    #: KAN-28 : faux si l'entrée d'audit ``sync`` n'a pas été écrite (synchronisation
    #: automatique incrémentale sans aucun changement, voir ``sans_changement``).
    audit_ecrit: bool = True
    #: KAN-28 : objets déjà comptés « mis à jour » (un concours modifié par l'import puis par
    #: ``_finaliser_concours`` n'est compté qu'une fois).
    modifies: set = field(default_factory=set, repr=False)

    def count(self, model: str, created: bool, pk=None) -> None:
        if not created and pk is not None:
            if (model, pk) in self.modifies:
                return
            self.modifies.add((model, pk))
        bucket = self.created if created else self.updated
        bucket[model] = bucket.get(model, 0) + 1

    def sans_changement(self) -> bool:
        """Vrai si une synchronisation **incrémentale** n'a rien apporté : aucun objet créé,
        aucun candidat, candidature ni pièce lu depuis ``since``, aucun refus, aucune marque,
        aucune exclusion, rien mis en file. Organisations, concours, postes, offres,
        référentiels et publications sont relus en entier à chaque passage : seule une valeur
        réellement différente (critère d'un poste, statut ou dates d'un concours recalculés,
        republication…) compte comme un changement."""
        # ``updated`` ne compte que les objets dont une valeur a réellement changé (``_upsert``,
        # ``_finaliser_concours``) ; une candidature lue depuis ``since`` compte toujours.
        if any(self.created.values()) or any(self.updated.values()):
            return False
        listes = (
            self.refusees,
            self.conflits_type,
            self.souhaits_ignores,
            self.pieces_ignorees,
            self.pieces_cle_refusee,
            self.pieces_nouvelles_ou_modifiees,
            self.empreintes_differentes,
            self.pieces_trop_volumineuses,
            self.objets_refuses,
            self.cv_remplaces_detail,
            self.dossiers_modifies_source,
            self.eligibilite_relancee,
            self.absences_detail,
        )
        if any(listes) or self.cv_remplaces or self.pieces_anciennes_retirees:
            return False
        if self.lecture_ia_en_file or self.forcer_disparitions:
            return False
        if self.referentiels["crees"] or self.referentiels["desactives"]:
            return False
        if self.publications["retirees"]:
            return False
        return not any(self.spontanees.values()) and not any(self.exclusions.values())

    def audit_metadata(self) -> dict:
        """Compteurs et identifiants seulement : aucun nom, email, téléphone ni CIN."""
        return {
            "candidatures_par_type": self.candidatures_par_type,
            "refusees": len(self.refusees),
            "refusees_detail": self.refusees[:MAX_IDS_AUDIT],
            "conflits_type": len(self.conflits_type),
            "conflits_type_detail": self.conflits_type[:MAX_IDS_AUDIT],
            "souhaits_ignores": len(self.souhaits_ignores),
            "souhaits_ignores_detail": self.souhaits_ignores[:MAX_IDS_AUDIT],
            "pieces_ignorees": len(self.pieces_ignorees),
            # Compteur seul : ni clé de stockage ni identifiant du site.
            "pieces_cle_refusee": len(self.pieces_cle_refusee),
            "lecture_ia_en_file": self.lecture_ia_en_file,
            "empreintes_differentes": len(self.empreintes_differentes),
            "empreintes_differentes_detail": self.empreintes_differentes[:MAX_IDS_AUDIT],
            "pieces_trop_volumineuses": len(self.pieces_trop_volumineuses),
            "pieces_trop_volumineuses_detail": self.pieces_trop_volumineuses[:MAX_IDS_AUDIT],
            "refus_par_motif": dict(self.refus_par_motif),
            "objets_refuses": len(self.objets_refuses),
            "objets_refuses_detail": self.objets_refuses[:MAX_IDS_AUDIT],
            "referentiels": self.referentiels,
            "publications": self.publications,
            "cv_remplaces": self.cv_remplaces,
            "cv_remplaces_detail": self.cv_remplaces_detail[:MAX_IDS_AUDIT],
            "pieces_anciennes_retirees": self.pieces_anciennes_retirees,
            "dossiers_modifies_source": len(self.dossiers_modifies_source),
            "dossiers_modifies_source_detail": self.dossiers_modifies_source[:MAX_IDS_AUDIT],
            "eligibilite_relancee": len(self.eligibilite_relancee),
            "spontanees": self.spontanees,
            "disparitions": self.disparitions,
            "disparitions_detail": self.disparitions_detail,
            "forcer_disparitions": self.forcer_disparitions,
            "motif_forcage": self.motif_forcage,
            "absences_detail": self.absences_detail[:MAX_IDS_AUDIT],
            # Compteurs seulement : ni identifiant ni empreinte des objets exclus.
            "exclusions": self.exclusions,
        }

    def refuser(self, objet: str, source_id, motif: str) -> None:
        """Objet (hors candidature) non importé, compté ; un identifiant invalide n'est
        journalisé que par son empreinte."""
        self.refuses_bruts.add(source_id)
        self.refus_par_motif[motif] += 1
        affiche = (
            identifiants.empreinte_identifiant(source_id)
            if motif == IDENTIFIANT_INVALIDE
            else source_id
        )
        self.objets_refuses.append({"objet": objet, "source_id": affiche, "motif": motif})

    def refuser_candidature(self, source_id, motif: str) -> None:
        self.refuses_bruts.add(source_id)
        self.refus_par_motif[motif] += 1
        affiche = (
            identifiants.empreinte_identifiant(source_id)
            if motif == IDENTIFIANT_INVALIDE
            else source_id
        )
        self.refusees.append({"source_id": affiche, "motif": motif})


def _valeur_comparable(champ, valeur):
    """Valeur normalisée pour comparer l'état en base et la valeur importée (types Python du
    champ ; clé primaire pour une relation)."""
    if champ.is_relation:
        return getattr(valeur, "pk", valeur)
    try:
        return champ.to_python(valeur)
    except (ValidationError, TypeError, ValueError):
        return valeur


def _valeurs_changees(obj, values: dict) -> bool:
    for nom, valeur in values.items():
        champ = obj._meta.get_field(nom)
        actuelle = getattr(obj, champ.attname)
        if _valeur_comparable(champ, actuelle) != _valeur_comparable(champ, valeur):
            return True
    return False


def _upsert(model, report: SyncReport, source_id: str, now, **values):
    """Création ou mise à jour par ``source_id`` (comme ``update_or_create``, verrou de ligne
    compris). KAN-28 : l'objet n'est compté « mis à jour » que si une valeur importée change
    réellement ; il est réécrit dans tous les cas (``source_synced_at``)."""
    obj = model.objects.select_for_update().filter(source_id=source_id).first()
    if obj is None:
        obj = model.objects.create(source_id=source_id, **values, source_synced_at=now)
        report.count(model.__name__, True)
        return obj
    change = _valeurs_changees(obj, values)
    for nom, valeur in values.items():
        setattr(obj, nom, valeur)
    obj.source_synced_at = now
    obj.save()
    if change:
        report.count(model.__name__, False, pk=obj.pk)
    return obj


def identifiants_herites_non_migres() -> int:
    """Nombre d'objets dont le ``source_id`` non vide n'a pas le format du site (règle 5)."""
    n = 0
    for model, type_objet in TYPES_OBJETS.items():
        motif = rf"^(?:{identifiants.FORMATS[type_objet].pattern})$"
        n += model.objects.exclude(source_id="").exclude(source_id__regex=motif).count()
    return n


def _valide(report: SyncReport, type_objet: str, dto) -> bool:
    if identifiants.valider_source_id(type_objet, dto.source_id):
        return True
    report.refuser(type_objet, dto.source_id, IDENTIFIANT_INVALIDE)
    return False


def _parent(report: SyncReport, type_objet: str, dto, parents: dict, parent_id: str, nom: str):
    """Parent déjà importé, ou ``None`` (enfant refusé) si le parent a été refusé."""
    if parent_id in report.refuses_bruts:
        report.refuser(type_objet, dto.source_id, PARENT_REFUSE)
        return None
    obj = parents.get(parent_id)
    if obj is None:
        # Un identifiant de parent non conforme n'est jamais recopié brut : son empreinte seule.
        ref_parent = (
            parent_id
            if identifiants.valider_source_id(nom, parent_id)
            else identifiants.empreinte_identifiant(parent_id)
        )
        raise SyncError(f"{type_objet} {dto.source_id} : {nom} {ref_parent} inconnu de la source.")
    return obj


def _joindre(*textes: str) -> str:
    return "\n".join(t for t in (x.strip() for x in textes) if t)


def _niveau_minimum(dto) -> tuple[int | None, str]:
    """Minimum de niveau d'un poste ou d'une offre (règle 7) et texte « autres critères »
    pour un code inconnu (jamais un minimum inventé)."""
    code = (dto.niveau_etudes_code_site or "").strip()
    if not code:
        return dto.niveau_etudes_min, ""
    if referentiels.code_niveau_connu(code):
        niveau = referentiels.niveau_poste(code).niveau
        return (int(niveau) if niveau is not None else None), ""
    return (
        None,
        f"Niveau d'études exigé non reconnu (code du site « {code} ») : vérification humaine.",
    )


def _valeurs_referentiels(dto, refs: dict) -> dict:
    """Secteur et fonction rapprochés par l'id du site (règles 16 et 17)."""
    secteur = dto.secteur
    if dto.secteur_id_site is not None:
        secteur = refs.get(("secteur", dto.secteur_id_site), secteur)
    libelle_fonction = dto.fonction_libelle_site
    if dto.fonction_id_site is not None:
        libelle_fonction = refs.get(("fonction", dto.fonction_id_site), libelle_fonction)
    if libelle_fonction or dto.fonction_id_site is not None:
        fonction = referentiels.fonction_depuis_libelle(libelle_fonction)
    else:
        fonction = dto.fonction  # source sans référentiel (compatibilité)
    return {
        "secteur": (secteur or "")[:150],
        "secteur_id_site": dto.secteur_id_site,
        "fonction": fonction,
        "fonction_id_site": dto.fonction_id_site,
        "fonction_libelle_site": (libelle_fonction or "")[:150],
    }


def _valeurs_poste(p, refs: dict) -> dict:
    niveau, autres_niveau = _niveau_minimum(p)
    etapes = sorted((e for e in p.etapes if (e.libelle or "").strip()), key=lambda e: e.rang)[:7]
    return {
        "reference": p.reference,
        "intitule": p.intitule,
        "slug": p.slug,
        "nombre_postes": p.nombre_postes,
        "mode_travail": referentiels.mode_travail(p.mode_travail),
        "ville": p.ville,
        "description": p.description,
        "missions": p.missions,
        "date_publication": p.date_publication,
        "date_limite": p.date_limite,
        "heure_limite": p.heure_limite,
        "niveau_etudes_min": niveau,
        "niveau_etudes_code_site": p.niveau_etudes_code_site,
        "specialites_acceptees": list(p.specialites_acceptees),
        "experience_min_annees": p.experience_min_annees,
        "experience_max_annees": p.experience_max_annees,
        "autres_criteres": _joindre(p.autres_criteres, autres_niveau),
        "etapes": [
            {
                "rang": e.rang,
                "libelle": e.libelle.strip(),
                "date": e.date.isoformat() if e.date else None,
            }
            for e in etapes
        ],
        "types_diplome_acceptes": list(p.types_diplome_acceptes),
        "documents_demandes": p.documents_demandes,
        **_valeurs_referentiels(p, refs),
    }


def _valeurs_offre(o, refs: dict) -> dict:
    niveau, autres_niveau = _niveau_minimum(o)
    if o.experience_tranche or o.experience_libre:
        exigence = referentiels.exigence_offre(o.experience_tranche, o.experience_libre)
        mini, maxi, autres_exp = exigence.minimum, None, exigence.autres_criteres
    else:
        mini, maxi, autres_exp = o.experience_min_annees, o.experience_max_annees, ""
    return {
        "intitule": o.intitule,
        "slug": o.slug,
        "entreprise_confidentielle": o.entreprise_confidentielle,
        "ville": o.ville,
        "type_contrat": referentiels.libelle_contrat(o.type_contrat)[:30],
        "mode_travail": referentiels.mode_travail(o.mode_travail),
        "nombre_postes": o.nombre_postes,
        "salaire": o.salaire,
        "fiche_de_poste": o.fiche_de_poste,
        "competences": list(o.competences),
        "date_publication": o.date_publication,
        "date_limite": o.date_limite,
        "statut": o.statut,
        "niveau_etudes_min": niveau,
        "niveau_etudes_code_site": o.niveau_etudes_code_site,
        "specialites_acceptees": list(o.specialites_acceptees),
        "experience_min_annees": mini,
        "experience_max_annees": maxi,
        "experience_tranche": o.experience_tranche,
        "experience_libre": (o.experience_libre or "")[:255],
        "autres_criteres": _joindre(autres_exp, autres_niveau),
        **_valeurs_referentiels(o, refs),
    }


def _sync_referentiels(source, report: SyncReport, now) -> dict:
    """Relecture complète des référentiels (règle 18) : création, mise à jour du libellé,
    désactivation des valeurs disparues (jamais de suppression). Un type absent de la lecture
    n'est pas désactivé (source partielle)."""
    types = set(ReferentielSite.Type.values)
    vus: dict[str, set[int]] = {}
    refs = {}
    for r in source.list_referentiels():
        if r.type not in types:
            report.refuser("referentiel", f"{r.type}:{r.id_site}", REFERENTIEL_INCONNU)
            continue
        obj, created = ReferentielSite.objects.update_or_create(
            type=r.type,
            id_site=r.id_site,
            defaults={"libelle": r.libelle[:255], "actif": True, "source_synced_at": now},
        )
        report.referentiels["crees" if created else "mis_a_jour"] += 1
        vus.setdefault(r.type, set()).add(r.id_site)
        refs[(r.type, r.id_site)] = obj.libelle
    for type_, ids in vus.items():
        report.referentiels["desactives"] += (
            ReferentielSite.objects.filter(type=type_, actif=True)
            .exclude(id_site__in=ids)
            .update(actif=False, source_synced_at=now)
        )
    return refs


def _statut_concours(dto, postes: list[PosteConcours], now) -> str:
    """Statut dérivé (règle 25) : brouillon si non publié ; « Postulation terminée » si tous
    ses postes sont clos ; « Postulation ouverte » sinon. ``archived`` n'y joue aucun rôle."""
    if not dto.actif:
        return Concours.Statut.BROUILLON
    if postes and all(p.est_clos(now) for p in postes):
        return Concours.Statut.CLOTURE
    return Concours.Statut.OUVERT


def _finaliser_concours(
    report: SyncReport, dtos: dict, concours: dict, crees: set, postes_lus: dict, now
) -> None:
    """Dates et statut dérivés des **seuls postes renvoyés par la synchronisation en cours**
    (``postes_lus``) : un poste importé auparavant et absent de la source reste en base, sans
    marque (lot 3), mais ne compte plus (un ancien poste ouvert ne garde pas le concours
    ouvert)."""
    par_concours: dict[int, list[PosteConcours]] = {}
    for p in postes_lus.values():
        par_concours.setdefault(p.concours_id, []).append(p)
    for source_id, obj in concours.items():
        postes = par_concours.get(obj.pk, [])
        for p in postes:
            p.concours = obj
        publications = [p.date_publication for p in postes if p.date_publication]
        limites = [p.date_limite for p in postes if p.date_limite]
        avant = (obj.date_publication, obj.date_limite, obj.statut)
        obj.date_publication = min(publications) if publications else None
        obj.date_limite = max(limites) if limites else None
        champs = ["date_publication", "date_limite", "updated_at"]
        if source_id in crees or obj.statut in Concours.STATUTS_SYNCHRONISES:
            obj.statut = _statut_concours(dtos[source_id], postes, now)
            champs.append("statut")
        if source_id not in crees and avant != (obj.date_publication, obj.date_limite, obj.statut):
            # KAN-28 : dates ou statut recalculés = changement réel (compté une fois).
            report.count("Concours", False, pk=obj.pk)
        obj.save(update_fields=champs)


def _sync_publications(source, report: SyncReport, now, postes: dict) -> None:
    """Publications publiées seulement, titre et date (règle 28) ; une publication d'un poste
    de la source qui n'est plus publiée (dépubliée ou supprimée) est marquée retirée."""
    publiees = set()
    for d in source.list_publications():
        if not d.publiee:
            report.publications["non_publiees"] += 1
            continue
        if not _valide(report, identifiants.PUBLICATION, d):
            continue
        poste = _parent(report, identifiants.PUBLICATION, d, postes, d.poste_source_id, "poste")
        if poste is None:
            continue
        _upsert(
            PublicationPoste,
            report,
            d.source_id,
            now,
            poste=poste,
            nature=d.nature,
            titre=d.titre[:255],
            date_publication=d.date_publication,
            retiree_du_site_le=None,
        )
        publiees.add(d.source_id)
        report.publications["importees"] += 1
    report.publications["retirees"] = (
        PublicationPoste.objects.filter(
            poste__in=list(postes.values()), retiree_du_site_le__isnull=True
        )
        .exclude(source_id__in=publiees)
        .update(retiree_du_site_le=now)
    )


def _lister(methode, since):
    """Appel d'une méthode ``list_*`` ; ``since`` n'est transmis que pour une synchronisation
    incrémentale (sources simples qui ne le prennent pas en charge)."""
    return methode() if since is None else methode(since=since)


def disparitions_max_pourcent() -> int:
    """Seuil du garde-fou des disparitions (règle 71) : entier de 1 à 100."""
    valeur = getattr(settings, "SYNC_DISPARITIONS_MAX_POURCENT", 20)
    if isinstance(valeur, bool) or not isinstance(valeur, int) or not 1 <= valeur <= 100:
        # Garde-fou si le contrôle système (site_source.E001) a été contourné.
        raise ImproperlyConfigured("SYNC_DISPARITIONS_MAX_POURCENT doit être un entier de 1 à 100.")
    return valeur


@transaction.atomic
def sync_from_source(
    source: SiteSource,
    *,
    actor=None,
    compute_hashes: bool = True,
    since=None,
    forcer_disparitions: bool = False,
    motif_forcage: str = "",
    declencheur: str = "",
) -> SyncReport:
    """Synchronise l'application avec la source.

    ``since`` : synchronisation **incrémentale** (objets modifiés depuis cette date) ; aucune
    marque d'absence n'est alors posée ni levée (règle 66). Sans ``since`` : synchronisation
    complète, suivie de la comparaison des identifiants (règles 65 à 71).
    ``forcer_disparitions`` : décision humaine de passer outre le garde-fou (règle 71), tracée
    dans l'audit ``sync`` ; elle exige un ``actor`` actif de rôle admin ou direction (refus
    sinon) et accepte un ``motif_forcage`` facultatif, journalisé.
    ``declencheur`` (KAN-28) : origine de la synchronisation (``webhook``, ``rattrapage``,
    ``quotidienne`` ; vide pour une commande manuelle), journalisée dans l'audit ``sync``.
    """
    if forcer_disparitions and not getattr(actor, "is_direction", False):
        raise SyncError(
            "Forçage du garde-fou des disparitions refusé : un utilisateur actif de rôle "
            "admin ou direction doit en être l'auteur."
        )
    # Garde-fou (règle 5) : jamais d'import à côté d'objets aux identifiants hérités.
    herites = identifiants_herites_non_migres()
    if herites:
        pluriel = "s" if herites > 1 else ""
        raise SyncError(
            f"{herites} identifiant{pluriel} hérité{pluriel} non migré{pluriel} : appliquer les "
            "migrations avant de synchroniser."
        )
    # KAN-22 : jamais en même temps qu'une purge ou un droit de suppression (verrou commun,
    # libéré à la fin de la transaction), et jamais avec une clé d'exclusion changée.
    verrouiller_sync_suppression()
    try:
        verifier_cle()
    except CleExclusionIncoherente as exc:
        raise SyncError(str(exc)) from exc
    seuil = disparitions_max_pourcent()
    now = timezone.now()
    report = SyncReport(
        forcer_disparitions=bool(forcer_disparitions),
        motif_forcage=(motif_forcage or "").strip() if forcer_disparitions else "",
    )
    refs = _sync_referentiels(source, report, now)

    orgs = {}
    for o in source.list_organisations():
        if _valide(report, identifiants.ORGANISATION, o):
            orgs[o.source_id] = _upsert(
                Organisation, report, o.source_id, now, nom=o.nom, type=o.type, ville=o.ville
            )
    concours, concours_dtos, concours_crees = {}, {}, set()
    for c in source.list_concours():
        if not _valide(report, identifiants.CONCOURS, c):
            continue
        org = _parent(
            report, identifiants.CONCOURS, c, orgs, c.organisation_source_id, "organisation"
        )
        if org is None:
            continue
        existait = Concours.objects.filter(source_id=c.source_id).exists()
        concours[c.source_id] = _upsert(
            Concours,
            report,
            c.source_id,
            now,
            organisation=org,
            intitule=c.intitule,
            slug=c.slug,
            description=c.description,
            plusieurs_postes_autorises=c.plusieurs_postes_autorises,
            formulaire_simplifie=c.formulaire_simplifie,
            nombre_postes_annonce=c.nombre_postes_annonce,
            archive_site=c.archive,
        )
        concours_dtos[c.source_id] = c
        if not existait:
            concours_crees.add(c.source_id)
    postes = {}
    for p in source.list_postes():
        if not _valide(report, identifiants.POSTE, p):
            continue
        parent = _parent(report, identifiants.POSTE, p, concours, p.concours_source_id, "concours")
        if parent is None:
            continue
        postes[p.source_id] = _upsert(
            PosteConcours, report, p.source_id, now, concours=parent, **_valeurs_poste(p, refs)
        )
    _finaliser_concours(report, concours_dtos, concours, concours_crees, postes, now)
    _sync_publications(source, report, now, postes)
    offres = {}
    for o in source.list_offres():
        if not _valide(report, identifiants.OFFRE, o):
            continue
        org = _parent(report, identifiants.OFFRE, o, orgs, o.organisation_source_id, "organisation")
        if org is None:
            continue
        offres[o.source_id] = _upsert(
            OffreEmploi, report, o.source_id, now, organisation=org, **_valeurs_offre(o, refs)
        )

    exclus = _ExclusionsSync(Exclusions(TypeObjet.CANDIDAT), Exclusions(TypeObjet.CANDIDATURE))
    candidats = {}
    for c in _lister(source.list_candidats, since):
        if not _valide(report, identifiants.CANDIDAT, c):
            continue
        if exclus.candidats.contient(c.source_id) or exclus.reverifier(
            report, exclus.candidats, c.source_id
        ):
            # KAN-22 : candidat purgé ou supprimé, jamais réimporté (sauf nouvelle candidature).
            report.exclusions["candidats"] += 1
            exclus.dtos_candidats[c.source_id] = c
            continue
        data = asdict(c)
        data.pop("source_id")
        # Règle 38 : sexe et région ne sont plus alimentés (vidés à chaque synchronisation).
        candidats[c.source_id] = _upsert(
            Candidat, report, c.source_id, now, **data, sexe="", region=""
        )

    candidatures = _sync_candidatures(
        source, report, now, candidats, postes, offres, actor, since=since, exclus=exclus
    )
    _sortir_spontanees_ayant_postule(report, now, actor)
    _sync_pieces(source, report, now, candidatures, compute_hashes, since=since)
    if since is None:
        _sync_disparitions(source, report, now, actor, seuil=seuil, forcer=forcer_disparitions)
    else:
        report.disparitions = ETAT_INCREMENTALE
    _relancer_eligibilite(report, candidatures)

    # Lecture IA des pièces nouvelles ou modifiées, mise en file après validation (KAN-41).
    from apps.documents.lecture import lancer_apres_synchronisation

    rapport_lecture = lancer_apres_synchronisation(
        report.pieces_nouvelles_ou_modifiees, actor=actor
    )
    report.lecture_ia_en_file = len(rapport_lecture.en_file) if rapport_lecture else 0

    _programmer_detection(source, report, [c.pk for c in candidatures.values()], actor)
    if declencheur and since is not None and report.sans_changement():
        # KAN-28 : rattrapage ou webhook sans aucun changement, toutes les 15 min au moins :
        # pas d'entrée d'audit (l'exécution reste tracée dans ExecutionSynchronisation).
        # Synchronisations manuelles et complètes : toujours journalisées.
        report.audit_ecrit = False
        return report
    log(
        AuditAction.SYNC,
        actor=actor,
        actor_repr="" if actor else f"synchronisation ({source.name})",
        metadata={
            "source": source.name,
            "mode": "complete" if since is None else "incrementale",
            "declencheur": declencheur or "manuel",
            "created": report.created,
            "updated": report.updated,
            **report.audit_metadata(),
            "detection": report.detection.get("detection", "aucune"),
            "detection_run_id": report.detection.get("run_id"),
        },
    )
    return report


def _sync_pieces(
    source, report: SyncReport, now, candidatures: dict, compute_hashes: bool, since=None
):
    """Pièces (KAN-46, règles 47 à 49).

    - nom **générique** (« Dossier de candidature.pdf », « CV.pdf ») : le nom du fichier au site
      peut contenir la CIN, il n'est ni conservé, ni affiché, ni journalisé ;
    - CV versionné : quand la source renvoie une nouvelle version du CV d'une candidature, la
      précédente est marquée ``remplacee_le`` (jamais supprimée) ;
    - seules les pièces **courantes** nouvelles ou modifiées sont lues par l'IA (KAN-41).
    """
    refusees = report.refuses_bruts
    anciennes_empreintes = dict(Piece.objects.values_list("source_id", "sha256"))
    anciennes_tailles = dict(Piece.objects.values_list("source_id", "taille"))
    cv_courants: dict[int, set[str]] = {}
    ecarts_empreinte: dict[str, tuple[str, str]] = {}
    for f in _lister(source.list_pieces, since):
        if not _valide(report, identifiants.PIECE, f):
            continue
        if f.candidature_source_id in refusees or f.candidature_source_id not in candidatures:
            # Pièce d'une candidature refusée (règle 12) : non importée, comptée.
            report.pieces_ignorees.append(f.source_id)
            continue
        candidature = candidatures[f.candidature_source_id]
        if not source.cle_autorisee(f.storage_key):
            # Règle 78 : clé hors de la liste blanche (photo, fichier temporaire, caractère
            # refusé…) : non importée ni lue, comptée à part et signalée par une anomalie sur
            # la candidature (KAN-27) ; la clé n'est jamais journalisée.
            report.pieces_cle_refusee.append(f.source_id)
            _signaler_cle_refusee(source, candidature, f)
            continue
        values = {
            "candidature": candidature,
            "type": f.type,
            "nom_fichier": correspondance.nom_affiche_piece(f.type, f.nom_fichier),
            "storage_key": f.storage_key,
            "content_type": f.content_type,
            "recue_le": f.recue_le,
            "remplacee_le": None,
        }
        content = None
        if compute_hashes:
            # Lecture à la demande : seule l'empreinte est conservée, pas le fichier. La clé de
            # stockage (qui peut contenir la CIN) n'apparaît jamais dans le message d'erreur.
            try:
                content = lire_piece(source, f.storage_key, max_bytes=settings.PIECE_SYNC_MAX_BYTES)
            except PieceTooLarge as exc:
                # KAN-36 : importée sans empreinte (taille si connue), la synchronisation
                # continue ; la visionneuse et la lecture IA la refusent d'après sa taille.
                report.pieces_trop_volumineuses.append(f.source_id)
                initiale = (anciennes_empreintes.get(f.source_id) or "").strip().lower()
                if not initiale:
                    if exc.size is not None:
                        values["taille"] = exc.size
                elif exc.size is not None and exc.size != anciennes_tailles.get(f.source_id):
                    # KAN-35 : pièce déjà empreinte, devenue trop volumineuse (taille changée,
                    # donc contenu changé). Empreinte et taille initiales conservées ; l'écart
                    # est signalé sans lire le fichier.
                    ecarts_empreinte[f.source_id] = (
                        initiale,
                        f"non calculée (pièce de {exc.size} octets, au-delà de la limite)",
                    )
            except Exception as exc:  # noqa: BLE001 — erreur de la source, quelle qu'elle soit
                raise SyncError(
                    f"Pièce {f.source_id} : lecture impossible ({type(exc).__name__})."
                ) from None
        if content is not None:
            constatee = hashlib.sha256(content).hexdigest()
            initiale = (anciennes_empreintes.get(f.source_id) or "").strip().lower()
            if initiale and initiale != constatee:
                # KAN-35 : même pièce, contenu différent. L'empreinte (et la taille) initiales
                # sont conservées ; l'écart devient une anomalie, jamais un écrasement.
                ecarts_empreinte[f.source_id] = (initiale, constatee)
            else:
                values["sha256"] = constatee
                values["taille"] = len(content)
            del content
        piece = _upsert(Piece, report, f.source_id, now, **values)
        if f.type == Piece.Type.CV and f.source_id.startswith(f"{f.candidature_source_id}-cv-"):
            cv_courants.setdefault(candidature.pk, set()).add(f.source_id)
        if f.source_id in ecarts_empreinte:
            _signaler_empreinte_differente(source, report, piece, *ecarts_empreinte[f.source_id])
        elif f.source_id not in anciennes_empreintes or (
            "sha256" in values
            and (anciennes_empreintes[f.source_id] or "").strip().lower() != values["sha256"]
        ):
            report.pieces_nouvelles_ou_modifiees.append(piece.pk)
    # Règle 48 : versions précédentes du CV des candidatures dont la source a renvoyé le CV.
    for candidature_id, courants in cv_courants.items():
        source_id = next(s for s in courants).rsplit("-cv-", 1)[0]
        remplacees = Piece.objects.filter(
            candidature_id=candidature_id,
            type=Piece.Type.CV,
            source_id__startswith=f"{source_id}-cv-",
            remplacee_le__isnull=True,
        ).exclude(source_id__in=courants)
        ids = list(remplacees.values_list("pk", flat=True))
        if ids:
            Piece.objects.filter(pk__in=ids).update(remplacee_le=now, source_synced_at=now)
            report.cv_remplaces += len(ids)
            report.cv_remplaces_detail.extend(ids)
    # Règle 67, limitée aux anciennes pièces séparées (``-ancien-``, migration du lot 1) : le
    # site ne les connaît plus ; elles sont marquées absentes (jamais supprimées) et ne sont
    # plus courantes (règle 49).
    report.pieces_anciennes_retirees += Piece.objects.filter(
        candidature__in=list(candidatures.values()),
        source_id__contains="-ancien-",
        absente_du_site_le__isnull=True,
    ).update(absente_du_site_le=now, source_synced_at=now)


# KAN-50 : description stockée toujours en français (libellé du type de pièce compris).
@en_langue_de_stockage
def _signaler_cle_refusee(source, candidature: Candidature, f) -> None:
    """KAN-27 : anomalie « pièce présente mais illisible (emplacement non autorisé) », une par
    pièce du site (clé d'idempotence sans donnée du site : empreinte de l'identifiant). Ni la
    clé de stockage, ni le nom du fichier, ni l'identifiant du site ne sont enregistrés."""
    from apps.evaluation.models import Anomalie

    cle = "piece_cle_refusee:" + hashlib.sha256(f.source_id.encode()).hexdigest()[:24]
    anomalie, creee = Anomalie.objects.get_or_create(
        candidature=candidature,
        cle=cle,
        defaults={
            "type": Anomalie.Type.PIECE_EMPLACEMENT_NON_AUTORISE,
            "gravite": Anomalie.Gravite.MOYENNE,
            "description": (
                "Une pièce de type « "
                + str(Piece.Type(f.type).label if f.type in Piece.Type.values else f.type)
                + " » est présente sur le site mais n’a pas été importée : son emplacement de "
                "stockage n’est pas autorisé à la lecture. À vérifier avec le site."
            ),
            "details": {"type_piece": f.type},
        },
    )
    if not creee:
        return
    log(
        AuditAction.CREATE,
        obj=anomalie,
        actor_repr=f"synchronisation ({source.name})",
        object_repr=f"Anomalie #{anomalie.pk} (Candidature #{candidature.pk})",
        after={"type": anomalie.type, "gravite": anomalie.gravite},
        metadata={"operation": "piece_cle_refusee", "candidature_id": candidature.pk},
    )


def _signaler_empreinte_differente(
    source, report: SyncReport, piece: Piece, initiale: str, constatee: str
) -> None:
    """KAN-35 : anomalie ``empreinte_differente`` (une par empreinte constatée, service commun
    à la visionneuse et à la lecture IA) et, à sa création, entrée d'audit avant / après
    limitée aux empreintes. La pièce n'est pas relue par l'IA."""
    from apps.recruitment import pieces as pieces_service

    report.empreintes_differentes.append(piece.pk)
    controle = pieces_service.ControleEmpreinte("differente", initiale, constatee)
    anomalie = pieces_service.signaler_empreinte_differente(piece, controle, None)
    if anomalie is None:  # déjà signalée (synchronisation précédente, visionneuse, lecture)
        return
    log(
        AuditAction.UPDATE,
        actor_repr=f"synchronisation ({source.name})",
        obj=piece,
        object_repr=f"Pièce #{piece.pk} (Candidature #{piece.candidature_id})",
        before={"sha256": initiale},
        after={"sha256": constatee},
        metadata={
            "operation": "empreinte_differente",
            "piece_id": piece.pk,
            "candidature_id": piece.candidature_id,
            "anomalie_id": anomalie.pk,
            "empreinte_conservee": True,
        },
    )


def _relancer_eligibilite(report: SyncReport, candidatures: dict) -> None:
    """Règle 46 : après une modification à la source, le moteur est relancé pour une
    candidature déjà évaluée **sans** décision humaine ; jamais après une décision."""
    from apps.evaluation.models import Decision, VerificationEligibilite
    from apps.evaluation.services import run_eligibility

    ids = report.dossiers_modifies_source
    if not ids:
        return
    decidees = set(
        Decision.objects.filter(candidature_id__in=ids).values_list("candidature_id", flat=True)
    )
    evaluees = set(
        VerificationEligibilite.objects.filter(candidature_id__in=ids).values_list(
            "candidature_id", flat=True
        )
    )
    par_pk = {c.pk: c for c in candidatures.values()}
    for pk in ids:
        c = par_pk.get(pk)
        if c is None or pk in decidees or pk not in evaluees or c.est_spontanee:
            continue
        run_eligibility(c)
        report.eligibilite_relancee.append(pk)


def _diff_donnees(avant: dict, apres: dict) -> tuple[dict, dict]:
    """Avant / après des seules clés modifiées des données déclarées (jamais l'identité)."""
    avant, apres = avant or {}, apres or {}
    cles = sorted(k for k in set(avant) | set(apres) if avant.get(k) != apres.get(k))
    return {k: avant.get(k) for k in cles}, {k: apres.get(k) for k in cles}


def _programmer_detection(source, report: SyncReport, candidature_ids, actor) -> None:
    """Détection des anomalies en tâche Celery à la validation de la synchronisation (KAN-42,
    règle 22, Q14). Rien n'est mis en file si la synchronisation est annulée ; un échec de mise
    en file ne fait jamais échouer la synchronisation : une entrée ``sync`` complémentaire porte
    alors ``detection = "non_lancee"`` (le journal étant en ajout seul)."""
    from apps.evaluation.anomalies.declencheurs import NON_LANCEE, planifier_detection

    if not candidature_ids:
        return

    def rappel(etat: dict) -> None:
        report.detection = etat
        if etat["detection"] == NON_LANCEE:
            log(
                AuditAction.SYNC,
                actor=actor,
                actor_repr="" if actor else f"synchronisation ({source.name})",
                metadata={
                    "source": source.name,
                    "detection": NON_LANCEE,
                    "detection_run_id": etat["run_id"],
                    "erreur": etat.get("erreur", ""),
                    "candidatures": len(candidature_ids),
                },
            )

    run_id = planifier_detection(candidature_ids, declencheur="sync", rappel=rappel)
    report.detection = {"detection": "programmee", "run_id": run_id}


@dataclass
class _ExclusionsSync:
    """Exclusions chargées une fois par synchronisation (KAN-22, règles 17 à 20)."""

    candidats: Exclusions
    candidatures: Exclusions
    dtos_candidats: dict = field(default_factory=dict)
    #: Candidats réimportés pour une nouvelle candidature : exclusion levée seulement si une
    #: candidature est effectivement créée (:meth:`finaliser`).
    levees_en_attente: dict = field(default_factory=dict)

    def reverifier(self, report, exclusions: Exclusions, source_id) -> bool:
        """Revérification en base juste avant l'import (exclusion ajoutée après le
        chargement de l'index : impossible sous le verrou commun, contrôlé quand même)."""
        if exclusions.en_base(source_id):
            report.exclusions["detectees_a_la_reverification"] += 1
            return True
        return False

    def candidat_exclu(self, report, now, candidats, a, existantes) -> bool:
        """Vrai si la candidature ``a`` vise un candidat exclu et doit être ignorée.

        Une **nouvelle** candidature déposée après l'exclusion (nouvelle démarche de la
        personne) fait réimporter le candidat depuis la source ; l'exclusion n'est levée
        qu'une fois la candidature créée."""
        date_exclusion = self.candidats.date(a.candidat_source_id)
        if date_exclusion is None:
            return False
        nouvelle = (
            a.source_id not in existantes
            and a.date_candidature is not None
            and a.date_candidature > date_exclusion
        )
        if not nouvelle:
            report.exclusions["candidatures_candidat_exclu"] += 1
            return True
        if a.candidat_source_id in self.levees_en_attente:
            return False
        dto = self.dtos_candidats.get(a.candidat_source_id)
        if dto is None:
            # Synchronisation incrémentale : le profil du candidat exclu n'est pas dans le
            # lot. Signalé ; la prochaine synchronisation complète importera la candidature.
            report.exclusions["nouvelles_candidatures_en_attente"] += 1
            return True
        data = asdict(dto)
        data.pop("source_id")
        candidats[a.candidat_source_id] = _upsert(
            Candidat, report, dto.source_id, now, **data, sexe="", region=""
        )
        self.levees_en_attente[a.candidat_source_id] = candidats[a.candidat_source_id]
        return False

    def finaliser(self, report, candidats) -> None:
        """Lève l'exclusion des candidats qui ont reçu une candidature ; retire ceux qui n'en
        ont finalement aucune (candidature refusée) : ils restent exclus."""
        for source_id, candidat in self.levees_en_attente.items():
            if Candidature.objects.filter(candidat=candidat).exists():
                self.candidats.lever(source_id)
                report.exclusions["levees"] += 1
            else:
                Candidat.objects.filter(pk=candidat.pk, candidatures__isnull=True).delete()
                candidats.pop(source_id, None)
                report.exclusions["levees_annulees"] += 1
        self.levees_en_attente.clear()


def _sync_candidatures(
    source, report, now, candidats, postes, offres, actor=None, since=None, exclus=None
) -> dict[str, Candidature]:
    """Import des candidatures (KAN-39, règles 11 à 16).

    - le type est explicite (ou déduit d'une cible, jamais « spontanée » par défaut) ; un DTO
      incohérent est refusé et compté ; s'il concerne une candidature déjà importée, il compte
      aussi comme conflit (règle 14 bis) ;
    - une cible inconnue fait échouer la synchronisation (comportement inchangé, règle 13) ;
    - le type, la cible et le statut d'une candidature existante ne sont jamais modifiés : un
      changement à la source est compté comme conflit (règle 14) ;
    - les souhaits d'une candidature spontanée sont créés ou mis à jour (règle 15) ;
    - KAN-46 : données illisibles (règle 45) et second dépôt du même compte au même poste
      (règle 30) refusés sans faire échouer la synchronisation ; plusieurs postes d'un même
      concours toujours importés (règle 31) ; modification à la source tracée (règle 46) ;
    - KAN-46, lot 3 : une spontanée n'est importée que si le compte n'a jamais postulé (règle
      54, refus ``a_deja_postule``) ; une spontanée figée (``a_postule``) n'est plus mise à jour
      (règle 56) ; une spontanée sortie pour CV retiré réintègre le périmètre quand la source la
      renvoie (règle 57) ; date de mise à jour du profil (règle 63).
    """
    from apps.evaluation.models import Decision

    # Spontanées en dernier : les candidatures de concours et d'offre du même lot sont alors
    # connues (« a déjà postulé », règle 54).
    dtos = sorted(_lister(source.list_candidatures, since), key=lambda a: a.type == SPONTANEE)
    ids = [a.source_id for a in dtos if a.source_id]
    existantes = {c.source_id: c for c in Candidature.objects.filter(source_id__in=ids)}
    # Dépôts déjà en base par (candidat, poste) : une requête (règle 30).
    deja_par_poste = {
        (cand, poste): sid
        for cand, poste, sid in Candidature.objects.filter(
            poste_concours__in=list(postes.values())
        ).values_list("candidat_id", "poste_concours_id", "source_id")
    }
    decidees = set(
        Decision.objects.filter(candidature__source_id__in=ids).values_list(
            "candidature__source_id", flat=True
        )
    )
    result: dict[str, Candidature] = {}
    ont_postule: set[int] | None = None
    for a in dtos:
        if not identifiants.valider_source_id(identifiants.CANDIDATURE, a.source_id):
            report.refuser_candidature(a.source_id, IDENTIFIANT_INVALIDE)
            continue
        if exclus is not None and exclus.candidatures.contient(a.source_id):
            # KAN-22 : candidature purgée ou supprimée, jamais réimportée.
            report.exclusions["candidatures"] += 1
            continue
        if a.refus or a.donnees_declarees is None:
            report.refuser_candidature(a.source_id, a.refus or correspondance.DONNEES_ILLISIBLES)
            continue
        parents = {a.candidat_source_id, a.poste_source_id, a.offre_source_id} - {None, ""}
        if parents & report.refuses_bruts:
            report.refuser_candidature(a.source_id, PARENT_REFUSE)
            continue
        resolu = spontanees.resoudre_type(a)
        if resolu.refus:
            report.refuser_candidature(a.source_id, resolu.refus)
            deja = existantes.get(a.source_id)
            if deja is not None:
                # DTO devenu incohérent pour une candidature déjà importée : refusé (rien n'est
                # modifié) ET compté comme conflit, pour qu'un humain le voie dans l'audit.
                report.conflits_type.append(
                    {
                        "candidature_id": deja.pk,
                        "source_id": a.source_id,
                        "motif": "dto_incoherent",
                    }
                )
            continue
        type_ = resolu.type
        poste = offre = None
        if type_ == spontanees.CONCOURS:
            poste = postes.get(a.poste_source_id)
            if poste is None:
                raise SyncError(
                    f"Candidature {a.source_id} : poste {a.poste_source_id} inconnu de la source."
                )
        elif type_ == spontanees.OFFRE:
            offre = offres.get(a.offre_source_id)
            if offre is None:
                raise SyncError(
                    f"Candidature {a.source_id} : offre {a.offre_source_id} inconnue de la source."
                )
        if exclus is not None and exclus.candidat_exclu(report, now, candidats, a, existantes):
            continue
        candidat = candidats.get(a.candidat_source_id)
        if candidat is None and since is not None and a.candidat_source_id:
            # Synchronisation incrémentale : un compte existant qui postule sans modifier son
            # profil n'est pas dans le lot des candidats (``updated_at > since``) ; on se
            # rabat sur le candidat déjà importé.
            candidat = Candidat.objects.filter(source_id=a.candidat_source_id).first()
            if candidat is not None:
                candidats[a.candidat_source_id] = candidat
        if candidat is None:
            raise SyncError(
                f"Candidature {a.source_id} : candidat {a.candidat_source_id} inconnu de la source."
            )
        if poste is not None:
            autre = deja_par_poste.setdefault((candidat.pk, poste.pk), a.source_id)
            if autre != a.source_id:
                report.refuser_candidature(a.source_id, DOUBLON_POSTE)
                continue

        obj = existantes.get(a.source_id)
        created = obj is None
        details = None
        if type_ == SPONTANEE:
            if ont_postule is None:
                ont_postule = _candidats_ayant_postule([c.pk for c in candidats.values()])
            if created and candidat.pk in ont_postule:
                # Règle 54 : le compte a déjà postulé (même à une offre supprimée depuis).
                report.refuser_candidature(a.source_id, spontanees.REFUS_A_DEJA_POSTULE)
                continue
            if not created and obj.type == SPONTANEE:
                if obj.motif_hors_perimetre == Candidature.MotifHorsPerimetre.A_POSTULE:
                    report.spontanees["figees_ignorees"] += 1  # figée, définitivement (règle 56)
                    continue
                if candidat.pk in ont_postule:
                    # Sortie marquée après l'import (``_sortir_spontanees_ayant_postule``) ; le
                    # dossier n'est plus mis à jour.
                    continue
                if obj.motif_hors_perimetre == Candidature.MotifHorsPerimetre.CV_RETIRE:
                    _reintegrer(obj, report, now, actor)
            details = spontanees.valeurs_details(a)
        empreinte = a.empreinte_source or correspondance.empreinte_donnees(a.donnees_declarees)
        if details is not None:
            empreinte = spontanees.empreinte_profil(empreinte, details)
        modifiee = (
            not created
            and bool(obj.empreinte_source)
            and obj.empreinte_source != empreinte
            and obj.type != SPONTANEE  # profil mis à jour sur place : règle 63, pas 46
        )
        profil_modifie = (
            not created
            and obj.type == SPONTANEE
            and bool(obj.empreinte_source)
            and obj.empreinte_source != empreinte
        )
        avant_donnees = obj.donnees_declarees if modifiee else None
        if (
            created
            and exclus is not None
            and exclus.reverifier(report, exclus.candidatures, a.source_id)
        ):
            # KAN-22 : revérification en base juste avant la création.
            report.exclusions["candidatures"] += 1
            continue
        if created:
            obj = Candidature(source_id=a.source_id, type=type_, poste_concours=poste, offre=offre)
        elif (obj.type, obj.poste_concours_id, obj.offre_id) != (
            type_,
            poste.pk if poste else None,
            offre.pk if offre else None,
        ):
            # Règle 14 : la candidature de l'application reste inchangée (type, cible, statut,
            # décisions) ; traitement humain (QS5).
            report.conflits_type.append({"candidature_id": obj.pk, "source_id": a.source_id})
        obj.candidat = candidat
        obj.date_candidature = a.date_candidature
        obj.donnees_declarees = a.donnees_declarees
        obj.empreinte_source = empreinte
        obj.source_synced_at = now
        if modifiee:
            # Règle 46 : le site reste la source ; la modification est signalée (anomalie
            # ``dossier_modifie_source``), jamais le statut ni une décision.
            obj.modifiee_source_le = now
            obj.modifiee_source_apres_decision = a.source_id in decidees
        if created:
            obj.save()
        else:
            obj.save(
                update_fields=[
                    "candidat",
                    "date_candidature",
                    "donnees_declarees",
                    "empreinte_source",
                    "modifiee_source_le",
                    "modifiee_source_apres_decision",
                    "source_synced_at",
                    "updated_at",
                ]
            )
        if modifiee:
            avant, apres = _diff_donnees(avant_donnees, a.donnees_declarees)
            log(
                AuditAction.UPDATE,
                actor=actor,
                actor_repr="" if actor else ACTEUR_SYNC,
                obj=obj,
                object_repr=f"Candidature #{obj.pk}",
                before={"donnees_declarees": avant},
                after={"donnees_declarees": apres},
                metadata={
                    "operation": "dossier_modifie_source",
                    "candidature_id": obj.pk,
                    "source_id": obj.source_id,
                    "apres_decision": obj.modifiee_source_apres_decision,
                },
            )
            report.dossiers_modifies_source.append(obj.pk)
        report.count("Candidature", created)
        report.candidatures_par_type[obj.type]["created" if created else "updated"] += 1

        if obj.type == spontanees.SPONTANEE:
            if type_ == spontanees.SPONTANEE:
                _enregistrer_details(obj, details, a.date_mise_a_jour, profil_modifie, now)
            elif a.souhaits is not None:
                DetailsSpontanee.objects.update_or_create(
                    candidature=obj,
                    defaults=spontanees.valeurs_souhaits(a.souhaits, a.date_mise_a_jour),
                )
        elif a.souhaits is not None:
            # Règle 12 : souhaits ignorés pour une candidature qui n'est pas spontanée.
            report.souhaits_ignores.append(a.source_id)
        result[a.source_id] = obj
    if exclus is not None:
        exclus.finaliser(report, candidats)
    return result


# --------------------------------------------------------------------------------------
# KAN-46, lot 3 : périmètre des candidatures spontanées (règles 54 à 57, 63)
# --------------------------------------------------------------------------------------

SPONTANEE = Candidature.Type.SPONTANEE
MOTIF_A_POSTULE = Candidature.MotifHorsPerimetre.A_POSTULE
MOTIF_CV_RETIRE = Candidature.MotifHorsPerimetre.CV_RETIRE


def _iso(valeur) -> str | None:
    return valeur.isoformat() if valeur else None


def _candidats_ayant_postule(candidat_ids) -> set[int]:
    """Candidats ayant une candidature de concours ou d'offre connue de l'application (une
    requête)."""
    return set(
        Candidature.objects.filter(candidat_id__in=list(candidat_ids))
        .exclude(type=SPONTANEE)
        .values_list("candidat_id", flat=True)
    )


def _enregistrer_details(obj, details: dict, maj_source, profil_modifie: bool, now) -> None:
    """Détails d'une spontanée ; ``mise_a_jour_source_le`` = plus récente des dates : mise à jour
    du profil au site, date de la synchronisation qui a constaté un changement d'empreinte (le
    site ne date pas les sous-listes), valeur déjà connue (règle 63)."""
    precedente = (
        DetailsSpontanee.objects.filter(candidature=obj)
        .values_list("mise_a_jour_source_le", flat=True)
        .first()
    )
    dates = [d for d in (maj_source, precedente, now if profil_modifie else None) if d]
    DetailsSpontanee.objects.update_or_create(
        candidature=obj,
        defaults={**details, "mise_a_jour_source_le": max(dates) if dates else None},
    )


def _journaliser_marque(obj, operation: str, avant: dict, apres: dict, actor, **metadata) -> None:
    """Entrée ``update`` d'une marque posée ou levée par la synchronisation (sans nom)."""
    nom = type(obj).__name__
    libelle = {"Candidature": "Candidature", "Candidat": "Candidat", "Piece": "Pièce"}[nom]
    log(
        AuditAction.UPDATE,
        actor=actor,
        actor_repr="" if actor else ACTEUR_SYNC,
        obj=obj,
        object_repr=f"{libelle} #{obj.pk}",
        before=avant,
        after=apres,
        metadata={"operation": operation, "source_id": obj.source_id, **metadata},
    )


def _marquer_hors_perimetre(obj: Candidature, motif: str, report, now, actor) -> None:
    avant = {
        "hors_perimetre_le": _iso(obj.hors_perimetre_le),
        "motif_hors_perimetre": obj.motif_hors_perimetre,
    }
    obj.hors_perimetre_le = now
    obj.motif_hors_perimetre = motif
    obj.save(update_fields=["hors_perimetre_le", "motif_hors_perimetre", "updated_at"])
    _journaliser_marque(
        obj,
        "sortie_perimetre",
        avant,
        {"hors_perimetre_le": _iso(now), "motif_hors_perimetre": motif},
        actor,
        candidature_id=obj.pk,
        statut=obj.statut,  # conservé tel quel (règle 56)
    )
    cle = "sorties_a_postule" if motif == MOTIF_A_POSTULE else "sorties_cv_retire"
    report.spontanees[cle] += 1


def _reintegrer(obj: Candidature, report, now, actor) -> None:
    """Règle 57 : un CV de nouveau déposé, compte n'ayant jamais postulé : marque levée,
    décisions antérieures conservées et de nouveau applicables."""
    avant = {
        "hors_perimetre_le": _iso(obj.hors_perimetre_le),
        "motif_hors_perimetre": obj.motif_hors_perimetre,
    }
    obj.hors_perimetre_le = None
    obj.motif_hors_perimetre = ""
    obj.save(update_fields=["hors_perimetre_le", "motif_hors_perimetre", "updated_at"])
    _journaliser_marque(
        obj,
        "reintegration_perimetre",
        avant,
        {"hors_perimetre_le": None, "motif_hors_perimetre": ""},
        actor,
        candidature_id=obj.pk,
    )
    report.spontanees["reintegrees"] += 1


def _sortir_spontanees_ayant_postule(report, now, actor) -> None:
    """Règle 56 : toute spontanée encore dans le périmètre dont le compte a une candidature de
    concours ou d'offre connue de l'application en sort, définitivement (y compris lors d'une
    synchronisation incrémentale : le dépôt est un fait positif). Ni suppression ni
    transformation ; statut et décisions conservés ; aucune décision automatique. Une spontanée
    sortie pour CV retiré dont le compte postule passe au motif définitif ``a_postule``."""
    autres = Candidature.objects.filter(candidat=OuterRef("candidat")).exclude(type=SPONTANEE)
    for obj in (
        Candidature.objects.filter(type=SPONTANEE)
        .filter(Q(hors_perimetre_le__isnull=True) | Q(motif_hors_perimetre=MOTIF_CV_RETIRE))
        .filter(Exists(autres))
        .order_by("pk")
    ):
        _marquer_hors_perimetre(obj, MOTIF_A_POSTULE, report, now, actor)


# --------------------------------------------------------------------------------------
# KAN-46, lot 3 : retraits et suppressions (règles 65 à 71)
# --------------------------------------------------------------------------------------

MOTIF_SUPPRIMEE = Candidature.MotifAbsence.SUPPRIMEE
MOTIF_COMPTE_SUPPRIME = Candidature.MotifAbsence.COMPTE_SUPPRIME
MOTIF_COMPTE_DESACTIVE = Candidature.MotifAbsence.COMPTE_DESACTIVE


def _garde_fou(importes: int, presents: int, a_marquer: int, seuil: int, forcer: bool) -> str:
    """État du contrôle d'un type d'objet (règle 71) : suspendu si la source ne renvoie rien
    alors que l'application contient des objets importés, ou si la proportion d'objets qui
    disparaîtraient dépasse le seuil ; ``forcer`` (décision humaine) passe outre."""
    if not importes or not a_marquer:
        return ETAT_APPLIQUEES
    if presents == 0 or a_marquer * 100 > seuil * importes:
        return ETAT_FORCEES if forcer else ETAT_SUSPENDUES
    return ETAT_APPLIQUEES


def _motif_absence_attendu(c: Candidature, ids) -> str:
    """Motif d'absence d'une candidature d'après les identifiants présents ; ``""`` si présente.
    Un compte supprimé prime sur un compte désactivé, lui-même sur une suppression seule."""
    compte = c.candidat.source_id
    if compte and compte not in ids.comptes:
        return MOTIF_COMPTE_SUPPRIME
    if compte and compte in ids.comptes_desactives:
        return MOTIF_COMPTE_DESACTIVE
    if c.type == SPONTANEE:
        # Un profil hors du périmètre (sans CV, compte ayant postulé) existe toujours au site.
        present = c.source_id in ids.candidatures or c.source_id in ids.profils
    else:
        present = c.source_id in ids.candidatures
    return "" if present else MOTIF_SUPPRIMEE


def _sync_disparitions(source, report: SyncReport, now, actor, *, seuil: int, forcer: bool):
    """Comparaison des identifiants à chaque synchronisation complète (règles 65 à 71).

    Rien n'est jamais supprimé : marque posée (absence, CV retiré) ou levée (réapparition),
    une entrée d'audit ``update`` par objet. Garde-fou par type d'objet (règle 71).
    """
    ids = source.list_identifiants()
    if ids is None:
        report.disparitions = ETAT_NON_VERIFIEES
        return
    # Présence vérifiée (règle 68) : candidatures vues dans les identifiants du site (une
    # spontanée hors du périmètre l'est par son profil). Horodatage technique, sans audit.
    Candidature.objects.filter(source_id__in=list(ids.candidatures | ids.profils)).update(
        presence_verifiee_le=now
    )
    etats = {
        "candidatures": _disparitions_candidatures(ids, report, now, actor, seuil, forcer),
        "spontanees_cv_retire": _sorties_cv_retire(ids, report, now, actor, seuil, forcer),
        "candidats": _disparitions_candidats(ids, report, now, actor, seuil, forcer),
        "pieces": _disparitions_pieces(ids, report, now, actor, seuil, forcer),
    }
    if ETAT_SUSPENDUES in etats.values():
        report.disparitions = ETAT_SUSPENDUES
    elif ETAT_FORCEES in etats.values():
        report.disparitions = ETAT_FORCEES
    else:
        report.disparitions = ETAT_APPLIQUEES


def _detail(report, type_: str, importes: int, a_marquer: int, etat: str) -> dict:
    detail = {"etat": etat, "importes": importes, "a_marquer": a_marquer, "marques": 0, "levees": 0}
    report.disparitions_detail[type_] = detail
    return detail


def _disparitions_candidatures(ids, report, now, actor, seuil, forcer) -> str:
    candidatures = list(
        Candidature.objects.exclude(source_id="").select_related("candidat").order_by("pk")
    )
    a_marquer, a_lever = [], []
    for c in candidatures:
        motif = _motif_absence_attendu(c, ids)
        if motif and motif != c.motif_absence:
            a_marquer.append((c, motif))
        elif not motif and c.absente_du_site_le is not None:
            a_lever.append(c)
    nouvelles = sum(1 for c, _m in a_marquer if c.absente_du_site_le is None)
    etat = _garde_fou(len(candidatures), len(ids.candidatures), nouvelles, seuil, forcer)
    detail = _detail(report, "candidatures", len(candidatures), nouvelles, etat)
    if etat == ETAT_SUSPENDUES:
        return etat
    for c, motif in a_marquer:
        avant = {"absente_du_site_le": _iso(c.absente_du_site_le), "motif_absence": c.motif_absence}
        c.absente_du_site_le = c.absente_du_site_le or now
        c.motif_absence = motif
        c.save(update_fields=["absente_du_site_le", "motif_absence", "updated_at"])
        apres = {"absente_du_site_le": _iso(c.absente_du_site_le), "motif_absence": motif}
        _journaliser_marque(c, "absence_site", avant, apres, actor, candidature_id=c.pk)
        report.absences_detail.append({"source_id": c.source_id, "motif": str(motif)})
        detail["marques"] += 1
    for c in a_lever:
        avant = {"absente_du_site_le": _iso(c.absente_du_site_le), "motif_absence": c.motif_absence}
        c.absente_du_site_le = None
        c.motif_absence = ""
        c.save(update_fields=["absente_du_site_le", "motif_absence", "updated_at"])
        apres = {"absente_du_site_le": None, "motif_absence": ""}
        _journaliser_marque(c, "reapparition_site", avant, apres, actor, candidature_id=c.pk)
        report.absences_detail.append({"source_id": c.source_id, "motif": "reapparue"})
        detail["levees"] += 1
    return etat


#: En dessous de cet effectif de spontanées dans le périmètre, seule la règle de l'ensemble
#: vide s'applique au contrôle des sorties « CV retiré » (une proportion n'a pas de sens sur
#: quelques dossiers : 1 sur 3 dépasserait déjà le seuil).
EFFECTIF_MIN_PROPORTION_SPONTANEES = 10


def _sorties_cv_retire(ids, report, now, actor, seuil, forcer) -> str:
    """Sorties « CV retiré » (règle 57) soumises à leur propre garde-fou (règle 71).

    Une source qui omettrait les ``CP-`` de ``candidatures`` tout en renvoyant les profils
    sortirait toutes les spontanées du périmètre : contrôle propre aux spontanées, sur leur
    effectif dans le périmètre, au même seuil ; ensemble vide (aucun ``CP-`` présent) toujours
    suspendu ; ``forcer`` (décision humaine) passe outre.
    """
    perimetre = list(
        Candidature.objects.filter(type=SPONTANEE, hors_perimetre_le__isnull=True)
        .exclude(source_id="")
        .select_related("candidat")
        .order_by("pk")
    )
    cv_retires = [
        c
        for c in perimetre
        if not _motif_absence_attendu(c, ids)
        and c.source_id not in ids.candidatures
        and c.source_id in ids.profils
    ]
    presents = sum(1 for i in ids.candidatures if i.startswith("CP-"))
    if len(perimetre) < EFFECTIF_MIN_PROPORTION_SPONTANEES and presents and cv_retires:
        etat = ETAT_APPLIQUEES
    else:
        etat = _garde_fou(len(perimetre), presents, len(cv_retires), seuil, forcer)
    detail = _detail(report, "spontanees_cv_retire", len(perimetre), len(cv_retires), etat)
    if etat == ETAT_SUSPENDUES:
        return etat
    for c in cv_retires:
        _marquer_hors_perimetre(c, MOTIF_CV_RETIRE, report, now, actor)
        detail["marques"] += 1
    return etat


def _disparitions_candidats(ids, report, now, actor, seuil, forcer) -> str:
    candidats = list(Candidat.objects.exclude(source_id="").order_by("pk"))
    changements = []
    nouvelles = 0
    for c in candidats:
        absent = c.source_id not in ids.comptes
        desactive = not absent and c.source_id in ids.comptes_desactives
        cible = (
            (c.compte_absent_le or now) if absent else None,
            (c.compte_desactive_le or now) if desactive else None,
        )
        if cible != (c.compte_absent_le, c.compte_desactive_le):
            changements.append((c, cible))
            nouvelles += (absent and c.compte_absent_le is None) or (
                desactive and c.compte_desactive_le is None
            )
    etat = _garde_fou(len(candidats), len(ids.comptes), nouvelles, seuil, forcer)
    detail = _detail(report, "candidats", len(candidats), nouvelles, etat)
    if etat == ETAT_SUSPENDUES:
        return etat
    for c, (absent_le, desactive_le) in changements:
        avant = {
            "compte_absent_le": _iso(c.compte_absent_le),
            "compte_desactive_le": _iso(c.compte_desactive_le),
        }
        leve = absent_le is None and desactive_le is None
        c.compte_absent_le, c.compte_desactive_le = absent_le, desactive_le
        # ``save`` recalculerait les clés : mise à jour ciblée des seules marques.
        Candidat.objects.filter(pk=c.pk).update(
            compte_absent_le=absent_le, compte_desactive_le=desactive_le, updated_at=now
        )
        apres = {"compte_absent_le": _iso(absent_le), "compte_desactive_le": _iso(desactive_le)}
        operation = "reapparition_site" if leve else "absence_site"
        _journaliser_marque(c, operation, avant, apres, actor, candidat_id=c.pk)
        detail["levees" if leve else "marques"] += 1
    return etat


def _disparitions_pieces(ids, report, now, actor, seuil, forcer) -> str:
    """Pièces courantes disparues du site. Exclues : versions remplacées (règle 48), anciennes
    pièces séparées (``-ancien-``, marquées par ``_sync_pieces``) et pièces d'une spontanée
    figée (dossier figé à sa sortie du périmètre, règle 56)."""
    pieces = list(
        Piece.objects.exclude(source_id="")
        .exclude(source_id__contains="-ancien-")
        .filter(remplacee_le__isnull=True)
        .exclude(candidature__motif_hors_perimetre=MOTIF_A_POSTULE)
        .order_by("pk")
    )
    a_marquer = [p for p in pieces if p.source_id not in ids.pieces and not p.absente_du_site_le]
    a_lever = [p for p in pieces if p.source_id in ids.pieces and p.absente_du_site_le]
    etat = _garde_fou(len(pieces), len(ids.pieces), len(a_marquer), seuil, forcer)
    detail = _detail(report, "pieces", len(pieces), len(a_marquer), etat)
    if etat == ETAT_SUSPENDUES:
        return etat
    for p in a_marquer:
        Piece.objects.filter(pk=p.pk).update(absente_du_site_le=now, updated_at=now)
        _journaliser_marque(
            p,
            "absence_site",
            {"absente_du_site_le": None},
            {"absente_du_site_le": _iso(now)},
            actor,
            candidature_id=p.candidature_id,
        )
        detail["marques"] += 1
    for p in a_lever:
        avant = {"absente_du_site_le": _iso(p.absente_du_site_le)}
        Piece.objects.filter(pk=p.pk).update(absente_du_site_le=None, updated_at=now)
        _journaliser_marque(
            p,
            "reapparition_site",
            avant,
            {"absente_du_site_le": None},
            actor,
            candidature_id=p.candidature_id,
        )
        detail["levees"] += 1
    return etat
