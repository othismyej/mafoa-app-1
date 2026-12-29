"""Traduction à l'affichage des libellés stockés en français (KAN-50).

Les explications des moteurs (critère d'éligibilité, raison d'une note sur grille) sont écrites
en base en français et ne changent jamais de valeur (traçabilité, recours). À l'affichage, un
texte **fixe** (sans valeur variable) est passé à ``gettext`` : il est traduit si le catalogue
le connaît, rendu tel quel sinon. Les phrases composées avec des valeurs (« Expérience calculée
3,50 an(s)… ») restent en français : leur traduction exigerait de stocker un code et des
paramètres (hors périmètre, voir la spec KAN-50).

Les littéraux ci-dessous sont les copies exactes des textes écrits par les moteurs ; un test
vérifie qu'ils figurent toujours dans le code source correspondant (aucune dérive silencieuse).
Le moteur d'éligibilité reste ainsi du code pur, sans dépendance à Django.
"""

from __future__ import annotations

from django.utils.translation import gettext, gettext_noop

#: Libellés des critères d'éligibilité (``details[].libelle``), indexés par code pour le test.
LIBELLES_CRITERES_ELIGIBILITE = {
    "niveau_etudes": gettext_noop("Niveau d'études"),
    "specialite": gettext_noop("Spécialité"),
    "experience": gettext_noop("Expérience"),
    "autres": gettext_noop("Autres critères"),
}

#: Raisons fixes du moteur d'éligibilité (``apps/evaluation/eligibility/engine.py``).
RAISONS_ELIGIBILITE = (
    gettext_noop("Aucun niveau exigé."),
    gettext_noop(
        "Écart entre le diplôme déclaré et le niveau du profil : appréciation humaine requise."
    ),
    gettext_noop("Aucun diplôme déclaré."),
    gettext_noop("Niveau partiel : appréciation humaine requise."),
    gettext_noop("Toute spécialité acceptée."),
    gettext_noop("Aucune spécialité déclarée sur un diplôme du niveau exigé."),
    gettext_noop(
        "Pas de correspondance automatique avec les spécialités acceptées : "
        "appréciation humaine requise."
    ),
    gettext_noop("Aucune exigence d'expérience."),
    gettext_noop("Expérience non renseignée."),
    gettext_noop("Critères non automatisés, vérification humaine requise."),
)

#: Raisons d'état d'une note de critère (``apps/evaluation/notation.py``).
RAISONS_NOTATION = (
    gettext_noop("absent de la réponse"),
    gettext_noop("incertitude signalée par l’IA"),
    gettext_noop("Aucune information dans le dossier pour ce critère"),
    gettext_noop("niveau hors échelle"),
    gettext_noop("plusieurs propositions pour ce critère"),
    gettext_noop("extrait non retrouvé"),
    gettext_noop("source non attendue"),
    gettext_noop("extrait trop court pour fonder une note"),
    gettext_noop("pièce numérisée : extrait non vérifiable mot pour mot"),
    gettext_noop("aucune citation vérifiable"),
    gettext_noop("contenu suspect dans le dossier"),
    gettext_noop("aucune source exploitable"),
)

_CONNUS = frozenset(
    (*LIBELLES_CRITERES_ELIGIBILITE.values(), *RAISONS_ELIGIBILITE, *RAISONS_NOTATION)
)


def traduire(texte):
    """Traduit un texte stocké s'il fait partie des libellés fixes connus, sinon le rend tel quel.

    Limité aux textes connus : un texte libre (saisi ou produit par l'IA) n'est jamais passé au
    catalogue, même s'il coïncidait avec une autre chaîne de l'interface.
    """
    if isinstance(texte, str) and texte in _CONNUS:
        return gettext(texte)
    return texte
