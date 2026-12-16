"""Router de la base du site (KAN-46, règles 75 à 78) : lecture seule sur l'alias ``site``.

L'alias n'est pas encore déclaré (accès non obtenu) ; le router est installé dès maintenant pour
que l'application ne puisse **jamais** écrire ni migrer sur la base du site (CLAUDE.md §4).
Les modèles non gérés de la base du site (``inspectdb``, story suivante) porteront le label
d'application ``site_db`` : leurs lectures sont routées vers ``site``.
"""

from __future__ import annotations

SITE_ALIAS = "site"
SITE_APP_LABEL = "site_db"


class SiteRouter:
    def db_for_read(self, model, **hints):
        if model._meta.app_label == SITE_APP_LABEL:
            return SITE_ALIAS
        return None

    def db_for_write(self, model, **hints):
        """Aucune écriture vers la base du site : les modèles du site n'ont aucune base
        d'écriture, et l'alias ``site`` n'est jamais proposé."""
        if model._meta.app_label == SITE_APP_LABEL:
            raise PermissionError("Écriture interdite sur la base du site (lecture seule).")
        return None

    def allow_relation(self, obj1, obj2, **hints):
        return None

    def allow_migrate(self, db, app_label, model_name=None, **hints):
        if db == SITE_ALIAS or app_label == SITE_APP_LABEL:
            return False
        return None
