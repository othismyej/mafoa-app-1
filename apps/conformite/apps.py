from django.apps import AppConfig


class ConformiteConfig(AppConfig):
    name = "apps.conformite"
    label = "conformite"
    verbose_name = "Conformité (loi 09-08)"

    def ready(self) -> None:
        from django.db.backends.signals import connection_created

        from . import checks  # enregistre les contrôles système

        connection_created.connect(
            checks.refuser_variable_a_la_connexion, dispatch_uid="conformite_variable_audit"
        )
