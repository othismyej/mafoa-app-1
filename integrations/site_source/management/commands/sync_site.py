from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError

from apps.evaluation.services import run_eligibility
from apps.recruitment.models import Candidature
from integrations.site_source.base import get_source
from integrations.site_source.database_source import AccesSiteNonSur
from integrations.site_source.rattrapage import calculer_depuis
from integrations.site_source.sync import SyncError, sync_from_source


class Command(BaseCommand):
    help = "Synchronise les données du site (par défaut : source fictive)."

    def add_arguments(self, parser):
        parser.add_argument("--source", default=None, help="fixture | database | api")
        parser.add_argument(
            "--forcer-disparitions",
            action="store_true",
            help=(
                "Pose les marques d'absence même si le garde-fou les suspend (plus de "
                "SYNC_DISPARITIONS_MAX_POURCENT %% d'objets d'un type absents, ou ensemble vide). "
                "Décision humaine, tracée dans le journal d'audit : exige --acteur."
            ),
        )
        parser.add_argument(
            "--acteur",
            default="",
            help=(
                "E-mail de l'utilisateur (actif, rôle admin ou direction) auteur du forçage ; "
                "obligatoire avec --forcer-disparitions."
            ),
        )
        parser.add_argument(
            "--motif",
            default="",
            help="Motif du forçage (facultatif), journalisé avec la synchronisation.",
        )
        parser.add_argument(
            "--incremental",
            action="store_true",
            help=(
                "Synchronisation incrémentale : objets modifiés depuis la dernière "
                "synchronisation automatique réussie de la source (rattrapage KAN-28) moins "
                "SITE_SYNC_MARGE_SECONDES ; aucune marque d'absence. Complète s'il n'y en a "
                "encore eu aucune."
            ),
        )
        parser.add_argument(
            "--evaluate",
            action="store_true",
            help=(
                "Lance le moteur d'éligibilité sur les candidatures de concours et d'offre après "
                "l'import (les candidatures spontanées, sans critères, sont ignorées)."
            ),
        )

    def handle(self, *args, **options):
        forcer = options["forcer_disparitions"]
        if forcer and options["incremental"]:
            raise CommandError("--forcer-disparitions exige une synchronisation complète.")
        acteur = self._acteur(options["acteur"]) if forcer else None
        if not forcer and (options["acteur"] or options["motif"]):
            raise CommandError("--acteur et --motif ne s'utilisent qu'avec --forcer-disparitions.")
        try:
            source = get_source(options["source"])
        except ImproperlyConfigured as exc:
            raise CommandError(str(exc)) from None
        since = calculer_depuis(source.name) if options["incremental"] else None
        if options["incremental"]:
            self.stdout.write(
                f"Incrémentale depuis {since.isoformat()}."
                if since is not None
                else "Aucune synchronisation automatique réussie : synchronisation complète."
            )
        try:
            report = sync_from_source(
                source,
                actor=acteur,
                since=since,
                forcer_disparitions=forcer,
                motif_forcage=options["motif"],
            )
        except SyncError as exc:
            raise CommandError(str(exc)) from exc
        except AccesSiteNonSur as exc:
            raise CommandError(str(exc)) from None
        except DatabaseError as exc:
            # Message du pilote non repris (il peut citer l'hôte ou l'utilisateur) ; rien
            # n'est importé (transaction annulée).
            raise CommandError(
                f"Synchronisation interrompue : erreur de base de données ({type(exc).__name__})."
            ) from None
        self.stdout.write(self.style.SUCCESS(f"Synchronisation « {source.name} » terminée."))
        for label, counts in (("Créés", report.created), ("Mis à jour", report.updated)):
            if counts:
                detail = ", ".join(f"{k} : {v}" for k, v in sorted(counts.items()))
                self.stdout.write(f"  {label} — {detail}")
        par_type = ", ".join(
            f"{t} : {v['created']} créée(s) / {v['updated']} mise(s) à jour"
            for t, v in report.candidatures_par_type.items()
        )
        self.stdout.write(f"  Candidatures par type — {par_type}")
        if report.refusees or report.conflits_type or report.souhaits_ignores:
            self.stdout.write(
                self.style.WARNING(
                    f"  Candidatures refusées : {len(report.refusees)} · conflits de type : "
                    f"{len(report.conflits_type)} · souhaits ignorés : "
                    f"{len(report.souhaits_ignores)}"
                )
            )
        self._ecrire_disparitions(report)
        detection = report.detection or {}
        if detection.get("rapport"):
            r = detection["rapport"]
            self.stdout.write(
                f"  Anomalies — créées : {r['creees_total']} · marquées « cause disparue » : "
                f"{r['cause_disparue']} · marques retirées : {r['marques_retirees']}"
            )
        elif detection.get("detection") == "non_lancee":
            self.stdout.write(
                self.style.WARNING(
                    "  Détection des anomalies non lancée (file de tâches indisponible) : "
                    "lancer « detecter_anomalies --tout »."
                )
            )
        elif detection.get("detection") == "lancee":
            self.stdout.write("  Détection des anomalies mise en file.")
        if options["evaluate"]:
            # KAN-39, règle 20 : seules les candidatures de concours et d'offre sont évaluées.
            qs = Candidature.objects.exclude(type=Candidature.Type.SPONTANEE).select_related(
                "poste_concours__concours", "offre", "candidat"
            )
            ignorees = Candidature.objects.filter(type=Candidature.Type.SPONTANEE).count()
            verdicts: dict[str, int] = {}
            for candidature in qs:
                v = run_eligibility(candidature)
                verdicts[v.resultat] = verdicts.get(v.resultat, 0) + 1
            self.stdout.write(self.style.SUCCESS(f"Éligibilité calculée : {verdicts}"))
            self.stdout.write(
                f"  Candidatures spontanées ignorées (aucun critère d'éligibilité) : {ignorees}"
            )

    @staticmethod
    def _acteur(email: str):
        """Auteur du forçage (règle 71) : utilisateur actif de rôle admin ou direction."""
        email = (email or "").strip()
        if not email:
            raise CommandError(
                "--forcer-disparitions exige --acteur <e-mail> (utilisateur actif, rôle admin "
                "ou direction) : le forçage est une décision humaine tracée."
            )
        user = get_user_model().objects.filter(email__iexact=email).first()
        if user is None or not user.is_direction:
            raise CommandError(
                "Forçage refusé : aucun utilisateur actif de rôle admin ou direction ne "
                "correspond à cet e-mail."
            )
        return user

    def _ecrire_disparitions(self, report) -> None:
        """Résumé des marques d'absence et du garde-fou (KAN-46, règles 65 à 71)."""
        sp = report.spontanees
        self.stdout.write(
            f"  Spontanées — sorties (a postulé) : {sp['sorties_a_postule']} · sorties (CV "
            f"retiré) : {sp['sorties_cv_retire']} · réintégrées : {sp['reintegrees']}"
        )
        if report.forcer_disparitions:
            self.stdout.write(self.style.WARNING("  Garde-fou des disparitions forcé (tracé)."))
        for type_, detail in report.disparitions_detail.items():
            ligne = (
                f"  Disparitions {type_} — {detail['etat']} : {detail['marques']} marquée(s) / "
                f"{detail['a_marquer']} absente(s) sur {detail['importes']} · "
                f"{detail['levees']} réapparue(s)"
            )
            suspendu = detail["etat"] == "suspendues"
            self.stdout.write(self.style.WARNING(ligne) if suspendu else ligne)
        if report.disparitions in ("non_verifiees", "incrementale"):
            self.stdout.write(f"  Disparitions — {report.disparitions}.")
