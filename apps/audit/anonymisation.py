"""Anonymisation contrôlée du journal d'audit (KAN-31).

Le journal est en ajout seul (trigger de la migration 0002, durci par la 0007). Il contient
toutefois des données personnelles, inventoriées dans ``docs/specs/KAN-22-31-conservation-purge.md``
(section « Inventaire ») :

- terme de recherche des listes (``metadata.recherche``, KAN-10, KAN-39, administration) ;
- motifs saisis librement (décisions, corrections de note, résolutions d'anomalie, forçages,
  réinitialisations TOTP, droit de suppression) ;
- identifiant saisi lors d'un échec de connexion (``metadata.identifiant``) ;
- identifiants côté site (``source_id``) des rapports de synchronisation ;
- données déclarées (``donnees_declarees``) d'un dossier modifié à la source (KAN-46) ;
- valeurs « avant / après » d'une modification depuis l'administration (nom, email…) ;
- libellé d'objet (``object_repr``) nominatif des anciennes entrées ou de l'administration ;
- adresse IP des utilisateurs (``ip_address`` et filtre ``ip`` du journal).

Cette procédure remplace ces valeurs par « [anonymisé] » (chaque feuille, la structure JSON
reste identique), tronque la colonne ``ip_address`` (/24 en IPv4, /48 en IPv6) et remplace le
libellé d'un objet de dossier par le gabarit neutre ``<modèle> #<identifiant>``
(« candidature #42 »). Elle garde l'action, l'objet visé, l'horodatage et l'acteur ; elle ne
supprime jamais d'entrée. Elle positionne la variable de session PostgreSQL
``mafoa.audit_anonymisation`` (locale à la transaction) que le trigger exige ; le trigger
(migration 0008) n'accepte en outre qu'un **effacement monotone** : une session qui poserait
la variable ne peut ni réécrire une valeur, ni ajouter ou retirer une clé, ni choisir une IP,
un libellé ou une date d'anonymisation. Chaque passage est lui-même journalisé
(``audit_anonymisation``) avec des compteurs, sans aucune donnée personnelle.
"""

from __future__ import annotations

import ipaddress
import json
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.db import connection, transaction
from django.db.models import BooleanField, F, Q, QuerySet
from django.db.models.expressions import RawSQL
from django.db.models.functions import Coalesce, Now
from django.utils import timezone

from .models import AuditAction, JournalAudit

#: Valeur de remplacement d'une donnée personnelle.
ANONYMISE = "[anonymisé]"
#: Variable de session vérifiée par le trigger (migration 0007).
VARIABLE_SESSION = "mafoa.audit_anonymisation"
#: Nombre d'entrées traitées par lot.
TAILLE_LOT = 500
#: Version de l'inventaire des clés personnelles (``CLES_PERSONNELLES``, ``CLES_IP``,
#: ``MODELES_DOSSIER``). À incrémenter à chaque évolution de l'inventaire, avec une migration
#: qui met à jour les listes figées du trigger : le passage par ancienneté reprend alors les
#: entrées anonymisées selon une version antérieure.
VERSION_INVENTAIRE = 2

#: Clés dont la valeur est une donnée personnelle, où qu'elles apparaissent (``metadata``,
#: ``before``, ``after``, à toute profondeur). Inventaire : voir la spec, section « Inventaire ».
CLES_PERSONNELLES = frozenset(
    {
        # Recherches et saisies libres.
        "recherche",
        "q",
        "motif",
        "motif_forcage",
        "motif_resolution",
        "identifiant",
        "commentaire",
        # Identifiants du site (réidentifiables avec la base du site).
        "source_id",
        # Données d'un dossier.
        "donnees_declarees",
        "message",
        "lieu_souhaite",
        "disponibilite",
        "poste_actuel",
        "pays_recherche",
        "nom_fichier",
        "storage_key",
        # Identité d'un candidat (instantanés de l'administration).
        "nom_complet",
        "nom",
        "prenom",
        "email",
        "telephone",
        "date_naissance",
        "cin",
        "ville",
        "region",
        "sexe",
        "email_normalise",
        "telephone_normalise",
        "nom_normalise",
        "cle_identite",
        "cin_normalise",
        # Rapports de synchronisation : listes d'identifiants du site en clair (KAN-22, point 6).
        "souhaits_ignores_detail",
        "pieces_trop_volumineuses_detail",
    }
)
#: Clés ``*_detail`` des rapports de synchronisation (``SyncReport.audit_metadata``) qui ne
#: sont pas effacées en bloc : leurs identifiants du site sont sous une clé ``source_id``
#: (effacée) ou elles ne contiennent que des identifiants internes et des compteurs.
#: ``tests/test_kan22_31_conservation.py`` échoue si une nouvelle clé ``*_detail`` de
#: ``integrations/site_source/sync.py`` n'est classée ni ici ni dans ``CLES_PERSONNELLES``.
DETAILS_SYNC_SOURCE_ID_SOUS_CLE = frozenset(
    {"refusees_detail", "conflits_type_detail", "objets_refuses_detail", "absences_detail"}
)
DETAILS_SYNC_SANS_IDENTIFIANT_SITE = frozenset(
    {
        "empreintes_differentes_detail",  # identifiants internes de pièces
        "cv_remplaces_detail",  # identifiants internes de pièces
        "dossiers_modifies_source_detail",  # identifiants internes de candidatures
        "disparitions_detail",  # compteurs par type d'objet
    }
)
#: Clés portant une adresse IP dans les données JSON : effacées comme les autres (le trigger
#: n'admet dans le JSON que l'effacement). La colonne ``ip_address`` est, elle, tronquée.
CLES_IP = frozenset({"ip", "ip_address", "adresse_ip"})

#: Types d'objets d'un dossier de candidat : leur libellé est remplacé par le gabarit
#: « <modèle> #<id> » (``django_content_type.model``), le seul que le trigger accepte.
MODELES_DOSSIER = (
    ("recruitment", "candidat"),
    ("recruitment", "candidature"),
    ("recruitment", "piece"),
    ("recruitment", "detailsspontanee"),
    ("evaluation", "decision"),
    ("evaluation", "anomalie"),
    ("evaluation", "score"),
    ("evaluation", "verificationeligibilite"),
    ("documents", "extraction"),
    ("adequation", "analyseadequation"),
)


def tronquer_ip(valeur: str | None) -> str | None:
    """Réseau /24 (IPv4) ou /48 (IPv6) d'une adresse ; ``None`` reste ``None``, une valeur
    illisible devient ``None`` (jamais recopiée)."""
    if not valeur:
        return valeur
    try:
        adresse = ipaddress.ip_address(str(valeur).strip())
    except ValueError:
        return None
    prefixe = 24 if adresse.version == 4 else 48
    return str(ipaddress.ip_network(f"{adresse}/{prefixe}", strict=False).network_address)


def _vide(valeur: Any) -> bool:
    return valeur is None or valeur == "" or valeur == [] or valeur == {}


def _effacer(valeur: Any, compteur: list[int]) -> Any:
    """Efface chaque feuille non vide d'une valeur personnelle en gardant sa structure (mêmes
    clés, mêmes longueurs de listes) : seule forme admise par le trigger (migration 0008)."""
    if isinstance(valeur, dict):
        return {cle: _effacer(v, compteur) for cle, v in valeur.items()}
    if isinstance(valeur, list):
        return [_effacer(v, compteur) for v in valeur]
    if valeur is None or valeur == "" or valeur == ANONYMISE:
        return valeur
    compteur[0] += 1
    return ANONYMISE


def masquer(valeur: Any, compteur: list[int] | None = None) -> Any:
    """Copie de ``valeur`` où chaque feuille non vide sous une clé personnelle ou d'adresse IP
    vaut « [anonymisé] ». ``compteur[0]`` compte les valeurs remplacées."""
    compteur = compteur if compteur is not None else [0]
    if isinstance(valeur, dict):
        return {
            cle: (
                _effacer(v, compteur)
                if cle in CLES_PERSONNELLES or cle in CLES_IP
                else masquer(v, compteur)
            )
            for cle, v in valeur.items()
        }
    if isinstance(valeur, list):
        return [masquer(v, compteur) for v in valeur]
    return valeur


def _types_dossier() -> dict[int, str]:
    """Identifiant de type de contenu → nom du modèle (``django_content_type.model``), pour les
    objets d'un dossier."""
    resultat = {}
    for app_label, model in MODELES_DOSSIER:
        ct = ContentType.objects.filter(app_label=app_label, model=model).first()
        if ct is not None:
            # Nom figé de l'inventaire (et non ``ct.model``, modifiable en base) : seul admis
            # par le trigger (migration 0008).
            resultat[ct.pk] = model
    return resultat


def libelle_neutre(modele: str, object_id: str) -> str:
    """Gabarit déterministe d'un libellé anonymisé, identique à celui du trigger (0008)."""
    return f"{modele} #{object_id}"[:255]


def valeurs_anonymisees(entree: JournalAudit, types_dossier: dict[int, str]) -> tuple[dict, int]:
    """Nouvelles valeurs des colonnes anonymisables d'une entrée et nombre de valeurs
    remplacées (0 : l'entrée ne contenait aucune donnée personnelle)."""
    compteur = [0]
    valeurs: dict[str, Any] = {
        "metadata": masquer(entree.metadata or {}, compteur),
        "before": masquer(entree.before, compteur),
        "after": masquer(entree.after, compteur),
    }
    ip = tronquer_ip(entree.ip_address)
    if ip != entree.ip_address:
        compteur[0] += 1
    valeurs["ip_address"] = ip
    libelle = types_dossier.get(entree.content_type_id)
    if libelle is not None and entree.object_id:
        neutre = libelle_neutre(libelle, entree.object_id)
        if entree.object_repr != neutre:
            compteur[0] += 1
        valeurs["object_repr"] = neutre
    return valeurs, compteur[0]


@contextmanager
def _procedure_autorisee():
    """Ouvre la procédure : variable de session vérifiée par le trigger, locale à la
    transaction (ou au point de sauvegarde), remise à ``off`` à la sortie normale.

    En cas d'erreur, aucune requête n'est envoyée (une transaction en échec la refuserait et
    masquerait l'erreur d'origine) : l'annulation de la transaction ou du point de sauvegarde
    rétablit d'elle-même la valeur précédente de la variable."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SELECT set_config(%s, 'on', true)", [VARIABLE_SESSION])
        yield
        cursor.execute("SELECT set_config(%s, 'off', true)", [VARIABLE_SESSION])


def sources_variable_active(cursor) -> list[str]:
    """Endroits où ``mafoa.audit_anonymisation`` est imposée hors de la procédure : session
    (valeur ``on`` hors transaction : ``postgresql.conf``, ``PGOPTIONS``, rôle ou base),
    paramètres de rôle ou de base (``ALTER ROLE / DATABASE ... SET``, quelle que soit la
    valeur). Une liste vide est le seul état admis."""
    sources = []
    cursor.execute("SELECT current_setting(%s, true)", [VARIABLE_SESSION])
    if (cursor.fetchone()[0] or "").strip().lower() == "on":
        sources.append("session")
    cursor.execute(
        """
        SELECT coalesce(r.rolname, '*'), coalesce(d.datname, '*')
        FROM pg_db_role_setting s
        LEFT JOIN pg_roles r ON r.oid = s.setrole
        LEFT JOIN pg_database d ON d.oid = s.setdatabase
        WHERE EXISTS (
            SELECT 1 FROM unnest(s.setconfig) c WHERE lower(c) LIKE %s
        )
        ORDER BY 1, 2
        """,
        [f"{VARIABLE_SESSION}=%"],
    )
    sources += [f"rôle {role}, base {base}" for role, base in cursor.fetchall()]
    return sources


@dataclass
class RapportAnonymisation:
    simulation: bool
    limite: datetime | None = None
    examinees: int = 0
    anonymisees: int = 0
    valeurs_remplacees: int = 0
    deja_anonymisees: int = 0
    details: dict[str, int] = field(default_factory=dict)

    def metadata(self) -> dict:
        return {
            "simulation": self.simulation,
            "limite": self.limite.isoformat() if self.limite else None,
            "examinees": self.examinees,
            "anonymisees": self.anonymisees,
            "valeurs_remplacees": self.valeurs_remplacees,
            "deja_anonymisees": self.deja_anonymisees,
        }


def _traiter(qs: QuerySet[JournalAudit], rapport: RapportAnonymisation) -> None:
    """Par lots de ``TAILLE_LOT`` entrées, chacun dans sa propre transaction (ou son point de
    sauvegarde si l'appelant est déjà dans une transaction)."""
    types_dossier = _types_dossier()
    dernier = 0
    while True:
        lot = list(qs.filter(pk__gt=dernier).order_by("pk")[:TAILLE_LOT])
        if not lot:
            return
        dernier = lot[-1].pk
        mises_a_jour = []
        for entree in lot:
            rapport.examinees += 1
            valeurs, remplacees = valeurs_anonymisees(entree, types_dossier)
            rapport.valeurs_remplacees += remplacees
            rapport.anonymisees += 1
            mises_a_jour.append((entree.pk, valeurs))
        if rapport.simulation:
            continue
        with _procedure_autorisee():
            for pk, valeurs in mises_a_jour:
                # Date fixée par la base (instant de la transaction), seule admise par le
                # trigger ; une date déjà posée ne change plus.
                JournalAudit.objects.filter(pk=pk)._anonymiser(
                    **valeurs,
                    anonymise_le=Coalesce(F("anonymise_le"), Now()),
                    anonymise_version=VERSION_INVENTAIRE,
                )


def anonymiser_entrees(
    qs: QuerySet[JournalAudit], *, simulation: bool = False
) -> RapportAnonymisation:
    """Anonymise les entrées de ``qs`` (procédure interne, sans entrée de journal propre).

    Utilisée par :func:`anonymiser_journal` et par la purge / le droit de suppression pour les
    entrées liées à un dossier supprimé ; l'appelant journalise le passage.
    """
    rapport = RapportAnonymisation(simulation=simulation)
    _traiter(qs, rapport)
    return rapport


def _effacer_citations(valeur: Any, ids: frozenset[str], effacable: bool, compteur: list[int]):
    """Copie de ``valeur`` où seules les feuilles égales à l'un des ``ids``, sous une clé
    effaçable, valent « [anonymisé] »."""
    if isinstance(valeur, dict):
        return {
            cle: _effacer_citations(
                v, ids, effacable or cle in CLES_PERSONNELLES or cle in CLES_IP, compteur
            )
            for cle, v in valeur.items()
        }
    if isinstance(valeur, list):
        return [_effacer_citations(v, ids, effacable, compteur) for v in valeur]
    if effacable and isinstance(valeur, str | int) and str(valeur) in ids:
        compteur[0] += 1
        return ANONYMISE
    return valeur


def effacer_citations_sync(source_ids: Iterable[str]) -> int:
    """Rapports de synchronisation citant des identifiants du site supprimés : seules ces
    citations sont effacées (les identifiants et motifs des autres candidats, le motif de
    forçage et les compteurs restent). Effacement partiel : ``anonymise_le`` reste vide, le
    passage par ancienneté traitera l'entrée entière à son échéance. Renvoie le nombre
    d'entrées modifiées."""
    ids = frozenset(str(s) for s in source_ids if s)
    if not ids:
        return 0
    modifiees = 0
    with _procedure_autorisee():
        for entree in entrees_sync_citant(ids).order_by("pk"):
            compteur = [0]
            metadata = _effacer_citations(entree.metadata or {}, ids, False, compteur)
            if compteur[0]:
                JournalAudit.objects.filter(pk=entree.pk)._anonymiser(metadata=metadata)
                modifiees += 1
    return modifiees


def entrees_du_dossier(
    candidat_ids: Iterable[int], candidature_ids: Iterable[int], piece_ids: Iterable[int]
) -> QuerySet[JournalAudit]:
    """Entrées du journal liées à des candidats, candidatures ou pièces (par les métadonnées ou
    par l'objet visé). Les identifiants internes restent : ils ne désignent plus personne une
    fois le dossier supprimé."""
    candidat_ids, candidature_ids, piece_ids = (
        sorted(set(candidat_ids)),
        sorted(set(candidature_ids)),
        sorted(set(piece_ids)),
    )
    filtre = Q(pk__in=[])
    cts = ContentType.objects.get_for_models(*_modeles_recruitment())
    objets = {"candidat": candidat_ids, "candidature": candidature_ids, "piece": piece_ids}
    for modele, ct in cts.items():
        ids = objets[modele._meta.model_name]
        if ids:
            filtre |= Q(content_type=ct, object_id__in=[str(i) for i in ids])
    if candidat_ids:
        filtre |= Q(metadata__candidat_id__in=candidat_ids)
    if candidature_ids:
        filtre |= Q(metadata__candidature_id__in=candidature_ids)
    if piece_ids:
        filtre |= Q(metadata__piece_id__in=piece_ids)
    return JournalAudit.objects.filter(filtre)


def entrees_sync_citant(source_ids: Iterable[str]) -> QuerySet[JournalAudit]:
    """Rapports de synchronisation dont une valeur, à toute profondeur, est l'un des
    identifiants du site donnés (``*_detail`` : refus, conflits, souhaits ignorés, pièces trop
    volumineuses, absences…). L'anonymisation efface alors tous les identifiants du site du
    rapport (clés ``source_id`` et listes ``*_detail`` d'identifiants)."""
    ids = sorted({str(s) for s in source_ids if s})
    if not ids:
        return JournalAudit.objects.none()
    cite = RawSQL(
        "jsonb_path_exists(metadata, '$.** ? (@ == $ids[*])', jsonb_build_object('ids', %s::jsonb))",
        [json.dumps(ids)],
        output_field=BooleanField(),
    )
    return JournalAudit.objects.filter(cite, action=AuditAction.SYNC)


def entrees_recherche(predicat: Callable[[str], bool]) -> list[int]:
    """Entrées dont le terme de recherche saisi (``metadata.recherche``), pas encore effacé,
    satisfait ``predicat`` (correspondance avec l'identité d'un candidat supprimé)."""
    qs = (
        JournalAudit.objects.filter(metadata__has_key="recherche")
        .exclude(metadata__recherche="")
        .exclude(metadata__recherche=ANONYMISE)
        .order_by()
        .values_list("pk", "metadata__recherche")
    )
    return [
        pk
        for pk, terme in qs.iterator(chunk_size=2000)
        if isinstance(terme, str) and predicat(terme)
    ]


def _modeles_recruitment():
    from apps.recruitment.models import Candidat, Candidature, Piece

    return Candidat, Candidature, Piece


def limite_conservation(reference: datetime | None = None) -> datetime:
    return (reference or timezone.now()) - timedelta(days=settings.CONSERVATION_AUDIT_PII_JOURS)


def anonymiser_journal(
    *,
    simulation: bool = False,
    acteur=None,
    acteur_repr: str = "",
    reference: datetime | None = None,
    contexte: dict | None = None,
) -> RapportAnonymisation:
    """Anonymise les entrées plus anciennes que ``CONSERVATION_AUDIT_PII_JOURS`` qui ne le sont
    pas encore selon la version courante de l'inventaire (jamais anonymisées, effacées
    partiellement, ou anonymisées selon une version antérieure), par lots d'une transaction
    chacun, puis écrit une entrée ``audit_anonymisation`` (sauf en simulation : aucune
    écriture). Une interruption laisse les lots déjà traités ; le passage suivant reprend."""
    limite = limite_conservation(reference)
    a_jour = Q(anonymise_le__isnull=False, anonymise_version__gte=VERSION_INVENTAIRE)
    qs = JournalAudit.objects.filter(timestamp__lt=limite).exclude(a_jour)
    deja = JournalAudit.objects.filter(a_jour, timestamp__lt=limite).count()
    rapport = anonymiser_entrees(qs, simulation=simulation)
    rapport.limite = limite
    rapport.deja_anonymisees = deja
    if not simulation:
        from .services import log

        log(
            AuditAction.AUDIT_ANONYMISATION,
            actor=acteur,
            actor_repr=acteur_repr or ("" if acteur else "anonymisation automatique"),
            object_repr="Journal d'audit",
            metadata={
                "operation": "anonymisation_journal",
                "conservation_jours": settings.CONSERVATION_AUDIT_PII_JOURS,
                **rapport.metadata(),
                **(contexte or {}),
            },
        )
    return rapport
