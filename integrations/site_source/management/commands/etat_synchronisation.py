"""État de la synchronisation avec le site (KAN-28) : dernières synchronisations, dernier
webhook reçu, refus et erreurs récents. Lecture seule, aucune donnée personnelle."""

from datetime import timedelta

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db.models import Count, Sum
from django.utils import timezone

from integrations.site_source.models import (
    ExecutionSynchronisation,
    RefusWebhookAgrege,
    WebhookRecu,
)
from integrations.site_source.rattrapage import INTERROMPUE
from integrations.site_source.webhooks import limites_recentes

#: À partir de ce nombre d'exécutions interrompues sur la période, un avertissement est affiché.
SEUIL_INTERRUPTIONS = 2

Exe = ExecutionSynchronisation


def _date(valeur) -> str:
    return timezone.localtime(valeur).strftime("%Y-%m-%d %H:%M:%S") if valeur else "jamais"


class Command(BaseCommand):
    help = "Affiche l'état de la synchronisation du site et des webhooks (KAN-28)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--heures", type=int, default=24, help="Période des refus et erreurs (défaut : 24)."
        )

    def handle(self, *args, **options):
        w = self.stdout.write
        depuis = timezone.now() - timedelta(hours=max(1, options["heures"]))
        w(f"Source : {settings.SITE_SOURCE}")
        w(f"Rattrapage automatique : {'actif' if settings.SITE_SYNC_RATTRAPAGE else 'désactivé'}")
        webhooks = "configurés" if settings.SITE_WEBHOOK_SECRET else "désactivés (aucun secret)"
        if settings.SITE_WEBHOOK_SECRET_PRECEDENT:
            webhooks += ", rotation en cours (secret précédent accepté)"
        w(f"Webhooks : {webhooks}")

        w("")
        w("Dernières synchronisations réussies :")
        for mode in Exe.Mode:
            exe = Exe.objects.filter(statut=Exe.Statut.REUSSIE, mode=mode).first()
            detail = f"{_date(exe.debut)} ({exe.declencheur})" if exe else "jamais"
            w(f"  {mode.label} : {detail}")
        derniere = Exe.objects.first()
        if derniere:
            w(
                f"Dernière exécution : {_date(derniere.debut)} — {derniere.get_declencheur_display()}"
                f", {derniere.get_statut_display()}"
                + (f" ({derniere.erreur})" if derniere.erreur else "")
            )
        en_cours = Exe.objects.filter(statut=Exe.Statut.EN_COURS).count()
        if en_cours:
            w(f"En cours : {en_cours}")

        w("")
        recu = WebhookRecu.objects.filter(statut=WebhookRecu.Statut.ACCEPTE).first()
        w(
            "Dernier webhook accepté : "
            + (f"{_date(recu.recu_le)} ({recu.type_evenement})" if recu else "jamais")
        )
        refus: dict[str, int] = {}
        for r in (
            WebhookRecu.objects.filter(statut=WebhookRecu.Statut.REFUSE, recu_le__gte=depuis)
            .values("motif")
            .annotate(n=Count("id"))
        ):
            refus[r["motif"]] = refus.get(r["motif"], 0) + r["n"]
        # Refus antérieurs à la signature : comptés par minute (aucune ligne par requête).
        for r in (
            RefusWebhookAgrege.objects.filter(minute__gte=depuis)
            .values("motif")
            .annotate(n=Sum("nombre"))
        ):
            refus[r["motif"]] = refus.get(r["motif"], 0) + r["n"]
        w(
            f"Webhooks refusés ({options['heures']} h) : "
            + (", ".join(f"{m} : {n}" for m, n in sorted(refus.items())) or "aucun")
        )
        # Réponses 429 : comptées dans le cache seulement (24 h au plus).
        limites = limites_recentes(options["heures"])
        w(
            f"Réponses 429 ({min(options['heures'], 24)} h) : "
            + ", ".join(f"{m} : {n}" for m, n in limites.items())
        )

        erreurs = Exe.objects.filter(statut=Exe.Statut.ECHEC, debut__gte=depuis)[:5]
        w(f"Erreurs récentes ({options['heures']} h) :" + ("" if erreurs else " aucune"))
        for exe in erreurs:
            line = f"  {_date(exe.debut)} — {exe.get_declencheur_display()} : {exe.erreur}"
            self.stdout.write(self.style.WARNING(line))
        interrompues = Exe.objects.filter(
            statut=Exe.Statut.ECHEC, erreur=INTERROMPUE, debut__gte=depuis
        ).count()
        if interrompues >= SEUIL_INTERRUPTIONS:
            self.stdout.write(
                self.style.ERROR(
                    f"ATTENTION : {interrompues} synchronisations interrompues "
                    f"({options['heures']} h) — tâche tuée ou worker arrêté. Vérifier le worker "
                    "et, si la synchronisation est simplement longue, augmenter "
                    "SITE_SYNC_TIME_LIMIT ou SITE_SYNC_COMPLETE_TIME_LIMIT."
                )
            )
