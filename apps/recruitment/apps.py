from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class RecruitmentConfig(AppConfig):
    name = "apps.recruitment"
    label = "recruitment"
    verbose_name = _("Recrutement")

    def ready(self) -> None:
        from . import checks  # noqa: F401  (enregistre les contrôles système)
