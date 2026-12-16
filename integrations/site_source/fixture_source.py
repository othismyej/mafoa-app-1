"""Source fictive : données réalistes mais entièrement inventées, générées de façon
déterministe (même graine = mêmes données, mêmes PDF, mêmes empreintes).

Aucune donnée réelle : organisations « Région Fictive », emails en example.com /
example.org (domaines réservés), téléphones en 0600…, CIN préfixées « ZZ ».

Cas volontairement piégés pour tester le traitement :
- candidats non éligibles (niveau, expérience), spécialités à apprécier ;
- dates manquantes ou incohérentes ;
- pièces manquantes (pas de diplôme, pas d'attestation) ;
- doublons de candidats (même personne, deux comptes) et pièce identique partagée ;
- candidatures spontanées (KAN-39) : 6 dossiers sans poste ni offre, ajoutés après
  les données existantes, sans aucun tirage aléatoire (les candidatures, pièces et empreintes
  existantes sont identiques pour une même graine).

Identifiants (KAN-46, règles 1 et 3) : les données sont générées avec les anciens identifiants
fictifs (``C-NORD-2026``, ``A-0012``…) puis converties au format du site par la fonction pure
``identifiant_fixture`` (uuid5 d'un espace de noms fictif, entiers dérivés).
``identifiants_herites=True`` (tests de migration seulement) rend l'**ancienne** fixture :
anciens identifiants, nom et prénom séparés, pièces séparées (CV, diplôme, attestation, lettre).

Format du site (KAN-46, lot 2) : chaque compte a un profil **brut** (nom complet en un seul champ,
civilité, adresse, région, LinkedIn, salaire, photo, « À propos »… : clés sensibles présentes pour
prouver le filtrage) ; chaque candidature porte les champs du diplôme (concours) et un snapshot
au format réel (libellés, dates ``JJ/MM/AAAA`` et ISO mélangées, valeurs ``null``, clé inconnue).
Les données déclarées et l'identité sont construites par ``correspondance`` (liste
d'autorisation). Pièces : **un seul PDF « Documents »** de 2 pages ou plus par candidature de
concours (bordereau, CV, diplôme, attestation), aucune pièce pour le poste sans documents
demandés (S-05) ; pour une offre ou une spontanée, le **CV courant** du profil, versionné (dont un
DOC et, à la seconde synchronisation, un CV remplacé). Le concours Nord (formulaire simplifié,
un seul poste par candidat) a des listes vides ; le concours Sud (plusieurs postes autorisés) des
listes remplies. Cas ajoutés : un compte ayant postulé à deux postes du concours Nord, un compte
ayant postulé à deux offres avec le même CV.

Référentiels (KAN-46, lot 1) : codes de niveau du site (dont ``Plus Bac+5``, ``NIVEAU_BAC+2``,
``SANS``), tranches d'expérience, fonctions hiérarchiques (dont Cadre, Employé) et une famille de
métiers, secteurs avec leur id, types de diplôme, heure limite, étapes et publications (dont une
non publiée ; ``seconde_synchronisation=True`` dépublie la publication publiée). Les ids des
référentiels sont **fictifs**, sauf Cadre (47) et Employé (48), à confirmer.
"""

from __future__ import annotations

import hashlib
import io
import random
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from functools import cached_property

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import cm
from reportlab.pdfgen import canvas

from apps.evaluation.eligibility import referentiels

from . import correspondance, identifiants
from .base import SiteSource
from .dto import (
    CandidatDTO,
    CandidatureDTO,
    ConcoursDTO,
    EtapeDTO,
    OffreEmploiDTO,
    OrganisationDTO,
    PieceDTO,
    PosteConcoursDTO,
    PublicationDTO,
    ReferentielDTO,
    SouhaitsDTO,
)

PRENOMS_F = [
    "Salma",
    "Imane",
    "Khadija",
    "Sara",
    "Meryem",
    "Hajar",
    "Nadia",
    "Loubna",
    "Asmae",
    "Ghizlane",
    "Houda",
    "Samira",
    "Yasmine",
    "Fatima-Zahra",
    "Kawtar",
    "Rim",
]
PRENOMS_M = [
    "Youssef",
    "Mehdi",
    "Omar",
    "Anas",
    "Hamza",
    "Rachid",
    "Karim",
    "Amine",
    "Ayoub",
    "Soufiane",
    "Hicham",
    "Adil",
    "Reda",
    "Othmane",
    "Ilyas",
    "Zakaria",
]
NOMS = [
    "Alaoui",
    "Bennani",
    "El Idrissi",
    "Tazi",
    "Berrada",
    "Chraibi",
    "El Amrani",
    "Lahlou",
    "Benjelloun",
    "Fassi",
    "Ouazzani",
    "Squalli",
    "Kettani",
    "Bouzidi",
    "Naciri",
    "Rami",
    "El Mansouri",
    "Haddad",
    "Zerouali",
    "Amrani",
    "Belkadi",
    "Sabri",
    "Ziani",
    "Tahiri",
]
VILLES = [
    ("Laâyoune", "Laâyoune-Sakia El Hamra"),
    ("Agadir", "Souss-Massa"),
    ("Tanger", "Tanger-Tétouan-Al Hoceima"),
    ("Marrakech", "Marrakech-Safi"),
    ("Casablanca", "Casablanca-Settat"),
    ("Rabat", "Rabat-Salé-Kénitra"),
    ("Fès", "Fès-Meknès"),
    ("Oujda", "Oriental"),
]
ECOLES = [
    "École Nationale Fictive d'Ingénieurs",
    "Université Fictive Hassan",
    "Institut Fictif de Gestion",
    "École Supérieure Fictive de Technologie",
    "Faculté Fictive de Droit",
]
EMPLOYEURS = [
    "Régie Fictive de Distribution",
    "Bureau d'études Atlas Fictif",
    "Groupe Fictif Industries",
    "Commune Fictive de Sidi Exemple",
    "Société Fictive des Eaux",
    "Cabinet Fictif Conseil",
    "Office Fictif de l'Électricité",
    "Banque Fictive Populaire",
]

LIBELLE_NIVEAU = {
    0: "Baccalauréat",
    2: "DUT",
    3: "Licence",
    4: "Maîtrise",
    5: "Master",
    8: "Doctorat",
}


@dataclass
class _Poste:
    ref: str
    intitule: str
    fonction: str
    secteur: str
    niveau: int | None
    specialites: list[str]
    exp_min: str | None
    exp_max: str | None = None
    autres: str = ""
    nombre: int = 1
    hors_specialite: list[str] = field(default_factory=lambda: ["Biologie", "Lettres modernes"])
    #: Code de niveau du site (KAN-46) ; vide : déduit de ``niveau``.
    code_niveau: str = ""
    heure_limite: time | None = None
    types_diplome: list[str] = field(default_factory=list)
    #: ``allow_documents`` du site (KAN-46, règle 47).
    documents: bool = True


CONCOURS_DEF = [
    {
        "id": "C-NORD-2026",
        "org": ("ORG-SRM-NORD", "Société Régionale Multiservices Région Fictive Nord", "Tanger"),
        "intitule": "Concours de recrutement 2026 — SRM Région Fictive Nord",
        "publication": date(2026, 9, 1),
        "limite": date(2026, 10, 15),
        "plusieurs_postes": False,
        "simplifie": True,
        "annonce": 10,
        "postes": [
            _Poste(
                "N-01",
                "Directeur des systèmes d'information",
                "directeur",
                "Service public / Administration",
                5,
                ["Informatique", "Systèmes d'information"],
                "10",
            ),
            _Poste(
                "N-02",
                "Chef de division Eau potable",
                "chef_division",
                "Eau et assainissement",
                5,
                ["Hydraulique", "Génie civil"],
                "8",
                code_niveau="Plus Bac+5",
            ),
            _Poste(
                "N-03",
                "Ingénieur distribution électrique",
                "ingenieur",
                "Électricité",
                5,
                ["Génie électrique"],
                "3",
                "10",
                nombre=3,
            ),
            _Poste(
                "N-04",
                "Chef de service Comptabilité",
                "chef_service",
                "Finance / Comptabilité",
                3,
                ["Finance", "Comptabilité"],
                "5",
            ),
            _Poste(
                "N-05",
                "Technicien maintenance réseaux",
                "technicien",
                "Électricité",
                2,
                ["Électrotechnique", "Électricité"],
                "2",
                nombre=4,
            ),
        ],
    },
    {
        "id": "C-SUD-2026",
        "org": ("ORG-SRM-SUD", "Société Régionale Multiservices Région Fictive Sud", "Agadir"),
        "intitule": "Concours de recrutement 2026 — SRM Région Fictive Sud",
        "publication": date(2026, 11, 2),
        "limite": date(2026, 12, 20),
        "plusieurs_postes": True,
        "simplifie": False,
        "annonce": 12,
        "postes": [
            _Poste(
                "S-01",
                "Chef de département Ressources humaines",
                "chef_departement",
                "Service public / Administration",
                5,
                ["Ressources humaines", "Gestion"],
                "8",
                autres="Maîtrise de l'arabe et du français (écrit et oral).",
                heure_limite=time(17, 0),
            ),
            _Poste(
                "S-02",
                "Ingénieur génie civil",
                "ingenieur",
                "BTP",
                5,
                ["Génie civil"],
                "2",
                nombre=2,
                types_diplome=["Ingénieur d'État", "Master"],
            ),
            _Poste(
                "S-03",
                "Responsable des affaires juridiques",
                "responsable",
                "Service public / Administration",
                5,
                ["Droit"],
                "5",
            ),
            _Poste("S-04", "Architecte", "architecte", "BTP", 5, ["Architecture"], "3"),
            _Poste(
                "S-05",
                "Agent administratif",
                "agent",
                "Service public / Administration",
                2,
                [],
                None,
                nombre=5,
                documents=False,  # candidature sans document (KAN-46, règle 47)
            ),
        ],
    },
]

OFFRES_DEF = [
    {
        "id": "J-1001",
        "intitule": "Responsable Ressources Humaines",
        "confidentiel": True,
        "ville": "Marrakech",
        "contrat": "CDI",
        "secteur": "Tourisme / Hôtellerie",
        "fonction": "responsable",
        "niveau": 5,
        "specialites": ["Ressources humaines"],
        "exp_min": "5",
        "tranche": "5-10",
        "salaire": "Selon profil",
        "competences": ["Paie", "Droit du travail marocain", "Recrutement", "GPEC"],
    },
    {
        "id": "J-1002",
        "intitule": "Développeur Python / Django",
        "confidentiel": False,
        "ville": "Casablanca",
        "contrat": "CDI",
        "secteur": "Informatique / Télécoms",
        "fonction": "ingenieur_cadre",
        "niveau": 5,
        "specialites": ["Informatique"],
        "exp_min": "2",
        "tranche": "1-2",
        "salaire": "15 000 – 20 000 MAD",
        "competences": ["Python", "Django", "PostgreSQL", "Docker"],
    },
    # Offres sans candidature fictive : le nombre d'offres diffère de celui des concours.
    {
        "id": "J-1003",
        "intitule": "Contrôleur de gestion",
        "confidentiel": False,
        "ville": "Rabat",
        "contrat": "CDI",
        "secteur": "Industrie",
        "fonction": "cadre",
        "niveau": 5,
        "specialites": ["Finance", "Gestion"],
        "exp_min": "3",
        "libre": "1-2/3-5",
        "salaire": "Selon profil",
        "competences": ["Excel", "Reporting", "Budget"],
    },
    {
        "id": "J-1004",
        "intitule": "Chef de projet formation",
        "confidentiel": True,
        "ville": "Marrakech",
        "contrat": "CDD",
        "secteur": "Formation / Éducation",
        "fonction": "",
        "fonction_libelle": "RH / Personnel / Formation",
        "niveau": 4,
        "code_niveau": "NIVEAU_BAC+2",
        "specialites": ["Ingénierie de formation"],
        "exp_min": "4",
        "libre": "Selon profil",
        "salaire": "12 000 MAD",
        "competences": ["Ingénierie pédagogique", "Gestion de projet"],
    },
    {
        "id": "J-1005",
        "intitule": "Technicien de maintenance",
        "confidentiel": False,
        "ville": "Agadir",
        "secteur": "Industrie",
        "contrat": "INTERNSHIP",
        "fonction": "employe",
        "niveau": 2,
        "code_niveau": "SANS",
        "specialites": ["Électromécanique"],
        "exp_min": "2",
        "tranche": "<1",
        "salaire": "7 000 – 9 000 MAD",
        "competences": ["Maintenance préventive", "Électricité industrielle"],
    },
]

# Candidatures spontanées fictives (KAN-39, règle 19). Dates fixes, aucun aléa. « candidat » :
# (nom, prénom, sexe, naissance, ville, région) d'un nouveau candidat, ou None pour le candidat
# existant ayant une candidature de concours ; « meme_que » : seconde candidature d'un candidat.
_FORMATION_SP = {
    "intitule": "Master en Génie de l'eau",
    "niveau": "Bac+5",
    "specialite": "Hydraulique",
    "etablissement": "École Nationale Fictive d'Ingénieurs",
    "annee_obtention": 2019,
}
SPONTANEES_DEF = [
    {
        "id": "SP-0001",
        "candidat": ("Hamdi", "Salma", "F", date(1994, 3, 14), "Agadir", "Souss-Massa"),
        "date": datetime(2026, 11, 2, 10, 0, tzinfo=UTC),
        "souhaits": SouhaitsDTO(
            fonction_souhaitee="Ingénieur",
            secteur_souhaite="Eau et assainissement",
            lieu_souhaite="Agadir",
            disponibilite="Immédiate",
            message="Ingénieure hydraulicienne, je souhaite rejoindre un projet d'eau potable "
            "dans la région (message fictif).",
            consentement_vivier=True,
            consentement_le=datetime(2026, 11, 2, 10, 0, tzinfo=UTC),
        ),
        "pieces": ("cv", "lettre"),
    },
    {
        "id": "SP-0002",
        "candidat": (
            "Lamrani",
            "Anas",
            "M",
            date(1990, 7, 2),
            "Tanger",
            "Tanger-Tétouan-Al Hoceima",
        ),
        "date": datetime(2026, 10, 15, 9, 0, tzinfo=UTC),
        "souhaits": SouhaitsDTO(
            fonction_souhaitee="Technicien",
            secteur_souhaite="Électricité",
            lieu_souhaite="Tanger",
            disponibilite="Préavis d'un mois",
            consentement_vivier=False,
        ),
        "pieces": ("cv",),
    },
    {
        "id": "SP-0003",
        "candidat": ("Saidi", "Rim", "F", date(1987, 11, 23), "Casablanca", "Casablanca-Settat"),
        "date": datetime(2026, 9, 1, 14, 0, tzinfo=UTC),
        "souhaits": SouhaitsDTO(
            fonction_souhaitee="responsable",
            secteur_souhaite="Finance / Comptabilité",
            lieu_souhaite="Casablanca",
        ),
        "pieces": ("cv", "lettre"),
    },
    {
        "id": "SP-0004",
        "candidat": ("Ouali", "Omar", "M", date(1998, 5, 9), "Fès", "Fès-Meknès"),
        "date": datetime(2026, 11, 20, 8, 30, tzinfo=UTC),
        "souhaits": None,  # aucun souhait, consentement inconnu
        "pieces": ("cv", "lettre"),
    },
    {
        "id": "SP-0005",
        "candidat": None,  # candidat existant, ayant aussi une candidature de concours
        "date": datetime(2026, 11, 10, 16, 0, tzinfo=UTC),
        "souhaits": SouhaitsDTO(fonction_souhaitee="Data scientist", lieu_souhaite="Agadir"),
        "pieces": ("lettre",),  # sans CV
    },
    {
        "id": "SP-0006",
        "meme_que": "SP-0001",  # seconde candidature spontanée, plus ancienne
        "date": datetime(2026, 6, 1, 9, 0, tzinfo=UTC),
        "souhaits": SouhaitsDTO(fonction_souhaitee="Chef de service"),
        "pieces": ("cv", "lettre"),
    },
]

# Répartition des scénarios de candidats (le reste est éligible).
SCENARIOS = [
    ("eligible", 0.55),
    ("niveau_insuffisant", 0.10),
    ("experience_insuffisante", 0.12),
    ("specialite_a_apprecier", 0.10),
    ("dates_manquantes", 0.08),
    ("dates_incoherentes", 0.05),
]


def _slug(text: str) -> str:
    from django.utils.text import slugify

    return slugify(text)[:200]


#: Référentiels fictifs (KAN-46, règle 18) : ids inventés, sauf Cadre (47) et Employé (48).
SECTEURS = {
    "BTP": 4,
    "Eau et assainissement": 7,
    "Électricité": 9,
    "Service public / Administration": 12,
    "Finance / Comptabilité": 15,
    "Formation / Éducation": 16,
    "Informatique / Télécoms": 18,
    "Industrie": 19,
    "Tourisme / Hôtellerie": 31,
}
FONCTIONS_SITE = {
    "Achats / Supply Chain": 3,
    "RH / Personnel / Formation": 33,
    "Directeur": 40,
    "Chef de département": 41,
    "Chef de division": 42,
    "Chef de service": 43,
    "Responsable": 44,
    "Ingénieur": 45,
    "Architecte": 46,
    "Cadre": 47,
    "Employé": 48,
    "Technicien": 49,
    "Agent": 50,
    "Ouvrier": 51,
    "Ingénieur / Cadre": 52,
}
TYPES_DIPLOME = {"Master": 1, "Ingénieur d'État": 2, "Licence": 3, "DUT / BTS": 4}
DOMAINES_EDUCATION = {"Sciences de l'ingénieur": 1, "Économie et gestion": 2, "Droit": 3}

CODE_NIVEAU = {5: "Bac+5", 3: "Bac+3", 2: "Bac+2", 0: "Bac"}

#: Étapes fictives des postes du concours Nord (2 passées, 2 à venir au 15/12/2026) ; les
#: étapes sans libellé du site ne sont pas transmises.
ETAPES_NORD = [
    EtapeDTO(1, "Candidature", date(2026, 9, 1)),
    EtapeDTO(2, "Liste des candidats présélectionnés", date(2026, 10, 30)),
    EtapeDTO(3, "Liste des candidats convoqués pour l'oral", date(2027, 1, 15)),
    EtapeDTO(4, "Résultats définitifs", date(2027, 2, 15)),
]


def _fonction_site(valeur: str, libelle: str = "") -> tuple[str, int | None]:
    libelle = libelle or referentiels.FONCTIONS.get(valeur, "")
    return libelle, FONCTIONS_SITE.get(libelle)


class FixtureSource(SiteSource):
    name = "fixture"

    def __init__(
        self,
        seed: int = 20260101,
        nb_candidats: int = 50,
        *,
        identifiants_herites: bool = False,
        seconde_synchronisation: bool = False,
    ):
        self.seed = seed
        self.nb_candidats = nb_candidats
        self.identifiants_herites = identifiants_herites
        self.seconde_synchronisation = seconde_synchronisation

    # --- Identifiants (KAN-46, règle 3) ---------------------------------------
    def _id(self, ancien: str | None, *, type_candidature: str | None = None) -> str | None:
        if ancien is None or self.identifiants_herites:
            return ancien
        return identifiants.identifiant_fixture(ancien, type_candidature=type_candidature)

    def _id_organisation(self, ancien: str, nom: str, type_: str) -> str:
        if self.identifiants_herites:
            return ancien
        if type_ == "prive":
            return identifiants.identifiant_organisation_privee(nom)
        return identifiants.identifiant_fixture(ancien)

    _ORGS_PRIVEES = {
        "ORG-PRIVE-1": ("Groupe Hôtelier Fictif", "Marrakech"),
        "ORG-PRIVE-2": ("Éditeur Logiciel Fictif", "Casablanca"),
    }

    # --- Référentiel -----------------------------------------------------
    def list_organisations(self):
        orgs = [
            OrganisationDTO(
                self._id_organisation(c["org"][0], c["org"][1], "public"),
                c["org"][1],
                "public",
                c["org"][2],
            )
            for c in CONCOURS_DEF
        ]
        for ancien, (nom, ville) in self._ORGS_PRIVEES.items():
            orgs.append(
                OrganisationDTO(self._id_organisation(ancien, nom, "prive"), nom, "prive", ville)
            )
        return orgs

    def list_referentiels(self):
        result = []
        for type_, table in (
            ("secteur", SECTEURS),
            ("fonction", FONCTIONS_SITE),
            ("type_diplome", TYPES_DIPLOME),
            ("domaine_education", DOMAINES_EDUCATION),
        ):
            result.extend(
                ReferentielDTO(type_, id_site, libelle) for libelle, id_site in table.items()
            )
        return result

    def list_concours(self):
        return [
            ConcoursDTO(
                source_id=self._id(c["id"]),
                organisation_source_id=self._id_organisation(c["org"][0], c["org"][1], "public"),
                intitule=c["intitule"],
                slug=_slug(c["intitule"]),
                description=f"Recrutement de {sum(p.nombre for p in c['postes'])} cadres et agents "
                "(données fictives).",
                plusieurs_postes_autorises=c["plusieurs_postes"],
                formulaire_simplifie=c["simplifie"],
                nombre_postes_annonce=c["annonce"],
            )
            for c in CONCOURS_DEF
        ]

    def list_postes(self):
        result = []
        for c in CONCOURS_DEF:
            for p in c["postes"]:
                libelle_fonction, id_fonction = _fonction_site(p.fonction)
                result.append(
                    PosteConcoursDTO(
                        source_id=self._id(f"P-{p.ref}"),
                        concours_source_id=self._id(c["id"]),
                        reference=p.ref,
                        intitule=p.intitule,
                        slug=_slug(f"{p.intitule}-{p.ref}"),
                        secteur=p.secteur,
                        fonction=p.fonction,
                        nombre_postes=p.nombre,
                        mode_travail="NO",
                        ville=c["org"][2],
                        description=f"Poste de {p.intitule.lower()} au sein de la SRM (fictif).",
                        missions="- Piloter les activités du périmètre\n- Assurer le reporting\n"
                        "- Veiller à la qualité du service",
                        date_publication=c["publication"],
                        date_limite=c["limite"],
                        niveau_etudes_min=p.niveau,
                        specialites_acceptees=list(p.specialites),
                        experience_min_annees=Decimal(p.exp_min) if p.exp_min else None,
                        experience_max_annees=Decimal(p.exp_max) if p.exp_max else None,
                        autres_criteres=p.autres,
                        heure_limite=p.heure_limite,
                        niveau_etudes_code_site=p.code_niveau or CODE_NIVEAU.get(p.niveau, ""),
                        secteur_id_site=SECTEURS.get(p.secteur),
                        fonction_id_site=id_fonction,
                        fonction_libelle_site=libelle_fonction,
                        etapes=list(ETAPES_NORD) if c["id"] == "C-NORD-2026" else [],
                        types_diplome_acceptes=list(p.types_diplome),
                        documents_demandes=p.documents,
                    )
                )
        return result

    def list_publications(self):
        """Deux publications du poste N-01 : des résultats publiés (dépubliés à la seconde
        synchronisation) et une actualité non publiée, jamais importée."""
        poste = self._id("P-N-01")

        def ident(nature, ancien):
            if self.identifiants_herites:
                return ancien
            return identifiants.identifiant_publication(nature, ancien)

        return [
            PublicationDTO(
                ident("resultats", "N-01-1"),
                poste,
                "resultats",
                "Liste des candidats présélectionnés",
                datetime(2026, 10, 30, 9, 0, tzinfo=UTC),
                publiee=not self.seconde_synchronisation,
            ),
            PublicationDTO(
                ident("actualite", "N-01-2"),
                poste,
                "actualite",
                "Report de l'épreuve orale",
                datetime(2026, 12, 1, 9, 0, tzinfo=UTC),
                publiee=False,
            ),
        ]

    def list_offres(self):
        result = []
        for i, o in enumerate(OFFRES_DEF):
            ancien_org = "ORG-PRIVE-1" if i == 0 else "ORG-PRIVE-2"
            nom_org = self._ORGS_PRIVEES[ancien_org][0]
            libelle_fonction, id_fonction = _fonction_site(
                o["fonction"], o.get("fonction_libelle", "")
            )
            result.append(
                OffreEmploiDTO(
                    source_id=self._id(o["id"]),
                    organisation_source_id=self._id_organisation(ancien_org, nom_org, "prive"),
                    intitule=o["intitule"],
                    slug=_slug(f"{o['intitule']}-{o['id']}"),
                    entreprise_confidentielle=o["confidentiel"],
                    ville=o["ville"],
                    type_contrat=o["contrat"],
                    mode_travail="NO",
                    secteur=o["secteur"],
                    fonction=o["fonction"],
                    nombre_postes=1,
                    salaire=o["salaire"],
                    fiche_de_poste=f"Nous recherchons un(e) {o['intitule']} (offre fictive).",
                    competences=o["competences"],
                    date_publication=date(2026, 11, 1),
                    date_limite=date(2026, 12, 31),
                    statut="ouverte",
                    niveau_etudes_min=o["niveau"],
                    specialites_acceptees=o["specialites"],
                    experience_min_annees=Decimal(o["exp_min"]),
                    niveau_etudes_code_site=o.get("code_niveau")
                    or CODE_NIVEAU.get(o["niveau"], ""),
                    secteur_id_site=SECTEURS.get(o["secteur"]),
                    fonction_id_site=id_fonction,
                    fonction_libelle_site=libelle_fonction,
                    experience_tranche=o.get("tranche", ""),
                    experience_libre=o.get("libre", ""),
                )
            )
        return result

    # --- Candidats et candidatures ----------------------------------------
    @cached_property
    def _dataset(self):
        rng = random.Random(self.seed)
        postes = [(c, p) for c in CONCOURS_DEF for p in c["postes"]]
        self._comptes: dict[str, _Compte] = {}
        candidatures: list[_Application] = []
        self._pdf_specs: dict[str, dict] = {}

        def add_candidat(
            idx: int,
            nom: str,
            prenom: str,
            sexe: str,
            naissance: date,
            email: str,
            tel: str,
            ville: tuple[str, str],
            nom_complet: str = "",
        ) -> _Compte:
            compte = _Compte(
                idx=idx,
                nom=nom,
                prenom=prenom,
                sexe=sexe,
                naissance=naissance,
                email=email,
                telephone=tel,
                ville=ville[0],
                region=ville[1],
                nom_complet=nom_complet or f"{prenom} {nom}",
            )
            self._comptes[compte.source_id] = compte
            return compte

        for i in range(1, self.nb_candidats + 1):
            sexe = rng.choice("FM")
            prenom = rng.choice(PRENOMS_F if sexe == "F" else PRENOMS_M)
            nom = rng.choice(NOMS)
            naissance = date(rng.randint(1972, 2000), rng.randint(1, 12), rng.randint(1, 28))
            email = f"{_slug(prenom)}.{_slug(nom)}{i}@example.com".replace("-", "")
            tel = f"06 00 {rng.randint(10, 99)} {rng.randint(10, 99)} {i:02d}"[:17]
            ville = rng.choice(VILLES)
            cand = add_candidat(
                i,
                nom,
                prenom,
                sexe,
                naissance,
                email,
                tel,
                ville,
                _nom_complet_site(i, nom, prenom),
            )

            if i % 9 == 0:
                cible = ("offre", OFFRES_DEF[(i // 9) % 2])
            else:
                cible = ("poste", postes[(i * 7) % len(postes)])
            scenario = self._pick_scenario(rng)
            self._add_application(rng, cand, cible, scenario, candidatures, i)

        # Doublon 1 : même personne, second compte (email différent, téléphone formaté autrement,
        # nom complet saisi « NOM Prénom »), postule à un autre poste du même concours.
        orig = self._comptes["U-0003"]
        dup = add_candidat(
            self.nb_candidats + 1,
            orig.nom.upper(),
            orig.prenom,
            orig.sexe,
            orig.naissance,
            f"{_slug(orig.prenom)}.pro@example.org",
            "+212 6" + orig.telephone[2:].replace(" ", ""),
            (orig.ville, orig.region),
            nom_complet=f"{orig.nom.upper()} {orig.prenom}",
        )
        orig_app = next(a for a in candidatures if a.compte.source_id == orig.source_id)
        if orig_app.poste is not None:
            concours_orig = orig_app.concours
            same_concours = [
                (c, p) for c, p in postes if c is concours_orig and p is not orig_app.poste
            ]
            dup_cible = ("poste", same_concours[0])
        else:
            dup_cible = ("poste", postes[0])
        self._add_application(
            rng,
            dup,
            dup_cible,
            "eligible",
            candidatures,
            self.nb_candidats + 1,
            share_cv_with=orig_app,
        )

        # Doublon 2 : même email à la casse près, autre concours (inscription en double).
        orig2 = self._comptes["U-0011"]
        dup2 = add_candidat(
            self.nb_candidats + 2,
            orig2.nom,
            orig2.prenom,
            orig2.sexe,
            orig2.naissance,
            orig2.email.upper(),
            orig2.telephone,
            (orig2.ville, orig2.region),
        )
        self._add_application(
            rng, dup2, ("poste", postes[-1]), "eligible", candidatures, self.nb_candidats + 2
        )

        # Candidatures spontanées (KAN-39) : après tout le reste, sans tirage aléatoire.
        existant = next(a.compte for a in candidatures if a.poste is not None)
        par_candidature: dict[str, _Compte] = {}
        spontanees = []
        for k, spec in enumerate(SPONTANEES_DEF):
            if spec.get("meme_que"):
                cand = par_candidature[spec["meme_que"]]
            elif spec["candidat"] is None:
                cand = existant
            else:
                nom, prenom, sexe, naissance, ville, region = spec["candidat"]
                idx = self.nb_candidats + 3 + k
                cand = add_candidat(
                    idx,
                    nom,
                    prenom,
                    sexe,
                    naissance,
                    f"{_slug(prenom)}.{_slug(nom)}.sp{idx}@example.org",
                    f"06 00 90 {10 + k:02d} {idx % 100:02d}",
                    (ville, region),
                )
            par_candidature[spec["id"]] = cand
            spontanees.append((spec, cand))

        # Cas ajoutés au lot 2 de KAN-46 (absents de l'ancienne fixture, aléa séparé : les
        # données ci-dessus sont inchangées).
        if not self.identifiants_herites:
            rng2 = random.Random(self.seed + 1)
            # Un compte ayant postulé à deux postes du concours Nord (un seul poste autorisé).
            app = next(
                a for a in candidatures if a.poste is not None and a.concours["id"] == "C-NORD-2026"
            )
            autre = next((c, p) for c, p in postes if c is app.concours and p is not app.poste)
            self._add_application(
                rng2, app.compte, ("poste", autre), "eligible", candidatures, 9001
            )
            # Un compte ayant postulé à deux offres avec le même CV (aucune anomalie, règle 51).
            app = next(a for a in candidatures if a.offre is not None)
            self._add_application(
                rng2, app.compte, ("offre", OFFRES_DEF[2]), "eligible", candidatures, 9002
            )

        for spec, cand in spontanees:
            self._add_spontanee(spec, cand, candidatures)
        return candidatures

    # --- Profils, snapshots et pièces au format du site ---------------------

    def _profil(self, compte: _Compte, app: _Application | None) -> dict:
        """Profil courant **brut** d'un compte (clés sensibles comprises, jamais importées)."""
        idx = compte.idx
        profil = {
            "full_name": compte.nom_complet,
            "gender": "MME" if compte.sexe == "F" else "M",
            "email": compte.email,
            "phone_number": compte.telephone,
            "cin": compte.cin,
            "birth_date": compte.naissance.isoformat(),
            "linkedin_url": f"https://linkedin.example/in/profil-fictif-{idx}",
            "address": f"{idx} rue Fictive, quartier Exemple",
            "city": compte.ville,
            "country": "Maroc",
            "region": compte.region,
            "current_salary": "6000-10000",
            "job_search_country": "Maroc",
            "bio": "Profil fictif généré pour les tests.",
            "profile_picture": f"profile_picture/u-{compte.dossier}/photo.jpg",
            "education_level": None,
            "experience_level": None,
            "current_job_title": None,
            "current_function": None,
            "current_sector": None,
        }
        if app is not None:
            profil["education_level"] = app.code_niveau
            profil["experience_level"] = app.tranche
            if app.experiences:
                dernier = app.experiences[-1]
                profil["current_job_title"] = dernier["poste"]
                profil["current_sector"] = SECTEURS.get(app.secteur)
        return profil

    def _snapshot(self, app: _Application) -> dict:
        """Snapshot du profil au format réel (libellés, dates mélangées, ``null``, clés
        sensibles et une clé inconnue)."""
        compte = app.compte
        profil = self._profil(compte, app)
        concours = app.concours
        simplifie = concours is not None and concours["simplifie"]
        snapshot = {
            **{k: v for k, v in profil.items() if k not in ("profile_picture", "bio")},
            "birth_date": f"{compte.naissance:%d/%m/%Y}"
            if concours is not None
            else compte.naissance.isoformat(),
            "education_level": referentiels.libelle_niveau_site(app.code_niveau).replace("+", " +")
            if referentiels.code_niveau_connu(app.code_niveau)
            else app.code_niveau,
            "experience_level": referentiels.libelle_tranche(app.tranche) if app.tranche else None,
            "current_function": None,
            "current_sector": app.secteur if profil["current_sector"] else None,
            "education_field": app.formation["specialite"] or None,
            "nouvelle_cle": "valeur future ignorée",
            "languages": [],
            "certificates": [],
            "work_experiences": [],
            "educations": [],
        }
        if simplifie:
            return snapshot  # formulaire simplifié : listes vides
        f = app.formation
        snapshot["educations"] = [
            {
                "institution": f["etablissement"],
                "degree": f["intitule"],
                "field_of_study": f["specialite"] or None,
                "start_date": f"01/09/{f['annee_obtention'] - 2}",
                "end_date": f"{f['annee_obtention']}-07-01",
            }
        ]
        snapshot["work_experiences"] = [
            {
                "job_title": e["poste"],
                "company": e["employeur"],
                "function": None,
                "sector": app.secteur,
                "start_date": e["debut"],
                "end_date": e["fin"],
                "city": compte.ville,
                "country": "Maroc",
            }
            for e in app.experiences
        ]
        snapshot["languages"] = [
            {"language": "ARABIC", "proficiency": "Courant"},
            {"language": "FRENCH", "proficiency": "Courant"},
        ]
        if compte.idx % 3 == 0:
            snapshot["certificates"] = [
                {
                    "certificate_name": "Certification fictive en gestion de projet",
                    "institution": "Organisme Fictif de Certification",
                    "issue_date": "2022-05-10",
                }
            ]
        return snapshot

    def _champs_concours(self, app: _Application) -> dict:
        """Champs du diplôme d'une candidature à un concours (formulaire du site)."""
        f = app.formation
        idx = app.idx
        return {
            "current_diplome": f["intitule"],
            "diplome_name": f["specialite"] or None,
            "diplome_date": date(f["annee_obtention"], 7, 1),
            "sector_id": SECTEURS.get(app.secteur),
            "other_diplomes": "Licence professionnelle (fictive)" if idx % 10 == 0 else None,
            "mention": MENTIONS_SITE[idx % len(MENTIONS_SITE)],
            "etablissement": f["etablissement"],
            "city": VILLES[idx % len(VILLES)][0],
            "country": "Maroc",
        }

    @staticmethod
    def _refs() -> dict:
        refs = {("secteur", i): libelle for libelle, i in SECTEURS.items()}
        refs.update({("fonction", i): libelle for libelle, i in FONCTIONS_SITE.items()})
        return refs

    def _cv(self, compte: _Compte, version: int = 1) -> tuple[str, str]:
        """(nom du fichier en base, clé de stockage) du CV d'un compte."""
        # Un CV Word (fréquent au site, non lu automatiquement).
        ext = "doc" if compte.idx == 18 else "pdf"
        if compte.idx == 27:
            # Ancien chemin du site : le CIN figure dans le nom (jamais conservé ni journalisé).
            nom = f"cv/user_{compte.cin}/cv_v{version}.{ext}"
        else:
            fichier = uuid.uuid5(identifiants.ESPACE_FIXTURE, f"cv:{compte.idx}:{version}")
            nom = f"cv/u-{compte.dossier}/{fichier}.{ext}"
        return nom, f"fixture://media/{nom}"

    def _version_cv(self, compte: _Compte) -> int:
        """Le CV du premier compte ayant postulé à une offre est remplacé à la seconde
        synchronisation (règle 48)."""
        return 2 if self.seconde_synchronisation and compte.idx == 9 else 1

    def _piece_cv(self, app: _Application) -> PieceDTO:
        compte = app.compte
        version = self._version_cv(compte)
        nom, key = self._cv(compte, version)
        ext = nom.rsplit(".", 1)[-1]
        self._pdf_specs[key] = {
            "type": "cv",
            "format": ext,
            "candidat": compte,
            "same_as": None,
            "declared": app.declared,
            "cible": app.cible_libelle,
            "version": version,
        }
        return PieceDTO(
            source_id=f"{app.source_id}-cv-{correspondance.version_fichier(nom)}",
            candidature_source_id=app.source_id,
            type="cv",
            nom_fichier=nom,
            storage_key=key,
            content_type=correspondance.CONTENT_TYPES_CV[ext],
            recue_le=app.date if version == 1 else datetime(2026, 12, 14, 9, 0, tzinfo=UTC),
            version=correspondance.version_fichier(nom),
        )

    def _piece_dossier(self, app: _Application) -> PieceDTO | None:
        if not app.poste.documents:
            return None
        key = f"fixture://media/{app.nom_dossier}"
        self._pdf_specs[key] = {
            "type": "dossier",
            "contenu": app.contenu_dossier,
            "candidat": app.compte,
            "same_as": app.dossier_identique_a,
            "declared": app.declared,
            "cible": app.cible_libelle,
        }
        return PieceDTO(
            source_id=f"{app.source_id}-doc",
            candidature_source_id=app.source_id,
            type="dossier",
            nom_fichier=app.nom_dossier,
            storage_key=key,
            content_type="application/pdf",
            recue_le=app.date,
        )

    def _add_spontanee(self, spec, cand, candidatures):
        declared = {
            "formation": [dict(_FORMATION_SP)],
            "experiences": [
                {
                    "employeur": "Société Fictive des Eaux",
                    "poste": "Chargé d'études",
                    "debut": "2020-01-06",
                    "fin": None,
                }
            ],
        }
        app = _Application(
            ancien_id=spec["id"],
            type="spontanee",
            compte=cand,
            date=spec["date"],
            declared=declared,
            idx=0,
            souhaits=spec["souhaits"],
            pieces_anciennes=tuple(spec["pieces"]),
        )
        candidatures.append(app)
        for t in spec["pieces"]:
            key = f"fixture://candidatures-spontanees/{app.ancien_id}/{t}.pdf"
            self._pdf_specs[key] = {
                "type": t,
                "candidat": cand,
                "same_as": None,
                "declared": declared,
                "cible": None,
                "spontanee": True,
            }

    @staticmethod
    def _pick_scenario(rng: random.Random) -> str:
        x = rng.random()
        acc = 0.0
        for name, weight in SCENARIOS:
            acc += weight
            if x < acc:
                return name
        return "eligible"

    def _add_application(
        self,
        rng,
        cand: _Compte,
        cible,
        scenario,
        candidatures,
        idx,
        share_cv_with: _Application | None = None,
    ):
        kind, obj = cible
        if kind == "poste":
            concours, poste = obj
            niveau_min, specialites = poste.niveau, poste.specialites
            exp_min = Decimal(poste.exp_min) if poste.exp_min else Decimal(0)
            exp_max = Decimal(poste.exp_max) if poste.exp_max else None
            reference = concours["limite"]
            hors_specialite = poste.hors_specialite
        else:
            niveau_min, specialites = obj["niveau"], obj["specialites"]
            exp_min, exp_max = Decimal(obj["exp_min"]), None
            reference = date(2026, 12, 31)
            hors_specialite = ["Biologie"]

        niveau = niveau_min if niveau_min is not None else rng.choice([2, 3])
        if scenario == "niveau_insuffisant" and niveau_min:
            niveau = {5: 3, 3: 2, 2: 0}.get(niveau_min, 0)
        specialite = rng.choice(specialites) if specialites else rng.choice(["Gestion", "Droit"])
        if scenario == "specialite_a_apprecier":
            specialite = rng.choice(hors_specialite)

        # Années d'expérience visées.
        if scenario == "experience_insuffisante" and exp_min > 0:
            years = float(exp_min) * rng.uniform(0.3, 0.8)
        else:
            top = float(exp_max) if exp_max else float(exp_min) + 8
            years = rng.uniform(float(exp_min) + 0.5, max(float(exp_min) + 1, top - 0.2))
        experiences = self._build_experiences(rng, reference, years)
        if scenario == "dates_manquantes" and experiences:
            experiences[0]["debut"] = None
        if scenario == "dates_incoherentes" and experiences:
            e = experiences[-1]
            if e["fin"]:
                e["debut"], e["fin"] = e["fin"], e["debut"]

        annee_diplome = reference.year - int(years) - rng.randint(1, 3)
        intitule = f"{LIBELLE_NIVEAU[niveau]} en {specialite}" if niveau else "Baccalauréat"
        declared = {
            "formation": [
                {
                    "intitule": intitule,
                    "niveau": {0: "Bac", 8: "Bac+8"}.get(niveau, f"Bac+{niveau}"),
                    "specialite": specialite if niveau else "",
                    "etablissement": rng.choice(ECOLES),
                    "annee_obtention": annee_diplome,
                }
            ],
            "experiences": experiences,
        }
        submitted = datetime.combine(
            reference - timedelta(days=rng.randint(2, 40)), datetime.min.time(), tzinfo=UTC
        ) + timedelta(hours=rng.randint(8, 22), minutes=rng.randint(0, 59))

        # Pièces : quelques dossiers incomplets (déterministes).
        types = ["cv", "lettre"]
        if idx % 11 != 0:
            types.append("diplome")
        if experiences and idx % 13 != 0:
            types.append("attestation_travail")
        app = _Application(
            ancien_id=f"A-{idx:04d}",
            type="concours" if kind == "poste" else "offre",
            compte=cand,
            date=submitted,
            declared=declared,
            idx=idx,
            concours=obj[0] if kind == "poste" else None,
            poste=obj[1] if kind == "poste" else None,
            offre=obj if kind == "offre" else None,
            years=years,
            niveau=niveau,
            pieces_anciennes=tuple(types),
            dossier_identique_a=(
                f"fixture://media/{share_cv_with.nom_dossier}"
                if share_cv_with is not None and share_cv_with.poste is not None
                else None
            ),
        )
        candidatures.append(app)

        # Anciennes pièces séparées (ancienne fixture, ``identifiants_herites``) ; le CV partagé
        # du doublon 1 reste identique à celui du compte d'origine.
        for t in types:
            key = f"fixture://candidatures/{app.ancien_id}/{t}.pdf"
            spec_key = key
            if t == "cv" and share_cv_with is not None:
                spec_key = f"fixture://candidatures/{share_cv_with.ancien_id}/cv.pdf"
            self._pdf_specs[key] = {
                "type": t,
                "candidat": cand if spec_key == key else None,
                "same_as": spec_key if spec_key != key else None,
                "declared": declared,
                "cible": app.cible_libelle,
            }

    @staticmethod
    def _build_experiences(rng: random.Random, reference: date, years: float) -> list[dict]:
        """Découpe ``years`` années en 1 à 3 postes successifs se terminant à ``reference``."""
        if years <= 0.05:
            return []
        n = 1 if years < 3 else rng.randint(2, 3)
        total_days = int(years * 365.25)
        cuts = sorted(rng.sample(range(60, total_days - 60), n - 1)) if n > 1 else []
        bounds = [0, *cuts, total_days]
        start = reference - timedelta(days=total_days)
        experiences = []
        for k in range(n):
            debut = start + timedelta(days=bounds[k])
            fin = start + timedelta(days=bounds[k + 1] - 1)
            current = k == n - 1 and rng.random() < 0.5
            experiences.append(
                {
                    "employeur": rng.choice(EMPLOYEURS),
                    "poste": rng.choice(
                        [
                            "Chargé d'études",
                            "Ingénieur",
                            "Responsable",
                            "Cadre",
                            "Technicien",
                            "Assistant",
                        ]
                    ),
                    "debut": debut.isoformat(),
                    "fin": None if current else fin.isoformat(),
                }
            )
        return experiences

    # --- Lecture -----------------------------------------------------------

    def list_candidats(self, since=None):
        self._dataset  # noqa: B018
        result = []
        for compte in self._comptes.values():
            if self.identifiants_herites:
                # Ancienne fixture : nom et prénom séparés (fiables).
                result.append(
                    CandidatDTO(
                        source_id=compte.source_id,
                        nom_complet=f"{compte.prenom} {compte.nom}",
                        email=compte.email,
                        telephone=compte.telephone,
                        date_naissance=compte.naissance,
                        cin=compte.cin,
                        ville=compte.ville,
                        nom=compte.nom,
                        prenom=compte.prenom,
                    )
                )
                continue
            identite = correspondance.identite_candidat(
                {"email": compte.email}, self._profil(compte, None)
            )
            result.append(CandidatDTO(source_id=self._id(compte.source_id), **identite))
        return result

    def _source_id(self, app: _Application) -> str:
        return self._id(app.ancien_id, type_candidature=app.type)

    def list_candidatures(self, since=None):
        refs = self._refs()
        result = []
        for app in self._dataset:
            app.source_id = self._source_id(app)
            if self.identifiants_herites:
                donnees, empreinte, refus = app.declared, "", ""
            elif app.type == "spontanee":
                donnees, empreinte, refus = correspondance.preparer_candidature(
                    None, self._profil_spontanee(app), refs
                )
            elif app.type == "concours":
                nom = app.nom_dossier if app.poste.documents else ""
                donnees, empreinte, refus = correspondance.preparer_candidature(
                    self._champs_concours(app), self._snapshot(app), refs, nom
                )
            else:
                donnees, empreinte, refus = correspondance.preparer_candidature(
                    None, self._snapshot(app), refs
                )
            result.append(
                CandidatureDTO(
                    source_id=app.source_id,
                    candidat_source_id=self._id(app.compte.source_id),
                    date_candidature=app.date,
                    donnees_declarees=donnees,
                    poste_source_id=self._id(f"P-{app.poste.ref}") if app.poste else None,
                    offre_source_id=self._id(app.offre["id"]) if app.offre else None,
                    # Type explicite (KAN-39, règle 11) : jamais déduit côté source.
                    type=app.type,
                    souhaits=app.souhaits,
                    empreinte_source=empreinte,
                    refus=refus,
                )
            )
        return result

    def _profil_spontanee(self, app: _Application) -> dict:
        """Profil courant d'une candidature spontanée (codes et ids, comme au site)."""
        f = app.declared["formation"][0]
        e = app.declared["experiences"][0]
        return {
            **self._profil(app.compte, None),
            "education_level": "Bac+5",
            "experience_level": "5-10",
            "current_job_title": e["poste"],
            "current_function": FONCTIONS_SITE["Ingénieur"],
            "current_sector": SECTEURS["Eau et assainissement"],
            "educations": [
                {
                    "institution": f["etablissement"],
                    "degree": f["intitule"],
                    "field_of_study": f["specialite"],
                    "start_date": f"{f['annee_obtention'] - 2}-09-01",
                    "end_date": f"{f['annee_obtention']}-07-01",
                }
            ],
            "work_experiences": [
                {
                    "job_title": e["poste"],
                    "company": e["employeur"],
                    "start_date": e["debut"],
                    "end_date": e["fin"],
                    "city": app.compte.ville,
                }
            ],
        }

    def list_pieces(self, since=None):
        apps = self._dataset
        if self.identifiants_herites:
            return [
                PieceDTO(
                    source_id=f"F-{app.ancien_id}-{t}",
                    candidature_source_id=app.ancien_id,
                    type=t,
                    nom_fichier=f"{t}_{_slug(app.compte.nom)}.pdf",
                    storage_key=(
                        f"fixture://candidatures-spontanees/{app.ancien_id}/{t}.pdf"
                        if app.type == "spontanee"
                        else f"fixture://candidatures/{app.ancien_id}/{t}.pdf"
                    ),
                    content_type="application/pdf",
                    recue_le=app.date,
                )
                for app in apps
                for t in app.pieces_anciennes
            ]
        result = []
        for app in apps:
            app.source_id = self._source_id(app)
            if app.type == "concours":
                piece = self._piece_dossier(app)
            elif app.type == "spontanee" and "cv" not in app.pieces_anciennes:
                piece = None  # profil sans CV
            else:
                piece = self._piece_cv(app)
            if piece is not None:
                result.append(piece)
        return result

    # --- Pièces PDF ------------------------------------------------------
    def read_piece(
        self, storage_key: str, *, max_bytes: int | None = None, timeout: float | None = None
    ) -> bytes:
        # PDF générés en mémoire, quelques Ko : max_bytes et timeout sont sans objet ici.
        self._dataset  # noqa: B018  (initialise self._pdf_specs)
        if storage_key not in self._pdf_specs and storage_key.startswith("fixture://media/"):
            self.list_pieces()  # spécifications des dossiers et CV
        spec = self._pdf_specs.get(storage_key)
        if spec is None:
            # Jamais la clé dans le message : un chemin du site peut contenir la CIN.
            raise FileNotFoundError("Pièce fictive introuvable.")
        if spec["same_as"]:
            return self.read_piece(spec["same_as"])
        if spec["type"] == "dossier":
            return _render_dossier(spec)
        if spec.get("format") in ("doc", "docx"):
            return _doc_fictif(spec)
        return _render_pdf(spec)


MENTIONS_SITE = ("PASSABLE", "Assez_Bien", "BIEN", "TRES_BIEN")


def _nom_complet_site(i: int, nom: str, prenom: str) -> str:
    """Nom complet tel que saisi au site : « Prénom Nom », parfois « NOM Prénom » ou avec un
    nom composé à tiret (aucun découpage n'est jamais fait à l'import)."""
    if i % 4 == 0:
        return f"{nom.upper()} {prenom}"
    if i % 5 == 0 and " " in nom:
        return f"{prenom} {nom.replace(' ', '-')}"
    return f"{prenom} {nom}"


@dataclass
class _Compte:
    idx: int
    nom: str
    prenom: str
    sexe: str
    naissance: date
    email: str
    telephone: str
    ville: str
    region: str
    nom_complet: str

    @property
    def source_id(self) -> str:
        return f"U-{self.idx:04d}"

    @property
    def cin(self) -> str:
        return f"ZZ{100000 + self.idx * 37:06d}"

    @property
    def dossier(self) -> str:
        """Dossier opaque du compte au site (``u-<24 hex>``, fictif)."""
        return hashlib.sha256(f"compte-fictif-{self.idx}".encode()).hexdigest()[:24]


@dataclass
class _Application:
    ancien_id: str
    type: str
    compte: _Compte
    date: datetime
    declared: dict
    idx: int
    concours: dict | None = None
    poste: _Poste | None = None
    offre: dict | None = None
    years: float = 0.0
    niveau: int | None = None
    souhaits: SouhaitsDTO | None = None
    pieces_anciennes: tuple[str, ...] = ()
    dossier_identique_a: str | None = None
    source_id: str = ""

    @property
    def cible_libelle(self) -> str | None:
        if self.poste is not None:
            return self.poste.intitule
        return self.offre["intitule"] if self.offre else None

    @property
    def formation(self) -> dict:
        return self.declared["formation"][0]

    @property
    def experiences(self) -> list[dict]:
        return self.declared["experiences"]

    @property
    def secteur(self) -> str:
        if self.poste is not None:
            return self.poste.secteur
        return self.offre["secteur"] if self.offre else ""

    @property
    def code_niveau(self) -> str:
        """Niveau du profil (code du site) ; quelques libellés particuliers (règle 81)."""
        speciaux = {5: "NIVEAU_BAC+2", 6: "Plus Bac+5", 7: "SANS", 8: "Baccalauréat international"}
        if self.idx in speciaux:
            return speciaux[self.idx]
        return CODE_NIVEAU.get(self.niveau, "")

    @property
    def tranche(self) -> str:
        if not self.experiences:
            return ""
        y = self.years
        if y < 1:
            return "<1"
        if y < 3:
            return "1-2"
        if y < 5:
            return "3-5"
        return "5-10" if y <= 10 else ">10"

    @property
    def contenu_dossier(self) -> list[str]:
        """Documents du PDF « Documents » (bordereau compris : toujours 2 pages ou plus)."""
        types = ["bordereau", "cv"]
        types += [t for t in ("diplome", "attestation_travail") if t in self.pieces_anciennes]
        return types

    @property
    def nom_dossier(self) -> str:
        concours, poste = self.concours, self.poste
        dossier = f"user_{self.compte.cin}" if self.idx % 7 == 0 else f"u-{self.compte.dossier}"
        fichier = uuid.uuid5(identifiants.ESPACE_FIXTURE, f"documents:{self.ancien_id}")
        return (
            f"concour_applications/{_slug(concours['intitule'])}/{_slug(poste.intitule)}/"
            f"{dossier}/{fichier}.pdf"
        )


def _doc_fictif(spec: dict) -> bytes:
    """CV « Word 97 » fictif : en-tête OLE seul (non lu automatiquement, KAN-41 Q10)."""
    return b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + f"CV fictif {spec['candidat'].idx}".encode()


def _render_dossier(spec: dict) -> bytes:
    """Dossier « Documents » d'une candidature de concours : un PDF de plusieurs pages."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    c.setTitle("Dossier de candidature - document fictif")
    for t in spec["contenu"]:
        _dessiner_page(c, {**spec, "type": t})
        c.showPage()
    c.save()
    return buf.getvalue()


def _render_pdf(spec: dict) -> bytes:
    """PDF texte déterministe (``invariant=1`` : pas d'horodatage ni d'identifiant aléatoire)."""
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    c.setTitle(f"{spec['type']} - document fictif")
    _dessiner_page(c, spec)
    c.showPage()
    c.save()
    return buf.getvalue()


def _dessiner_page(c, spec: dict) -> None:
    cand: _Compte = spec["candidat"]
    declared = spec["declared"]
    width, height = A4
    y = height - 2.5 * cm

    def line(text: str, size: int = 11, gap: float = 0.6):
        nonlocal y
        c.setFont("Helvetica", size)
        c.drawString(2 * cm, y, text)
        y -= gap * cm

    line("DOCUMENT FICTIF — GÉNÉRÉ POUR LES TESTS", 8)
    t = spec["type"]
    nom_complet = f"{cand.prenom} {cand.nom}"
    if t == "bordereau":
        line("DOSSIER DE CANDIDATURE", 16, 1.2)
        line(f"Poste : {spec['cible']}")
        line("Pièces regroupées : " + ", ".join(x for x in spec["contenu"] if x != "bordereau"))
    elif t == "cv":
        line("CURRICULUM VITAE", 16, 1)
        line(nom_complet, 13)
        line(f"{cand.email} — {cand.telephone} — {cand.ville}")
        if spec.get("version", 1) > 1:
            line("Version mise à jour")
        line("")
        line("FORMATION", 12)
        for f in declared["formation"]:
            line(f"{f['annee_obtention']} : {f['intitule']} — {f['etablissement']}")
        line("")
        line("EXPÉRIENCE PROFESSIONNELLE", 12)
        for e in declared["experiences"]:
            debut = e["debut"] or "date non précisée"
            fin = e["fin"] or "aujourd'hui"
            line(f"{debut} → {fin} : {e['poste']} — {e['employeur']}")
    elif t == "diplome":
        f = declared["formation"][0]
        line(f["etablissement"].upper(), 14, 1.2)
        line("DIPLÔME", 18, 1.2)
        line(f"Décerné à {nom_complet}, né(e) le {cand.naissance:%d/%m/%Y}")
        line(f"Intitulé : {f['intitule']}")
        line(f"Niveau : {f['niveau']} — Spécialité : {f['specialite'] or 'générale'}")
        line(f"Année d'obtention : {f['annee_obtention']}")
    elif t == "attestation_travail":
        line("ATTESTATION DE TRAVAIL", 16, 1.2)
        for e in declared["experiences"]:
            debut = e["debut"] or "(date non précisée)"
            fin = e["fin"] or "ce jour"
            line(f"{e['employeur']} atteste que {nom_complet}, CIN {cand.cin},")
            line(f"a occupé le poste de {e['poste']} du {debut} au {fin}.", gap=0.9)
    else:
        line("LETTRE DE MOTIVATION", 16, 1.2)
        line(f"{nom_complet}")
        if spec.get("spontanee"):
            line("Objet : Candidature spontanée")
            line("Madame, Monsieur, je vous adresse ma candidature spontanée pour votre vivier.")
            return
        line(f"Objet : candidature au poste « {spec['cible']} »")
        line("Madame, Monsieur, je vous prie de trouver ci-joint mon dossier de candidature.")
