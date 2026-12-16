from django.apps import AppConfig


class SiteSourceConfig(AppConfig):
    name = "integrations.site_source"
    label = "site_source"
    verbose_name = "Intégration site"

    def ready(self) -> None:
        from . import checks  # noqa: F401  (enregistre les contrôles système)
