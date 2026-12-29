from django.core.management.base import BaseCommand, CommandError

from integrations.site_source.privileges import verifier_privileges
from integrations.site_source.router import SITE_ALIAS


class Command(BaseCommand):
    help = (
        "Vérifie que l'accès à la base du site est strictement en lecture seule (KAN-26) : "
        "rôle, droits, vues mafoa_ro, tentatives d'écriture refusées. Échoue au moindre écart."
    )

    def add_arguments(self, parser):
        parser.add_argument("--database", default=SITE_ALIAS, help="Alias (défaut : site).")

    def handle(self, *args, **options):
        try:
            controles = verifier_privileges(options["database"])
        except Exception as exc:  # noqa: BLE001 — connexion impossible : écart bloquant
            raise CommandError(
                f"Connexion à la base du site impossible ({type(exc).__name__})."
            ) from None
        for c in controles:
            marque = self.style.SUCCESS("OK   ") if c.ok else self.style.ERROR("ÉCART")
            detail = f" — {c.detail}" if c.detail and not c.ok else ""
            self.stdout.write(f"{marque} {c.libelle}{detail}")
        ecarts = [c for c in controles if not c.ok]
        if ecarts:
            raise CommandError(
                f"{len(ecarts)} écart(s) : accès refusé, ne pas activer SITE_SOURCE=database "
                "(voir docs/site/database-source.md, §4)."
            )
        self.stdout.write(self.style.SUCCESS("Accès à la base du site conforme (lecture seule)."))
