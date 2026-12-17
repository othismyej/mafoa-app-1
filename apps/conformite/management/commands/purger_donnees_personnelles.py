"""Purge des données personnelles des candidats dont la durée de conservation est dépassée
(KAN-22), puis anonymisation du journal d'audit (KAN-31).

``--simulation`` : compteurs exacts, aucune écriture (transaction annulée, aucune entrée de
journal). Sans simulation, ``--acteur`` (administrateur actif) est obligatoire ; la tâche
Celery Beat quotidienne s'exécute, elle, sous l'acteur « purge automatique ».
"""

from django.core.management.base import BaseCommand, CommandError

from apps.accounts.management.operateur import (
    AIDE_ACTEUR,
    compte_admin_actif,
    contexte_execution,
)
from apps.audit.anonymisation import anonymiser_journal
from apps.conformite.purge import purger_donnees_personnelles


class Command(BaseCommand):
    help = (
        "Supprime les données des candidats au-delà de CONSERVATION_CANDIDATS_JOURS et anonymise "
        "le journal d'audit au-delà de CONSERVATION_AUDIT_PII_JOURS. Action journalisée."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--simulation",
            action="store_true",
            help="Affiche ce qui serait supprimé ou anonymisé, sans rien écrire.",
        )
        parser.add_argument(
            "--acteur", default="", help=AIDE_ACTEUR + " Obligatoire hors simulation."
        )
        parser.add_argument(
            "--sans-journal",
            action="store_true",
            help="Ne lance pas l'anonymisation du journal d'audit (purge des dossiers seule).",
        )

    def handle(self, *args, simulation, acteur, sans_journal, **options):
        compte = None
        if acteur or not simulation:
            if not acteur:
                raise CommandError("--acteur est obligatoire hors simulation.")
            compte = compte_admin_actif(acteur)
        contexte = {"origine": "commande", **contexte_execution()}
        repr_ = f"commande purger_donnees_personnelles ({compte.email})"[:255] if compte else ""
        rapport = purger_donnees_personnelles(
            simulation=simulation, acteur=compte, acteur_repr=repr_, contexte=contexte
        )
        prefixe = "[SIMULATION] " if simulation else ""
        self.stdout.write(f"{prefixe}Purge des données des candidats :")
        self.stdout.write(f"  lots : {rapport.lots}")
        for cle, valeur in rapport.compteurs.items():
            self.stdout.write(f"  {cle} : {valeur}")
        self.stdout.write(f"  appels_ia_orphelins : {rapport.appels_ia_orphelins}")
        for cle, valeur in rapport.ignorees.items():
            self.stdout.write(f"  non purgées ({cle}) : {valeur}")
        if not sans_journal:
            anonymisation = anonymiser_journal(
                simulation=simulation, acteur=compte, acteur_repr=repr_, contexte=contexte
            )
            self.stdout.write(
                f"{prefixe}Journal d'audit : {anonymisation.anonymisees} entrée(s) anonymisée(s), "
                f"{anonymisation.valeurs_remplacees} valeur(s) remplacée(s)."
            )
        if simulation:
            self.stdout.write("Simulation : aucune donnée n'a été modifiée.")
