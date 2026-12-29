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
        parser.add_argument("--nom", default="mafoa_site_simule", help="Nom de la base.")
        parser.add_argument("--role", default="mafoa_lecture_simule", help="Rôle en lecture.")
        parser.add_argument("--supprimer", action="store_true", help="Supprime base et rôle.")

    def handle(self, *args, **options):
        if getattr(settings, "MAFOA_PRODUCTION", False):
            raise CommandError("Base simulée interdite en production.")
        admin = settings.DATABASES["default"]
        if options["supprimer"]:
            simulation.supprimer(admin, options["nom"], role=options["role"])
            self.stdout.write(self.style.SUCCESS("Base simulée supprimée."))
            return
        base = simulation.creer(admin, options["nom"], role=options["role"])
        self.stdout.write(self.style.SUCCESS(f"Base simulée « {base.nom} » créée."))
        self.stdout.write("À mettre dans .env (mot de passe aléatoire, local uniquement) :")
        self.stdout.write(f"SITE_DATABASE_URL={base.url()}")
