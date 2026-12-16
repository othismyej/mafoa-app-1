from django.apps import AppConfig


class ConformiteConfig(AppConfig):
    name = "apps.conformite"
    label = "conformite"
    verbose_name = "Conformité (loi 09-08)"

    def ready(self) -> None:
        from . import checks  # noqa: F401  (enregistre les contrôles système)
