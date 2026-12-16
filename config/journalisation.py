"""Journaux techniques en JSON, une ligne par événement (KAN-23).

Utilisé en production (``config/settings/prod.py``). Objectif : des journaux exploitables par
``docker compose logs`` ou un collecteur, sans données personnelles.

- Le message est celui du code applicatif, qui ne journalise que des identifiants techniques
  (``#pk``, types d'exception) — règle du projet, à conserver.
- Pour une exception, seuls le **type** et la **pile d'appels** (fichier, ligne, fonction) sont
  écrits, jamais le message de l'exception : une erreur de base ou de validation peut citer une
  valeur (email, nom, CIN). Les variables locales ne sont jamais écrites.
- Les attributs ``request`` (objet Django) ajoutés par ``django.request`` ne sont pas sérialisés.
"""

import json
import logging
import traceback
from datetime import UTC, datetime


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
