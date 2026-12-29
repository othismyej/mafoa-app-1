from django.apps import AppConfig


class ExportsConfig(AppConfig):
    name = "apps.exports"
    label = "exports"
    verbose_name = "Exports"

    def ready(self):
        from . import checks  # noqa: F401  (enregistre le contrôle du thème PDF)
