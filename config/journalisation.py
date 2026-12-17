"""Journaux techniques en JSON, une ligne par événement (KAN-23).

Utilisé en production (``config/settings/prod.py``). Objectif : des journaux exploitables par
``docker compose logs`` ou un collecteur, sans données personnelles.

- Le message est celui du code applicatif, qui ne journalise que des identifiants techniques
  (``#pk``, types d'exception) — règle du projet, à conserver.
- Pour une exception, seuls le **type** et la **pile d'appels** (fichier, ligne, fonction) sont
  écrits, jamais le message de l'exception : une erreur de base ou de validation peut citer une
  valeur (email, nom, CIN). Les variables locales ne sont jamais écrites.
- Les attributs ``request`` (objet Django) ajoutés par ``django.request`` ne sont pas sérialisés.
- :class:`FiltreDonneesPersonnelles` (filtre du handler de production) retire en plus le texte
  des exceptions que Celery et ``django.db`` insèrent DANS le message lui-même (« Task …
  raised unexpected: ValueError('candidat@…') », requêtes SQL et leurs paramètres).
"""

import json
import logging
import traceback
from datetime import UTC, datetime

MASQUE = "<masqué>"


def _nom_exception(valeur) -> str:
    """Type d'une exception, ou de sa représentation (« ValueError('…') » → « ValueError »)."""
    if isinstance(valeur, BaseException):
        return type(valeur).__qualname__
    texte = str(valeur)
    nom = texte.split("(", 1)[0].strip()
    return nom if nom.replace(".", "").replace("_", "").isalnum() else MASQUE


class FiltreDonneesPersonnelles(logging.Filter):
    """Réécrit les messages des journaux ``celery.*`` et ``django.db.*`` (KAN-23).

    - ``celery.*`` : la valeur ``exc`` des messages d'échec, de nouvel essai ou de rejet de
      tâche devient le seul type de l'exception ; les arguments (``args``, ``kwargs``) et la
      trace de Celery ne figurent pas dans le message. Toute exception passée en argument
      positionnel est réduite à son type.
    - ``django.db.*`` : les arguments du message (requête SQL, paramètres) sont retirés ;
      seul le gabarit fixe du message reste, suivi de ``<masqué>``.

    Le filtre laisse toujours passer l'enregistrement (il ne supprime rien).
    """

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name.startswith("celery"):
            self._celery(record)
        elif record.name.startswith("django.db"):
            if record.args:
                record.msg = f"{record.msg} {MASQUE}"
                record.args = None
            for attribut in ("sql", "params"):
                if hasattr(record, attribut):
                    setattr(record, attribut, MASQUE)
        return True

    @staticmethod
    def _celery(record: logging.LogRecord) -> None:
        args = record.args
        if isinstance(args, dict):
            args = dict(args)  # copie : le contexte de Celery n'est jamais modifié
            if "exc" in args:
                if record.exc_info and record.exc_info[0] is not None:
                    nom = record.exc_info[0].__qualname__
                else:
                    nom = _nom_exception(args["exc"])
                args["exc"] = nom
            for cle in ("args", "kwargs", "traceback", "return_value"):
                if cle in args:
                    args[cle] = MASQUE
            record.args = args
        elif isinstance(args, tuple):
            record.args = tuple(
                _nom_exception(a) if isinstance(a, BaseException) else a for a in args
            )
        if hasattr(record, "data"):
            record.data = MASQUE


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entree = {
            "time": datetime.fromtimestamp(record.created, tz=UTC).isoformat(
                timespec="milliseconds"
            ),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        status = getattr(record, "status_code", None)
        if isinstance(status, int):
            entree["status"] = status
        if record.exc_info and record.exc_info[0] is not None:
            type_exc, _valeur, tb = record.exc_info
            entree["exc_type"] = f"{type_exc.__module__}.{type_exc.__qualname__}"
            entree["stack"] = [
                f"{frame.filename}:{frame.lineno} in {frame.name}"
                for frame in traceback.extract_tb(tb)
            ]
        return json.dumps(entree, ensure_ascii=False)
