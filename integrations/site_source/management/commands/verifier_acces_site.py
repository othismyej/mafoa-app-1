from django.core.management.base import BaseCommand, CommandError

from apps.audit.models import AuditAction
from apps.audit.services import log
from integrations.site_source.privileges import verifier_privileges
from integrations.site_source.router import SITE_ALIAS

#: Acteur journalisé (commande lancée sur le serveur, sans utilisateur de l'application).
ACTEUR = "système (verifier_acces_site)"


def journaliser(alias: str, controles, erreur: str = "") -> None:
    """Entrée d'audit du résultat (KAN-26) : codes des contrôles conformes et en écart, et type
    d'erreur de connexion. Jamais de détail (noms d'objets, réglages, messages du pilote) :
    aucune clé de l'inventaire ``apps.audit.anonymisation.CLES_PERSONNELLES``."""
    ecarts = [c.code for c in controles if not c.ok]
    log(
        AuditAction.VERIFICATION_ACCES_SITE,
        actor_repr=ACTEUR,
        metadata={
            "alias": alias,
            "conforme": bool(controles) and not ecarts and not erreur,
            "controles_ok": [c.code for c in controles if c.ok],
            "controles_en_ecart": ecarts,
            "erreur_connexion": erreur,
        },
    )


class Command(BaseCommand):
    help = (
        "Vérifie que l'accès à la base du site est strictement en lecture seule (KAN-26) : "
        "rôle, droits, vues mafoa_ro, tentatives d'écriture refusées. Échoue au moindre écart. "
        "Le résultat (codes seulement) est journalisé dans l'audit."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--database", default=SITE_ALIAS, help="Alias (seul « site » est accepté)."
        )

    def handle(self, *args, **options):
        alias = options["database"]
        if alias != SITE_ALIAS:
            # Jamais la base de l'application ni une autre : les tentatives d'écriture du
            # contrôle n'ont de sens (et ne sont sûres) que sur l'accès en lecture au site.
            raise CommandError(f"Seul l'alias « {SITE_ALIAS} » peut être vérifié.")
        try:
            controles = verifier_privileges(alias)
        except Exception as exc:  # noqa: BLE001 — connexion impossible : écart bloquant
            journaliser(alias, [], erreur=type(exc).__name__)
            raise CommandError(
                f"Connexion à la base du site impossible ({type(exc).__name__})."
            ) from None
        journaliser(alias, controles)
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
