"""Import idempotent des données d'une ``SiteSource`` vers les modèles de l'application.

La clé de rapprochement est ``source_id``. Le site reste la source de vérité pour les
données importées ; les statuts et évaluations propres à l'application ne sont pas écrasés.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from dataclasses import asdict, dataclass, field

from django.db import transaction
from django.utils import timezone

from apps.audit.models import AuditAction
from apps.audit.services import log
from apps.evaluation.eligibility import referentiels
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
from .base import SiteSource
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
    # KAN-42, règle 22 : état de la détection d'anomalies mise en file après validation
    # (``programmee`` tant que la transaction n'est pas validée ; rapport joint en mode immédiat).
    detection: dict = field(default_factory=dict)
    # KAN-41, règle 18 : pièces créées ou dont l'empreinte a changé (à lire par l'IA).
    pieces_nouvelles_ou_modifiees: list[int] = field(default_factory=list)
    lecture_ia_en_file: int = 0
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
    #: Identifiants bruts refusés (jamais journalisés : un identifiant invalide peut contenir
    #: n'importe quoi), pour écarter les objets qui en dépendent.
    refuses_bruts: set = field(default_factory=set, repr=False)

    def count(self, model: str, created: bool) -> None:
        bucket = self.created if created else self.updated
        bucket[model] = bucket.get(model, 0) + 1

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
            "lecture_ia_en_file": self.lecture_ia_en_file,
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


def _upsert(model, report: SyncReport, source_id: str, now, **values):
    obj, created = model.objects.update_or_create(
        source_id=source_id, defaults={**values, "source_synced_at": now}
    )
    report.count(model.__name__, created)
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


def _finaliser_concours(dtos: dict, concours: dict, crees: set, postes_lus: dict, now) -> None:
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
        obj.date_publication = min(publications) if publications else None
        obj.date_limite = max(limites) if limites else None
        champs = ["date_publication", "date_limite", "updated_at"]
        if source_id in crees or obj.statut in Concours.STATUTS_SYNCHRONISES:
            obj.statut = _statut_concours(dtos[source_id], postes, now)
            champs.append("statut")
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


@transaction.atomic
def sync_from_source(source: SiteSource, *, actor=None, compute_hashes: bool = True) -> SyncReport:
    # Garde-fou (règle 5) : jamais d'import à côté d'objets aux identifiants hérités.
    herites = identifiants_herites_non_migres()
    if herites:
        pluriel = "s" if herites > 1 else ""
        raise SyncError(
            f"{herites} identifiant{pluriel} hérité{pluriel} non migré{pluriel} : appliquer les "
            "migrations avant de synchroniser."
        )
    now = timezone.now()
    report = SyncReport()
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
    _finaliser_concours(concours_dtos, concours, concours_crees, postes, now)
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

    candidats = {}
    for c in source.list_candidats():
        if not _valide(report, identifiants.CANDIDAT, c):
            continue
        data = asdict(c)
        data.pop("source_id")
        # Règle 38 : sexe et région ne sont plus alimentés (vidés à chaque synchronisation).
        candidats[c.source_id] = _upsert(
            Candidat, report, c.source_id, now, **data, sexe="", region=""
        )

    candidatures = _sync_candidatures(source, report, now, candidats, postes, offres, actor)
    _sync_pieces(source, report, now, candidatures, compute_hashes)
    _relancer_eligibilite(report, candidatures)

    # Lecture IA des pièces nouvelles ou modifiées, mise en file après validation (KAN-41).
    from apps.documents.lecture import lancer_apres_synchronisation

    rapport_lecture = lancer_apres_synchronisation(
        report.pieces_nouvelles_ou_modifiees, actor=actor
    )
    report.lecture_ia_en_file = len(rapport_lecture.en_file) if rapport_lecture else 0

    _programmer_detection(source, report, [c.pk for c in candidatures.values()], actor)
    log(
        AuditAction.SYNC,
        actor=actor,
        actor_repr="" if actor else f"synchronisation ({source.name})",
        metadata={
            "source": source.name,
            "created": report.created,
            "updated": report.updated,
            **report.audit_metadata(),
            "detection": report.detection.get("detection", "aucune"),
            "detection_run_id": report.detection.get("run_id"),
        },
    )
    return report


def _sync_pieces(source, report: SyncReport, now, candidatures: dict, compute_hashes: bool):
    """Pièces (KAN-46, règles 47 à 49).

    - nom **générique** (« Dossier de candidature.pdf », « CV.pdf ») : le nom du fichier au site
      peut contenir la CIN, il n'est ni conservé, ni affiché, ni journalisé ;
    - CV versionné : quand la source renvoie une nouvelle version du CV d'une candidature, la
      précédente est marquée ``remplacee_le`` (jamais supprimée) ;
    - seules les pièces **courantes** nouvelles ou modifiées sont lues par l'IA (KAN-41).
    """
    refusees = report.refuses_bruts
    anciennes_empreintes = dict(Piece.objects.values_list("source_id", "sha256"))
    cv_courants: dict[int, set[str]] = {}
    for f in source.list_pieces():
        if not _valide(report, identifiants.PIECE, f):
            continue
        if f.candidature_source_id in refusees or f.candidature_source_id not in candidatures:
            # Pièce d'une candidature refusée (règle 12) : non importée, comptée.
            report.pieces_ignorees.append(f.source_id)
            continue
        candidature = candidatures[f.candidature_source_id]
        values = {
            "candidature": candidature,
            "type": f.type,
            "nom_fichier": correspondance.nom_affiche_piece(f.type, f.nom_fichier),
            "storage_key": f.storage_key,
            "content_type": f.content_type,
            "recue_le": f.recue_le,
            "remplacee_le": None,
        }
        if compute_hashes:
            # Lecture à la demande : seule l'empreinte est conservée, pas le fichier. La clé de
            # stockage (qui peut contenir la CIN) n'apparaît jamais dans le message d'erreur.
            try:
                content = source.read_piece(f.storage_key)
            except Exception as exc:  # noqa: BLE001 — erreur de la source, quelle qu'elle soit
                raise SyncError(
                    f"Pièce {f.source_id} : lecture impossible ({type(exc).__name__})."
                ) from None
            values["sha256"] = hashlib.sha256(content).hexdigest()
            values["taille"] = len(content)
        piece = _upsert(Piece, report, f.source_id, now, **values)
        if f.type == Piece.Type.CV and f.source_id.startswith(f"{f.candidature_source_id}-cv-"):
            cv_courants.setdefault(candidature.pk, set()).add(f.source_id)
        if f.source_id not in anciennes_empreintes or (
            compute_hashes and anciennes_empreintes[f.source_id] != values["sha256"]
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


def _sync_candidatures(
    source, report, now, candidats, postes, offres, actor=None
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
      concours toujours importés (règle 31) ; modification à la source tracée (règle 46).
    """
    from apps.evaluation.models import Decision

    dtos = list(source.list_candidatures())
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
    for a in dtos:
        if not identifiants.valider_source_id(identifiants.CANDIDATURE, a.source_id):
            report.refuser_candidature(a.source_id, IDENTIFIANT_INVALIDE)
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
        candidat = candidats.get(a.candidat_source_id)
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
        empreinte = a.empreinte_source or correspondance.empreinte_donnees(a.donnees_declarees)
        modifiee = not created and bool(obj.empreinte_source) and obj.empreinte_source != empreinte
        avant_donnees = obj.donnees_declarees if modifiee else None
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
            if type_ == spontanees.SPONTANEE or a.souhaits is not None:
                DetailsSpontanee.objects.update_or_create(
                    candidature=obj,
                    defaults=spontanees.valeurs_souhaits(a.souhaits, a.date_mise_a_jour),
                )
        elif a.souhaits is not None:
            # Règle 12 : souhaits ignorés pour une candidature qui n'est pas spontanée.
            report.souhaits_ignores.append(a.source_id)
        result[a.source_id] = obj
    return result
