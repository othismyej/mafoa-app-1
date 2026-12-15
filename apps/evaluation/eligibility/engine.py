"""Moteur d'éligibilité déterministe.

Entrées : profil du candidat (diplômes, expériences) et critères du poste.
Sortie : verdict global + verdict et raison pour chaque critère.

Principe de prudence : « non éligible » n'est rendu que lorsqu'un critère est
certainement non rempli à partir de données complètes et cohérentes. Toute donnée
manquante, illisible ou ambiguë donne « à vérifier ».
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal
from enum import StrEnum

from . import referentiels
from .experience import Periode, ResultatExperience, compute_experience
from .levels import INCONNU, NiveauEtudes, NiveauLu, lire_niveau
from .specialites import match_specialite

#: 2.0.0 (KAN-46) : niveaux partiels et codes du site, niveau déclaré du profil, tranches
#: d'expérience déclarées.
ENGINE_VERSION = "2.0.0"


class Verdict(StrEnum):
    ELIGIBLE = "eligible"
    NON_ELIGIBLE = "non_eligible"
    A_VERIFIER = "a_verifier"


@dataclass(frozen=True)
class Diplome:
    intitule: str = ""
    niveau: str | NiveauEtudes | None = None
    specialite: str = ""
    annee_obtention: int | None = None

    def niveau_lu(self) -> NiveauLu:
        if isinstance(self.niveau, NiveauEtudes):
            return NiveauLu(self.niveau)
        lu = lire_niveau(self.niveau)
        return lu if lu.niveau is not None else lire_niveau(self.intitule)

    def niveau_resolu(self) -> NiveauEtudes | None:
        return self.niveau_lu().niveau


@dataclass(frozen=True)
class ProfilCandidat:
    diplomes: list[Diplome] = field(default_factory=list)
    # None = information non fournie ; [] = aucune expérience déclarée.
    experiences: list[Periode] | None = None
    #: Code de niveau du profil du site (« Bac+2 », « NIVEAU_BAC+2 »…), KAN-46 règle 11.
    niveau_declare: str | None = None
    #: Code de tranche d'expérience déclarée (« 3-5 »…), KAN-46 règle 14. Jamais une période.
    experience_declaree: str | None = None


@dataclass(frozen=True)
class CriteresPoste:
    date_reference: date
    niveau_min: NiveauEtudes | None = None
    #: Minimum « Niveau … » du site (études suivies sans le diplôme), KAN-46 règle 7.
    niveau_min_partiel: bool = False
    #: Code du site du minimum, pour l'affichage (« NIVEAU_BAC+2 »).
    niveau_min_code: str = ""
    specialites: list[str] = field(default_factory=list)
    experience_min: Decimal | None = None
    experience_max: Decimal | None = None
    autres_criteres: str = ""


@dataclass
class ResultatCritere:
    critere: str
    libelle: str
    verdict: Verdict
    raison: str
    attendu: str = ""
    constate: str = ""


@dataclass
class ResultatEligibilite:
    verdict: Verdict
    criteres: list[ResultatCritere]
    experience: ResultatExperience | None = None
    version: str = ENGINE_VERSION

    @property
    def justification(self) -> str:
        return " ".join(f"[{c.libelle}] {c.raison}" for c in self.criteres)

    def details(self) -> list[dict]:
        return [{**asdict(c), "verdict": c.verdict.value} for c in self.criteres]


def _fmt_years(value: Decimal) -> str:
    return f"{value:.2f}".replace(".", ",") + " an(s)"


def _libelle_lu(lu: NiveauLu) -> str:
    label = lu.niveau.label if lu.niveau is not None else "non déterminé"
    return f"{label} (niveau partiel)" if lu.partiel else label


def check_niveau(profil: ProfilCandidat, criteres: CriteresPoste) -> ResultatCritere:
    """Critère « Niveau d'études » (KAN-46, règles 10 et 11).

    Un niveau partiel (« Niveau Bac+2 ») se place entre le niveau validé et le suivant ; il n'est
    jamais surclassé. Un écart de rang partiel ne donne jamais « non éligible ».
    """
    libelle = "Niveau d'études"
    if criteres.niveau_min is None:
        return ResultatCritere("niveau_etudes", libelle, Verdict.ELIGIBLE, "Aucun niveau exigé.")
    minimum = NiveauLu(criteres.niveau_min, criteres.niveau_min_partiel)
    nom_min = (
        referentiels.libelle_niveau_site(criteres.niveau_min_code)
        if referentiels.code_niveau_connu(criteres.niveau_min_code)
        else _libelle_lu(minimum)
    )
    attendu = f"{nom_min} minimum"

    lus = [d.niveau_lu() for d in profil.diplomes]
    connus = [lu for lu in lus if lu.niveau is not None]
    inconnus = [
        d.intitule or str(d.niveau)
        for d, lu in zip(profil.diplomes, lus, strict=True)
        if lu.niveau is None
    ]
    diplome = max(connus, key=lambda lu: lu.rang) if connus else None
    declare = referentiels.niveau_candidat(profil.niveau_declare)
    declare = declare if declare.niveau is not None else None

    def resultat(verdict: Verdict, raison: str, constate: str) -> ResultatCritere:
        return ResultatCritere("niveau_etudes", libelle, verdict, raison, attendu, constate)

    if diplome is not None and declare is not None and diplome.niveau != declare.niveau:
        constate = (
            f"{_libelle_lu(diplome)} (diplôme) ; "
            f"{referentiels.constate_niveau_site(profil.niveau_declare)} (profil)"
        )
        return resultat(
            Verdict.A_VERIFIER,
            "Écart entre le diplôme déclaré et le niveau du profil : appréciation humaine requise.",
            constate,
        )
    if diplome is not None:
        candidat, constate = diplome, _libelle_lu(diplome)
    elif declare is not None:
        candidat = declare
        constate = referentiels.constate_niveau_site(profil.niveau_declare)
    else:
        candidat = INCONNU
        constate = "non déterminé" if profil.diplomes or profil.niveau_declare else ""

    if candidat.niveau is None:
        if inconnus:
            raison = "Niveau non reconnu pour : " + ", ".join(inconnus) + "."
        elif profil.niveau_declare:
            raison = (
                "Niveau du profil non exploitable : "
                f"« {referentiels.libelle_niveau_site(profil.niveau_declare)} »."
            )
        else:
            raison = "Aucun diplôme déclaré."
        return resultat(Verdict.A_VERIFIER, raison, constate)
    if candidat.rang >= minimum.rang:
        return resultat(Verdict.ELIGIBLE, f"Niveau {constate} ≥ {nom_min}.", constate)
    if inconnus:
        return resultat(
            Verdict.A_VERIFIER,
            "Niveau non reconnu pour : " + ", ".join(inconnus) + ".",
            constate,
        )
    if candidat.partiel or minimum.partiel:
        return resultat(
            Verdict.A_VERIFIER, "Niveau partiel : appréciation humaine requise.", constate
        )
    return resultat(
        Verdict.NON_ELIGIBLE,
        f"Niveau le plus élevé {constate} < {nom_min} exigé.",
        constate,
    )


def check_specialite(profil: ProfilCandidat, criteres: CriteresPoste) -> ResultatCritere:
    libelle = "Spécialité"
    if not criteres.specialites:
        return ResultatCritere(
            "specialite", libelle, Verdict.ELIGIBLE, "Toute spécialité acceptée."
        )
    attendu = " ; ".join(criteres.specialites)
    # Seuls les diplômes qui atteignent le niveau exigé (ou de niveau inconnu) comptent.
    diplomes = [
        d
        for d in profil.diplomes
        if criteres.niveau_min is None
        or d.niveau_resolu() is None
        or d.niveau_resolu() >= criteres.niveau_min
    ]
    constates = [d.specialite for d in diplomes if d.specialite]
    # Un diplôme de niveau connu et suffisant l'emporte ; un diplôme de niveau inconnu
    # dont la spécialité correspond ne permet pas de conclure (« à vérifier »).
    a_verifier = None
    for d in diplomes:
        accepted, how = match_specialite(d.specialite, criteres.specialites)
        if not accepted:
            continue
        if criteres.niveau_min is not None and d.niveau_resolu() is None:
            a_verifier = a_verifier or (d, accepted)
            continue
        return ResultatCritere(
            "specialite",
            libelle,
            Verdict.ELIGIBLE,
            f"« {d.specialite} » correspond à « {accepted} » ({how}).",
            attendu,
            d.specialite,
        )
    if a_verifier:
        d, accepted = a_verifier
        return ResultatCritere(
            "specialite",
            libelle,
            Verdict.A_VERIFIER,
            f"« {d.specialite} » correspond à « {accepted} », mais le niveau du diplôme "
            f"« {d.intitule or d.niveau} » n'est pas reconnu.",
            attendu,
            d.specialite,
        )
    raison = (
        "Aucune spécialité déclarée sur un diplôme du niveau exigé."
        if not constates
        else "Pas de correspondance automatique avec les spécialités acceptées : "
        "appréciation humaine requise."
    )
    return ResultatCritere(
        "specialite", libelle, Verdict.A_VERIFIER, raison, attendu, " ; ".join(constates)
    )


def _raison_tranche(code: str | None, minimum: Decimal | None) -> str:
    """Tranche déclarée citée dans la raison (KAN-46, règle 14) : jamais un nombre d'années,
    jamais seule un « éligible » ni un « non éligible »."""
    if not code:
        return ""
    libelle = referentiels.libelle_tranche(code)
    if minimum is None or code not in referentiels.TRANCHES:
        return f" Tranche déclarée « {libelle} » (déclaratif, à vérifier)."
    position = referentiels.LIBELLES_COMPARAISON[referentiels.comparer_tranche(code, minimum)]
    return f" Tranche déclarée « {libelle} » : {position} (déclaratif, à vérifier)."


def check_experience(
    profil: ProfilCandidat, criteres: CriteresPoste
) -> tuple[ResultatCritere, ResultatExperience | None]:
    libelle = "Expérience"
    mini, maxi = criteres.experience_min, criteres.experience_max
    if mini is None and maxi is None:
        return ResultatCritere(
            "experience", libelle, Verdict.ELIGIBLE, "Aucune exigence d'expérience."
        ), None
    attendu_parts = []
    if mini is not None:
        attendu_parts.append(f"≥ {_fmt_years(mini)}")
    if maxi is not None:
        attendu_parts.append(f"≤ {_fmt_years(maxi)}")
    attendu = " et ".join(attendu_parts)
    if profil.experiences is None:
        return ResultatCritere(
            "experience",
            libelle,
            Verdict.A_VERIFIER,
            "Expérience non renseignée." + _raison_tranche(profil.experience_declaree, mini),
            attendu,
            referentiels.libelle_tranche(profil.experience_declaree)
            if profil.experience_declaree
            else "",
        ), None

    exp = compute_experience(profil.experiences, criteres.date_reference)
    constate = _fmt_years(exp.annees) + f" au {criteres.date_reference:%d/%m/%Y}"
    notes = (" " + " ".join(exp.avertissements)) if exp.avertissements else ""

    too_low = mini is not None and exp.annees < mini
    too_high = maxi is not None and exp.annees > maxi

    if not too_low and not too_high:
        # Une période écartée (incohérente) ne bloque pas si le total suffit : elle est
        # mentionnée dans la raison et donnera lieu à une anomalie.
        return ResultatCritere(
            "experience",
            libelle,
            Verdict.ELIGIBLE,
            f"Expérience calculée {_fmt_years(exp.annees)} conforme ({attendu}).{notes}",
            attendu,
            constate,
        ), exp

    # Une période non comptée pourrait combler un manque : prudence.
    if too_low and (exp.incertain or exp.incoherent):
        return ResultatCritere(
            "experience",
            libelle,
            Verdict.A_VERIFIER,
            f"Expérience calculée {_fmt_years(exp.annees)} insuffisante, mais certaines "
            f"périodes n'ont pas pu être comptées.{notes}",
            attendu,
            constate,
        ), exp
    if too_high and exp.incoherent:
        return ResultatCritere(
            "experience",
            libelle,
            Verdict.A_VERIFIER,
            f"Expérience calculée {_fmt_years(exp.annees)} au-delà du maximum, avec des "
            f"dates incohérentes.{notes}",
            attendu,
            constate,
        ), exp
    sens = "inférieure au minimum" if too_low else "supérieure au maximum"
    return ResultatCritere(
        "experience",
        libelle,
        Verdict.NON_ELIGIBLE,
        f"Expérience calculée {_fmt_years(exp.annees)} {sens} ({attendu}).{notes}",
        attendu,
        constate,
    ), exp


def evaluate(profil: ProfilCandidat, criteres: CriteresPoste) -> ResultatEligibilite:
    resultats = [check_niveau(profil, criteres), check_specialite(profil, criteres)]
    res_exp, exp = check_experience(profil, criteres)
    resultats.append(res_exp)
    if criteres.autres_criteres.strip():
        resultats.append(
            ResultatCritere(
                "autres",
                "Autres critères",
                Verdict.A_VERIFIER,
                "Critères non automatisés, vérification humaine requise.",
                criteres.autres_criteres.strip(),
            )
        )

    verdicts = {r.verdict for r in resultats}
    if Verdict.NON_ELIGIBLE in verdicts:
        verdict = Verdict.NON_ELIGIBLE
    elif Verdict.A_VERIFIER in verdicts:
        verdict = Verdict.A_VERIFIER
    else:
        verdict = Verdict.ELIGIBLE
    return ResultatEligibilite(verdict=verdict, criteres=resultats, experience=exp)
