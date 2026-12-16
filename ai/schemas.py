"""Schémas Pydantic des sorties IA. Toute réponse est validée avant usage."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class DiplomeExtrait(BaseModel):
    intitule: str
    niveau: str | None = Field(None, description="Ex. « Bac+5 », tel qu'écrit ou déduit.")
    specialite: str | None = None
    etablissement: str | None = None
    annee_obtention: int | None = None


class ExperienceExtraite(BaseModel):
    employeur: str | None = None
    poste: str | None = None
    debut: str | None = Field(None, description="Date ISO AAAA-MM-JJ si connue.")
    fin: str | None = Field(None, description="Date ISO, ou null si poste en cours.")
    extrait: str = Field("", description="Passage du document justifiant ces dates.")


class ExtractionCV(BaseModel):
    """Données structurées extraites d'un CV, d'un diplôme ou d'une attestation.

    Les dates et intitulés sont extraits par l'IA ; les calculs (années d'expérience,
    comparaison des niveaux) restent faits par le code déterministe.
    """

    nom_complet: str | None = None
    diplomes: list[DiplomeExtrait] = Field(default_factory=list)
    experiences: list[ExperienceExtraite] = Field(default_factory=list)
    competences: list[str] = Field(default_factory=list)
    confiance: float = Field(ge=0, le=1)
    remarques: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------------------
# Lecture des pièces par type (KAN-41, règle 8)
# --------------------------------------------------------------------------------------
# ``extra="forbid"`` : un champ inattendu (ex. « sexe », « date_naissance ») fait rejeter
# toute la réponse (règles 9 et 10). Les dates restent des chaînes ISO : leur interprétation
# est faite par le code déterministe (``apps.documents.services``).

_DATE = "Date ISO AAAA-MM-JJ, ou null si absente ou illisible."
_EXTRAIT = "Passage exact du document qui justifie ces informations."


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FormationLue(_Strict):
    intitule: str = Field(description="Intitulé du diplôme tel qu'écrit.")
    niveau: str | None = Field(None, description="Niveau tel qu'écrit (ex. « Bac+5 », « Master »).")
    specialite: str | None = None
    etablissement: str | None = None
    annee_obtention: int | None = None
    extrait: str = Field("", description=_EXTRAIT)


class ExperienceLue(_Strict):
    employeur: str | None = None
    poste: str | None = Field(None, description="Intitulé du poste occupé.")
    debut: str | None = Field(None, description=_DATE)
    fin: str | None = Field(None, description=_DATE + " Null si le poste est en cours.")
    en_cours: bool = False
    extrait: str = Field("", description=_EXTRAIT)


class LectureCV(_Strict):
    nom_titulaire: str | None = Field(None, description="Nom du titulaire tel qu'écrit (jetons).")
    formations: list[FormationLue] = Field(default_factory=list)
    experiences: list[ExperienceLue] = Field(default_factory=list)
    competences: list[str] = Field(default_factory=list)
    confiance: float = Field(ge=0, le=1, description="Confiance globale dans l'extraction.")
    remarques: list[str] = Field(default_factory=list)


class LectureDiplome(_Strict):
    nom_titulaire: str | None = None
    intitule: str | None = None
    niveau: str | None = None
    specialite: str | None = None
    etablissement: str | None = None
    date_obtention: str | None = Field(None, description=_DATE)
    annee_obtention: int | None = None
    extrait: str = Field("", description=_EXTRAIT)
    confiance: float = Field(ge=0, le=1)
    remarques: list[str] = Field(default_factory=list)


class PeriodeAttestee(_Strict):
    poste: str | None = None
    debut: str | None = Field(None, description=_DATE)
    fin: str | None = Field(None, description=_DATE + " Null si l'emploi est en cours.")
    en_cours: bool = False
    extrait: str = Field("", description=_EXTRAIT)


class LectureAttestation(_Strict):
    nom_titulaire: str | None = None
    employeur: str | None = None
    periodes: list[PeriodeAttestee] = Field(default_factory=list)
    date_attestation: str | None = Field(None, description=_DATE)
    confiance: float = Field(ge=0, le=1)
    remarques: list[str] = Field(default_factory=list)


class SegmentDossier(_Strict):
    """Partie d'un dossier combiné : un document (pages consécutives) et ses données.

    Seul le bloc correspondant à ``type_document`` est renseigné (contrôlé par le code)."""

    type_document: Literal["cv", "diplome", "attestation_travail", "autre"]
    page_debut: int = Field(ge=1, description="Première page du document (1 = première page).")
    page_fin: int = Field(ge=1, description="Dernière page du document.")
    cv: LectureCV | None = None
    diplome: LectureDiplome | None = None
    attestation: LectureAttestation | None = None
    description: str = Field(
        "",
        description="Pour « autre » : nature du document (ex. relevé de notes), sans donnée personnelle.",
    )


class LectureDossier(_Strict):
    """Dossier combiné (champ « Documents » du site) : pages classées par document."""

    segments: list[SegmentDossier] = Field(default_factory=list)
    confiance: float = Field(ge=0, le=1)
    remarques: list[str] = Field(default_factory=list)


# --------------------------------------------------------------------------------------
# Adéquation CV / offre d'emploi (KAN-43, règles 12 à 22)
# --------------------------------------------------------------------------------------
# L'IA ne renvoie que des statuts et niveaux discrets, des justifications et des citations :
# aucune note sur 100 ni score global (règle 18). Toute note et tout score sont calculés par le
# code (``apps.adequation.calcul``), et chaque citation est vérifiée mot pour mot (règle 19).

CodeCritere = Literal[
    "competences",
    "experience_pertinence",
    "experience_duree",
    "niveau",
    "specialite",
    "langues",
    "secteur",
]
_CITATION_CV = "Passage recopié mot pour mot du CV (vide si aucun)."
_CITATION_FICHE = "Passage recopié mot pour mot de la fiche de poste."


class CompetenceEvaluee(_Strict):
    libelle: str = Field(description="Libellé exact de la compétence, tel que fourni par l'offre.")
    statut: Literal["couverte", "partielle", "non_trouvee"]
    justification: str = Field(description="Une phrase factuelle, sans jugement sur la personne.")
    extrait_cv: str = Field("", description=_CITATION_CV + " Obligatoire sauf « non_trouvee ».")


class ExigenceDeduite(_Strict):
    """Exigence déduite de la fiche de poste quand l'offre ne liste aucune compétence (règle 13)."""

    libelle: str = Field(description="Exigence courte (ex. « Gestion de la paie »).")
    citation_fiche: str = Field(description=_CITATION_FICHE)
    statut: Literal["couverte", "partielle", "non_trouvee"]
    justification: str
    extrait_cv: str = Field("", description=_CITATION_CV + " Obligatoire sauf « non_trouvee ».")


class NiveauJustifie(_Strict):
    niveau: int = Field(
        ge=0, le=4, description="0 aucune, 1 faible, 2 partielle, 3 bonne, 4 forte."
    )
    justification: str
    extrait_cv: str = Field("", description=_CITATION_CV)


class LangueExigee(_Strict):
    langue: str = Field(description="Langue exigée par la fiche de poste (ex. « Anglais »).")
    citation_fiche: str = Field(description=_CITATION_FICHE)
    statut: Literal["attestee", "non_trouvee"]
    extrait_cv: str = Field("", description=_CITATION_CV + " Obligatoire si « attestee ».")


class PointFortAdequation(_Strict):
    texte: str = Field(description="Point fort, une phrase courte.")
    critere: CodeCritere
    competence: str | None = Field(
        None, description="Libellé de la compétence concernée, s'il y a lieu."
    )
    extrait_cv: str = Field(description=_CITATION_CV)


class EcartAdequation(_Strict):
    texte: str = Field(
        description="Écart, formulé de façon neutre (jamais comme un motif de rejet)."
    )
    critere: CodeCritere
    exigence: str = Field(
        description="Exigence de l'offre concernée : libellé de compétence ou citation de la fiche."
    )
    extrait_cv: str = Field("", description=_CITATION_CV)


class QuestionEntretien(_Strict):
    question: str = Field(
        description="Question sur les compétences, expériences, formation, langues ou motivation."
    )
    critere: CodeCritere
    exigence: str = Field("", description="Exigence de l'offre à laquelle la question se rapporte.")
    extrait_cv: str = Field("", description=_CITATION_CV)


class AdequationCV(_Strict):
    """Sortie de l'analyse d'adéquation (prompt ``adequation_cv``)."""

    competences: list[CompetenceEvaluee] = Field(default_factory=list)
    exigences_deduites: list[ExigenceDeduite] = Field(default_factory=list)
    pertinence_experiences: NiveauJustifie | None = None
    secteur: NiveauJustifie | None = None
    proximite_specialite: NiveauJustifie | None = None
    langues: list[LangueExigee] = Field(default_factory=list)
    points_forts: list[PointFortAdequation] = Field(default_factory=list)
    ecarts: list[EcartAdequation] = Field(default_factory=list)
    questions: list[QuestionEntretien] = Field(default_factory=list)


# --------------------------------------------------------------------------------------
# Notation sur grille d'un poste de concours (KAN-47, règles 28 à 30)
# --------------------------------------------------------------------------------------
# L'IA ne propose qu'un **niveau** de l'échelle décrite de chaque critère, une justification et
# des citations : aucune note, aucun score global, aucune pondération, aucun barème, aucun
# classement ni recommandation (CA18). Les notes sont calculées par le code
# (``apps.evaluation.grille_calcul``) et chaque citation est vérifiée mot pour mot.


class CitationGrille(_Strict):
    document: str = Field(
        description="Référence du document cité : « D1 », « D2 »… ou « DD » (données déclarées)."
    )
    citation: str = Field(description="Passage recopié mot pour mot du document cité.")


class CritereGrilleNote(_Strict):
    code: str = Field(description="Code du critère, tel que fourni (« k1 », « k2 »…).")
    statut: Literal["evalue", "non_evaluable", "incertain"]
    niveau: int | None = Field(
        None, ge=0, description="Niveau de l'échelle du critère ; null sauf si « evalue »."
    )
    justification: str = Field(
        description="Deux phrases au plus, factuelles, sans jugement sur la personne."
    )
    extraits: list[CitationGrille] = Field(
        default_factory=list, description="0 à 3 citations exactes du dossier."
    )


class ScoreGrille(_Strict):
    """Sortie de la notation sur grille (prompt ``score_grille``)."""

    criteres: list[CritereGrilleNote] = Field(default_factory=list)
