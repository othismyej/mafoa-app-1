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

Cette procédure remplace ces valeurs par « [anonymisé] », tronque les adresses IP (/24 en IPv4,
/48 en IPv6) et remplace le libellé d'un objet de dossier par un libellé neutre
(« Candidature #42 »). Elle garde l'action, l'objet visé, l'horodatage et l'acteur ; elle ne
supprime jamais d'entrée. Elle est la seule à pouvoir modifier une entrée : elle positionne la
variable de session PostgreSQL ``mafoa.audit_anonymisation`` (locale à la transaction) que le
trigger exige, puis la remet à ``off``. Chaque passage est lui-même journalisé
(``audit_anonymisation``) avec des compteurs, sans aucune donnée personnelle.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.db import connection, transaction
from django.db.models import Q, QuerySet
from django.utils import timezone
from django.utils.text import capfirst

from .models import AuditAction, JournalAudit

#: Valeur de remplacement d'une donnée personnelle.
ANONYMISE = "[anonymisé]"
#: Variable de session vérifiée par le trigger (migration 0007).
VARIABLE_SESSION = "mafoa.audit_anonymisation"
#: Nombre d'entrées traitées par lot.
TAILLE_LOT = 500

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
    }
)
#: Clés portant une adresse IP : tronquées, jamais effacées (traçabilité du réseau).
CLES_IP = frozenset({"ip", "ip_address", "adresse_ip"})

#: Types d'objets d'un dossier de candidat : leur libellé est remplacé par « <Type> #<id> ».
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


def masquer(valeur: Any, compteur: list[int] | None = None) -> Any:
    """Copie de ``valeur`` où chaque clé personnelle non vide vaut « [anonymisé] » et chaque
    clé d'IP est tronquée. ``compteur[0]`` compte les valeurs remplacées."""
    if isinstance(valeur, dict):
        resultat = {}
        for cle, v in valeur.items():
            if cle in CLES_PERSONNELLES and not _vide(v) and v != ANONYMISE:
                resultat[cle] = ANONYMISE
                if compteur is not None:
                    compteur[0] += 1
            elif cle in CLES_IP and isinstance(v, str) and v:
                tronquee = tronquer_ip(v)
                if tronquee != v and compteur is not None:
                    compteur[0] += 1
                resultat[cle] = tronquee if tronquee is not None else ANONYMISE
            else:
                resultat[cle] = masquer(v, compteur)
        return resultat
    if isinstance(valeur, list):
        return [masquer(v, compteur) for v in valeur]
    return valeur


def _types_dossier() -> dict[int, str]:
    """Identifiant de type de contenu → libellé du modèle, pour les objets d'un dossier."""
    resultat = {}
    for app_label, model in MODELES_DOSSIER:
        ct = ContentType.objects.filter(app_label=app_label, model=model).first()
        if ct is not None and ct.model_class() is not None:
            resultat[ct.pk] = capfirst(str(ct.model_class()._meta.verbose_name))
    return resultat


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
        neutre = f"{libelle} #{entree.object_id}"
        if entree.object_repr != neutre:
            compteur[0] += 1
        valeurs["object_repr"] = neutre[:255]
    return valeurs, compteur[0]


@contextmanager
def _procedure_autorisee():
    """Ouvre la procédure : variable de session vérifiée par le trigger, locale à la
    transaction, remise à ``off`` à la sortie (même en cas d'erreur)."""
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("SELECT set_config(%s, 'on', true)", [VARIABLE_SESSION])
        try:
            yield
        finally:
            cursor.execute("SELECT set_config(%s, 'off', true)", [VARIABLE_SESSION])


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


def _traiter(qs: QuerySet[JournalAudit], rapport: RapportAnonymisation, maintenant) -> None:
    types_dossier = _types_dossier()
    dernier = 0
    while True:
        lot = list(qs.filter(pk__gt=dernier).order_by("pk")[:TAILLE_LOT])
        if not lot:
            return
        dernier = lot[-1].pk
        for entree in lot:
            rapport.examinees += 1
            valeurs, remplacees = valeurs_anonymisees(entree, types_dossier)
            rapport.valeurs_remplacees += remplacees
            rapport.anonymisees += 1
            if not rapport.simulation:
                JournalAudit.objects.filter(pk=entree.pk)._anonymiser(
                    **valeurs, anonymise_le=maintenant
                )


def anonymiser_entrees(
    qs: QuerySet[JournalAudit], *, simulation: bool = False, maintenant=None
) -> RapportAnonymisation:
    """Anonymise les entrées de ``qs`` (procédure interne, sans entrée de journal propre).

    Utilisée par :func:`anonymiser_journal` et par la purge / le droit de suppression pour les
    entrées liées à un dossier supprimé ; l'appelant journalise le passage.
    """
    maintenant = maintenant or timezone.now()
    rapport = RapportAnonymisation(simulation=simulation)
    if simulation:
        _traiter(qs, rapport, maintenant)
    else:
        with _procedure_autorisee():
            _traiter(qs, rapport, maintenant)
    return rapport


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
    """Anonymise les entrées plus anciennes que ``CONSERVATION_AUDIT_PII_JOURS`` et pas encore
    anonymisées, puis écrit une entrée ``audit_anonymisation`` (sauf en simulation : aucune
    écriture)."""
    maintenant = timezone.now()
    limite = limite_conservation(reference)
    qs = JournalAudit.objects.filter(timestamp__lt=limite, anonymise_le__isnull=True)
    deja = JournalAudit.objects.filter(timestamp__lt=limite, anonymise_le__isnull=False).count()
    rapport = anonymiser_entrees(qs, simulation=simulation, maintenant=maintenant)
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
