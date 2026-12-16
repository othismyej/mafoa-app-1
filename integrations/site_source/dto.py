"""Objets neutres échangés entre une source (site) et l'application.

Le reste de l'application ne dépend que de ces DTO, jamais de la manière dont le site
est lu (fixtures, base en lecture seule, API REST).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal


@dataclass(frozen=True)
class OrganisationDTO:
    source_id: str
    nom: str
    type: str  # "public" | "prive"
    ville: str = ""


@dataclass(frozen=True)
class ConcoursDTO:
    """Concours (« bundle » du site). Le statut et les dates ne sont pas lus : ils sont dérivés
    des postes à la synchronisation (KAN-46, règle 25)."""

    source_id: str
    organisation_source_id: str
    intitule: str
    slug: str
    description: str
    # Réglages du site (règle 26).
    plusieurs_postes_autorises: bool = False
    formulaire_simplifie: bool = True
    nombre_postes_annonce: int | None = None
    actif: bool = True
    archive: bool = False


@dataclass(frozen=True)
class EtapeDTO:
    """Étape d'un poste (``step_N`` / ``step_N_date``), règle 27."""

    rang: int
    libelle: str
    date: date | None = None


@dataclass(frozen=True)
class PosteConcoursDTO:
    source_id: str
    concours_source_id: str
    reference: str
    intitule: str
    slug: str
    secteur: str
    fonction: str
    nombre_postes: int
    mode_travail: str
    ville: str
    description: str
    missions: str
    date_publication: date | None
    date_limite: date | None
    niveau_etudes_min: int | None
    specialites_acceptees: list[str] = field(default_factory=list)
    experience_min_annees: Decimal | None = None
    experience_max_annees: Decimal | None = None
    autres_criteres: str = ""
    # KAN-46 (règles 7, 16, 17, 20, 22, 27) : valeurs du site, conservées telles quelles.
    heure_limite: time | None = None
    niveau_etudes_code_site: str = ""
    secteur_id_site: int | None = None
    fonction_id_site: int | None = None
    fonction_libelle_site: str = ""
    etapes: list[EtapeDTO] = field(default_factory=list)
    types_diplome_acceptes: list[str] = field(default_factory=list)
    # KAN-46, règle 47 : ``allow_documents`` (faux = candidature sans document).
    documents_demandes: bool = True


@dataclass(frozen=True)
class OffreEmploiDTO:
    source_id: str
    organisation_source_id: str
    intitule: str
    slug: str
    entreprise_confidentielle: bool
    ville: str
    type_contrat: str
    mode_travail: str
    secteur: str
    fonction: str
    nombre_postes: int
    salaire: str
    fiche_de_poste: str
    competences: list[str]
    date_publication: date | None
    date_limite: date | None
    statut: str
    niveau_etudes_min: int | None
    specialites_acceptees: list[str] = field(default_factory=list)
    experience_min_annees: Decimal | None = None
    experience_max_annees: Decimal | None = None
    # KAN-46 (règles 7, 13, 16, 17).
    niveau_etudes_code_site: str = ""
    secteur_id_site: int | None = None
    fonction_id_site: int | None = None
    fonction_libelle_site: str = ""
    experience_tranche: str = ""
    experience_libre: str = ""


@dataclass(frozen=True)
class ReferentielDTO:
    """Valeur d'un référentiel du site (règle 18) : secteur, fonction, type de diplôme,
    domaine d'éducation."""

    type: str
    id_site: int
    libelle: str


@dataclass(frozen=True)
class PublicationDTO:
    """Publication d'un poste (règle 28). Ni contenu HTML ni fichier joint : titre et date."""

    source_id: str
    poste_source_id: str
    nature: str  # "resultats" | "actualite"
    titre: str
    date_publication: datetime | None
    publiee: bool = True


@dataclass(frozen=True)
class CandidatDTO:
    """Identité d'un compte candidat (KAN-46, règles 35 et 38).

    ``nom_complet`` : nom complet tel que saisi sur le site (source de vérité). ``nom`` et
    ``prenom`` : seulement si la source les fournit séparément de façon fiable (jamais le site).
    Ni sexe, ni civilité, ni région, ni photo, ni adresse : jamais importés (règle 44).
    """

    source_id: str
    nom_complet: str
    email: str = ""
    telephone: str = ""
    date_naissance: date | None = None
    cin: str = ""
    ville: str = ""
    nom: str = ""
    prenom: str = ""


@dataclass(frozen=True)
class SouhaitsDTO:
    """Souhaits d'une candidature spontanée (KAN-39, règle 11), tous facultatifs.

    **À confirmer avec le code source du site (QS2, QS4)** : champs réellement disponibles,
    libellés des fonctions, forme du consentement. ``fonction_souhaitee`` est le libellé ou le
    code du site ; la correspondance avec ``Fonction`` est faite par ``spontanees.py``.
    Aucun champ sur le sexe, l'âge, la situation familiale ou la photo n'est prévu ni importé.
    """

    fonction_souhaitee: str = ""
    secteur_souhaite: str = ""
    lieu_souhaite: str = ""
    disponibilite: str = ""
    message: str = ""
    consentement_vivier: bool | None = None
    consentement_le: datetime | None = None


@dataclass(frozen=True)
class ProfilCVthequeDTO:
    """Profil CVthèque d'une candidature spontanée (KAN-46, règles 54 et 60).

    Situation actuelle et pays de recherche tels que le site les stocke (libellés des
    référentiels, codes de niveau et de tranche). ``a_propos`` : texte libre « À propos de moi »
    (``bio``), réservé aux spontanées. Ni souhait structuré ni consentement : le site n'en a pas.
    """

    poste_actuel: str = ""
    fonction_actuelle: str = ""
    secteur_actuel: str = ""
    pays_recherche: str = ""
    experience_declaree: str = ""
    niveau_declare: str = ""
    a_propos: str = ""


@dataclass(frozen=True)
class IdentifiantsSource:
    """Identifiants **présents** sur le site, lus en entier (KAN-46, règle 65).

    - ``candidatures`` : candidatures de concours (``CA-``) et d'offre (``JA-``), et profils
      CVthèque du périmètre des candidatures spontanées (``CP-``, règle 54) ;
    - ``profils`` : tous les profils CVthèque existants au nom complet non vide (``CP-``), dans
      le périmètre ou non (un profil sans CV y figure) ;
    - ``comptes`` : comptes existants (``U-``), désactivés compris ; ``comptes_desactives`` :
      ceux qui sont désactivés ;
    - ``pieces`` : pièces **courantes** (dossier de concours, CV courant).
    """

    candidatures: frozenset[str] = frozenset()
    profils: frozenset[str] = frozenset()
    comptes: frozenset[str] = frozenset()
    comptes_desactives: frozenset[str] = frozenset()
    pieces: frozenset[str] = frozenset()


@dataclass(frozen=True)
class CandidatureDTO:
    """Candidature lue sur le site.

    ``type`` (KAN-39) : ``"concours"``, ``"offre"`` ou ``"spontanee"``, **fourni par la source**.
    Spontanée (KAN-46, règle 54) : profil CVthèque ``CP-<id du profil>`` avec CV, dont le compte
    n'a jamais postulé ; ``profil`` porte sa situation actuelle (règle 60), ``souhaits`` reste vide
    pour le site (règle 59, conservé pour les sources qui en auraient).
    Compatibilité : absent (``None``), il est déduit uniquement d'un ``poste_source_id``
    (concours) ou d'un ``offre_source_id`` (offre) ; un DTO sans type ni cible est refusé, jamais
    classé « spontanée » par défaut. ``souhaits`` : candidatures spontanées seulement.
    ``date_mise_a_jour`` : dernière mise à jour du dossier à la source, si le site la fournit
    (point de départ de la conservation, KAN-46 règle 63).
    """

    source_id: str
    candidat_source_id: str
    date_candidature: datetime
    donnees_declarees: dict
    poste_source_id: str | None = None
    offre_source_id: str | None = None
    type: str | None = None
    souhaits: SouhaitsDTO | None = None
    profil: ProfilCVthequeDTO | None = None
    date_mise_a_jour: datetime | None = None
    #: KAN-46, règle 46 : empreinte SHA-256 des champs sources (diplôme, snapshot filtré, nom du
    #: fichier « Documents »), calculée par la source ; vide : calculée sur les données déclarées.
    empreinte_source: str = ""
    #: Motif de refus posé par la source quand les données sont illisibles (règle 45,
    #: ``donnees_illisibles``) : la candidature n'est pas importée, la synchronisation continue.
    refus: str = ""


@dataclass(frozen=True)
class PieceDTO:
    """Pièce d'une candidature (KAN-46, règles 47 et 48).

    Concours : un seul dossier PDF (``type="dossier"``, ``CA-<uuid>-doc``). Offre ou spontanée :
    le CV **courant** du profil, versionné (``<candidature>-cv-<version>``). ``nom_fichier`` est
    le nom du fichier sur le site : il peut contenir la CIN et n'est **jamais** conservé ni
    affiché (l'application garde un nom générique). ``version`` : 12 premiers hex du SHA-256 du
    nom du fichier sur le site (opaque).
    """

    source_id: str
    candidature_source_id: str
    type: str  # dossier | cv (anciennes sources : diplome | attestation_travail | lettre | autre)
    nom_fichier: str
    storage_key: str
    content_type: str
    recue_le: datetime | None = None
    version: str = ""
