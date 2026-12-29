from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from integrations.site_source import simulation


class Command(BaseCommand):
    help = (
        "Crée (ou recrée) une base du site SIMULÉE en local, avec données fictives, vues "
        "mafoa_ro et rôle en lecture seule, puis affiche la SITE_DATABASE_URL à utiliser. "
        "Développement seulement : refusé en production."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--nom",
            default="mafoa_site_simule",
            help="Nom de la base (préfixe mafoa_site_simule ou test_site_simule).",
        )
        parser.add_argument(
            "--role",
            default="mafoa_lecture_simule",
            help="Rôle en lecture (préfixe mafoa_lecture_simule ou mafoa_lecture_t).",
        )
        parser.add_argument("--supprimer", action="store_true", help="Supprime base et rôle.")

    def handle(self, *args, **options):
        if getattr(settings, "MAFOA_PRODUCTION", False):
            raise CommandError("Base simulée interdite en production.")
        admin = settings.DATABASES["default"]
        bases = set()
        for config in settings.DATABASES.values():
            bases.add(config.get("NAME") or "")
            bases.add((config.get("TEST") or {}).get("NAME") or "")
        bases.add(f"test_{admin.get('NAME') or ''}")
        try:
            simulation.controler_cibles(
                options["nom"],
                options["role"],
                bases_declarees=bases - {""},
                role_courant=admin.get("USER") or "",
            )
        except ValueError as exc:
            raise CommandError(str(exc)) from None
        if options["supprimer"]:
            simulation.supprimer(admin, options["nom"], role=options["role"])
            self.stdout.write(self.style.SUCCESS("Base simulée supprimée."))
            return
        base = simulation.creer(admin, options["nom"], role=options["role"])
        self.stdout.write(self.style.SUCCESS(f"Base simulée « {base.nom} » créée."))
        self.stdout.write("À mettre dans .env (mot de passe aléatoire, local uniquement) :")
        self.stdout.write(f"SITE_DATABASE_URL={base.url()}")
