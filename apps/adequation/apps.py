from django.apps import AppConfig
from django.utils.translation import gettext_lazy as _


class AdequationConfig(AppConfig):
    name = "apps.adequation"
    label = "adequation"
    verbose_name = _("Adéquation CV / offre")
