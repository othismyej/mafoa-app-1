from django.apps import AppConfig


class SiteSourceConfig(AppConfig):
    name = "integrations.site_source"
    label = "site_source"
    verbose_name = "Intégration site"

    def ready(self) -> None:
        from django.db.backends.signals import connection_created

        from . import checks  # noqa: F401  (enregistre les contrôles système)
        from .router import installer_garde_lecture_seule

        connection_created.connect(
            installer_garde_lecture_seule, dispatch_uid="site_source_lecture_seule"
        )
