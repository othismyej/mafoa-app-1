"""Pseudonymisation avant envoi à l'IA (loi 09-08 / CNDP).

Remplace nom, prénom, CIN, téléphone et email par des jetons stables. La table de
correspondance reste côté serveur et permet de ré-identifier la réponse.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
# Téléphones marocains : 06/07/05 ou +212 / 00212, avec séparateurs éventuels.
PHONE_RE = re.compile(r"(?:\+212|00212|0)\s?[5-7](?:[\s.-]?\d{2}){4}")
# CIN marocaine : 1 ou 2 lettres (toute casse) suivies de 3 à 6 chiffres.
CIN_RE = re.compile(r"\b[A-Z]{1,2}\d{3,6}\b", re.IGNORECASE)


def _plier(texte: str) -> tuple[str, list[int]]:
    """Texte sans accents (NFKD, marques combinantes retirées) et, pour chaque caractère du
    texte plié, l'indice du caractère d'origine dont il provient."""
    plie: list[str] = []
    origine: list[int] = []
    for i, car in enumerate(texte):
        for c in unicodedata.normalize("NFKD", car):
            if not unicodedata.combining(c):
                plie.append(c)
                origine.append(i)
    return "".join(plie), origine


def _ordre_masquage(valeur: str) -> tuple:
    """Ordre de masquage déterministe : les plus longues d'abord (« El Amrani » avant
    « Amrani »), puis ordre alphabétique (sans casse, puis exact) à longueur égale. Sans ce tri
    secondaire, l'ordre d'un ensemble dépendrait du hachage des chaînes (aléatoire d'un
    processus à l'autre) et la numérotation des jetons changerait d'un appel IA à l'autre."""
    return (-len(valeur), valeur.casefold(), valeur)


@dataclass
class Pseudonymizer:
    mapping: dict[str, str] = field(default_factory=dict)
    _counters: dict[str, int] = field(default_factory=dict)

    def _token(self, kind: str, value: str) -> str:
        for token, original in self.mapping.items():
            if original == value and token.startswith(f"[{kind}_"):
                return token
        self._counters[kind] = self._counters.get(kind, 0) + 1
        token = f"[{kind}_{self._counters[kind]}]"
        self.mapping[token] = value
        return token

    def pseudonymize(
        self,
        text: str,
        known_names: list[str] | None = None,
        known_values: dict[str, list[str]] | None = None,
    ) -> str:
        """``known_values`` : autres valeurs connues à masquer, par nature de jeton (ex.
        ``{"NAISSANCE": ["14/03/1990", "1990-03-14"]}``, KAN-41)."""
        text = EMAIL_RE.sub(lambda m: self._token("EMAIL", m.group(0)), text)
        text = PHONE_RE.sub(lambda m: self._token("TEL", m.group(0)), text)
        text = CIN_RE.sub(lambda m: self._token("CIN", m.group(0)), text)
        for kind, values in (known_values or {}).items():
            for value in sorted({v for v in values if v}, key=_ordre_masquage):
                pattern = re.compile(rf"(?<!\w){re.escape(value)}(?!\w)", re.IGNORECASE)
                text = pattern.sub(lambda m, k=kind: self._token(k, m.group(0)), text)
        # Les noms en dernier : sinon ils casseraient la détection des emails.
        names = sorted({n for n in (known_names or []) if n and len(n) > 1}, key=_ordre_masquage)
        for name in names:
            text = self._masquer_nom(text, name)
        return text

    def _masquer_nom(self, text: str, name: str) -> str:
        """Remplace ``name`` sans tenir compte de la casse ni des accents (« Saadi » masque
        « SAÂDI ») : recherche sur les formes pliées, remplacement sur le texte d'origine. Les
        jetons sont attribués dans l'ordre d'apparition, comme avec ``re.sub``."""
        nom_plie, _ = _plier(name)
        if not nom_plie.strip():
            return text
        plie, origine = _plier(text)
        pattern = re.compile(rf"\b{re.escape(nom_plie)}\b", re.IGNORECASE)
        morceaux: list[str] = []
        curseur = 0
        for m in pattern.finditer(plie):
            if m.start() == m.end():
                continue
            debut, fin = origine[m.start()], origine[m.end() - 1] + 1
            if debut < curseur:
                continue
            morceaux.append(text[curseur:debut])
            morceaux.append(self._token("NOM", text[debut:fin]))
            curseur = fin
        if not morceaux:
            return text
        morceaux.append(text[curseur:])
        return "".join(morceaux)

    def restore(self, text: str) -> str:
        for token, original in self.mapping.items():
            text = text.replace(token, original)
        return text
