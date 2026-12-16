"""KAN-47, lot 2 : notation sur grille par l'IA et corrections humaines (règle 50).

Ajout de champs seulement (réversible) : statut et traçabilité des notations, valeurs
« retenues », notes par critère (état, niveau, extraits vérifiés) et corrections humaines en
ajout seul (``CorrectionNote``). Les notations existantes (tests) reçoivent le statut
« terminée » et leurs notes par critère l'état « évalué » ; la reprise des valeurs retenues
est faite par 0013 (transaction distincte).
"""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("ai", "0003_appelia_refus"),
        ("evaluation", "0011_kan47_contraintes_grilles"),
        ("recruitment", "0010_kan46_presence_verifiee"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="CorrectionNote",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "note_avant",
                    models.DecimalField(
                        blank=True,
                        decimal_places=2,
                        max_digits=5,
                        null=True,
                        verbose_name="note avant",
                    ),
                ),
                (
                    "etat_avant",
                    models.CharField(
                        choices=[
                            ("evalue", "Évalué"),
                            ("non_evaluable", "Non évaluable"),
                            ("a_verifier", "À vérifier"),
                            ("non_evalue", "Non évalué"),
                        ],
                        max_length=20,
                        verbose_name="état avant",
                    ),
                ),
                (
                    "note_apres",
                    models.DecimalField(
                        blank=True,
                        decimal_places=2,
                        max_digits=5,
                        null=True,
                        verbose_name="note après",
                    ),
                ),
                (
                    "etat_apres",
                    models.CharField(
                        choices=[
                            ("evalue", "Évalué"),
                            ("non_evaluable", "Non évaluable"),
                            ("a_verifier", "À vérifier"),
                            ("non_evalue", "Non évalué"),
                        ],
                        max_length=20,
                        verbose_name="état après",
                    ),
                ),
                ("motif", models.TextField(verbose_name="motif")),
                (
                    "created_at",
                    models.DateTimeField(auto_now_add=True, verbose_name="date"),
                ),
            ],
            options={
                "verbose_name": "correction de note",
                "verbose_name_plural": "corrections de notes",
                "ordering": ["-created_at", "-id"],
            },
        ),
        migrations.AlterModelOptions(
            name="score",
            options={
                "ordering": ["-created_at", "-id"],
                "verbose_name": "score",
                "verbose_name_plural": "scores",
            },
        ),
        migrations.AddField(
            model_name="score",
            name="appel_ia",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to="ai.appelia",
                verbose_name="appel IA",
            ),
        ),
        migrations.AddField(
            model_name="score",
            name="attente_lecture",
            field=models.BooleanField(
                default=False, verbose_name="en attente de la lecture du dossier"
            ),
        ),
        migrations.AddField(
            model_name="score",
            name="calcul_version",
            field=models.CharField(
                blank=True, max_length=20, verbose_name="version du calcul"
            ),
        ),
        migrations.AddField(
            model_name="score",
            name="conformite_version",
            field=models.CharField(
                blank=True,
                max_length=20,
                verbose_name="version du contrôle de conformité",
            ),
        ),
        migrations.AddField(
            model_name="score",
            name="couverture",
            field=models.PositiveSmallIntegerField(
                blank=True, null=True, verbose_name="couverture IA (%)"
            ),
        ),
        migrations.AddField(
            model_name="score",
            name="couverture_retenue",
            field=models.PositiveSmallIntegerField(
                blank=True, null=True, verbose_name="couverture retenue (%)"
            ),
        ),
        migrations.AddField(
            model_name="score",
            name="demarree_le",
            field=models.DateTimeField(
                blank=True, null=True, verbose_name="démarrée le"
            ),
        ),
        migrations.AddField(
            model_name="score",
            name="documents",
            field=models.JSONField(
                blank=True,
                default=list,
                help_text="Pièces, extractions et pages envoyées (références neutres D1, D2…, DD).",
                verbose_name="documents utilisés",
            ),
        ),
        migrations.AddField(
            model_name="score",
            name="empreinte_dossier",
            field=models.CharField(
                blank=True, max_length=64, verbose_name="empreinte du dossier"
            ),
        ),
        migrations.AddField(
            model_name="score",
            name="lexiques_version",
            field=models.CharField(
                blank=True, max_length=20, verbose_name="version des lexiques"
            ),
        ),
        migrations.AddField(
            model_name="score",
            name="lot_id",
            field=models.UUIDField(
                blank=True, db_index=True, editable=False, null=True, verbose_name="lot"
            ),
        ),
        migrations.AddField(
            model_name="score",
            name="mentions",
            field=models.JSONField(blank=True, default=list, verbose_name="mentions"),
        ),
        migrations.AddField(
            model_name="score",
            name="motif_echec",
            field=models.CharField(
                blank=True, max_length=60, verbose_name="motif d'échec"
            ),
        ),
        migrations.AddField(
            model_name="score",
            name="nb_corrections",
            field=models.PositiveIntegerField(
                default=0, verbose_name="notes corrigées"
            ),
        ),
        migrations.AddField(
            model_name="score",
            name="nb_extraits_ecartes",
            field=models.PositiveSmallIntegerField(
                default=0, verbose_name="extraits écartés faute de source vérifiable"
            ),
        ),
        migrations.AddField(
            model_name="score",
            name="note_retenue",
            field=models.DecimalField(
                blank=True,
                decimal_places=2,
                max_digits=6,
                null=True,
                verbose_name="note retenue (/100)",
            ),
        ),
        migrations.AddField(
            model_name="score",
            name="statut",
            field=models.CharField(
                choices=[
                    ("en_attente", "En attente"),
                    ("en_cours", "En cours"),
                    ("terminee", "Terminée"),
                    ("echec", "Échec"),
                    ("ecartee", "Écartée (contrôle de conformité)"),
                ],
                default="terminee",
                max_length=20,
                verbose_name="statut",
            ),
        ),
        migrations.AddField(
            model_name="score",
            name="terminee_le",
            field=models.DateTimeField(
                blank=True, null=True, verbose_name="terminée le"
            ),
        ),
        migrations.AddField(
            model_name="scorecritere",
            name="etat_ia",
            field=models.CharField(
                choices=[
                    ("evalue", "Évalué"),
                    ("non_evaluable", "Non évaluable"),
                    ("a_verifier", "À vérifier"),
                    ("non_evalue", "Non évalué"),
                ],
                default="evalue",
                max_length=20,
                verbose_name="état (IA)",
            ),
        ),
        migrations.AddField(
            model_name="scorecritere",
            name="etat_retenu",
            field=models.CharField(
                choices=[
                    ("evalue", "Évalué"),
                    ("non_evaluable", "Non évaluable"),
                    ("a_verifier", "À vérifier"),
                    ("non_evalue", "Non évalué"),
                ],
                default="evalue",
                max_length=20,
                verbose_name="état retenu",
            ),
        ),
        migrations.AddField(
            model_name="scorecritere",
            name="extraits",
            field=models.JSONField(
                blank=True, default=list, verbose_name="extraits cités vérifiés"
            ),
        ),
        migrations.AddField(
            model_name="scorecritere",
            name="mentions",
            field=models.JSONField(blank=True, default=list, verbose_name="mentions"),
        ),
        migrations.AddField(
            model_name="scorecritere",
            name="niveau_ia",
            field=models.PositiveSmallIntegerField(
                blank=True, null=True, verbose_name="niveau proposé"
            ),
        ),
        migrations.AddField(
            model_name="scorecritere",
            name="note_retenue",
            field=models.DecimalField(
                blank=True,
                decimal_places=2,
                max_digits=5,
                null=True,
                verbose_name="note retenue",
            ),
        ),
        migrations.AddField(
            model_name="scorecritere",
            name="raison",
            field=models.CharField(blank=True, max_length=200, verbose_name="raison"),
        ),
        # Défauts définitifs (les lignes existantes ont reçu « terminée » / « évalué »).
        migrations.AlterField(
            model_name="score",
            name="statut",
            field=models.CharField(
                choices=[
                    ("en_attente", "En attente"),
                    ("en_cours", "En cours"),
                    ("terminee", "Terminée"),
                    ("echec", "Échec"),
                    ("ecartee", "Écartée (contrôle de conformité)"),
                ],
                default="en_attente",
                max_length=20,
                verbose_name="statut",
            ),
        ),
        migrations.AlterField(
            model_name="scorecritere",
            name="etat_ia",
            field=models.CharField(
                choices=[
                    ("evalue", "Évalué"),
                    ("non_evaluable", "Non évaluable"),
                    ("a_verifier", "À vérifier"),
                    ("non_evalue", "Non évalué"),
                ],
                default="a_verifier",
                max_length=20,
                verbose_name="état (IA)",
            ),
        ),
        migrations.AlterField(
            model_name="scorecritere",
            name="etat_retenu",
            field=models.CharField(
                choices=[
                    ("evalue", "Évalué"),
                    ("non_evaluable", "Non évaluable"),
                    ("a_verifier", "À vérifier"),
                    ("non_evalue", "Non évalué"),
                ],
                default="a_verifier",
                max_length=20,
                verbose_name="état retenu",
            ),
        ),
        migrations.AlterField(
            model_name="score",
            name="note_globale",
            field=models.DecimalField(
                blank=True,
                decimal_places=2,
                max_digits=6,
                null=True,
                verbose_name="note IA (/100)",
            ),
        ),
        migrations.AlterField(
            model_name="scorecritere",
            name="justification",
            field=models.TextField(blank=True, verbose_name="justification"),
        ),
        migrations.AlterField(
            model_name="scorecritere",
            name="note",
            field=models.DecimalField(
                blank=True,
                decimal_places=2,
                max_digits=5,
                null=True,
                verbose_name="note IA",
            ),
        ),
        migrations.AddIndex(
            model_name="score",
            index=models.Index(
                fields=["candidature", "-created_at", "-id"],
                name="score_cand_dernier_idx",
            ),
        ),
        migrations.AddConstraint(
            model_name="score",
            constraint=models.UniqueConstraint(
                condition=models.Q(("statut__in", ["en_attente", "en_cours"])),
                fields=("candidature",),
                name="score_une_active_par_candidature",
                violation_error_message="Une notation est déjà en cours pour cette candidature.",
            ),
        ),
        migrations.AddConstraint(
            model_name="score",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    (
                        "statut__in",
                        ["en_attente", "en_cours", "terminee", "echec", "ecartee"],
                    )
                ),
                name="score_statut_valide",
            ),
        ),
        migrations.AddConstraint(
            model_name="score",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("note_globale__isnull", True),
                        models.Q(("note_globale__gte", 0), ("note_globale__lte", 100)),
                        _connector="OR",
                    ),
                    models.Q(
                        ("note_retenue__isnull", True),
                        models.Q(("note_retenue__gte", 0), ("note_retenue__lte", 100)),
                        _connector="OR",
                    ),
                ),
                name="score_notes_bornees",
            ),
        ),
        migrations.AddField(
            model_name="correctionnote",
            name="auteur",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
                verbose_name="auteur",
            ),
        ),
        migrations.AddField(
            model_name="correctionnote",
            name="score_critere",
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.PROTECT,
                related_name="corrections",
                to="evaluation.scorecritere",
                verbose_name="note corrigée",
            ),
        ),
        migrations.AddConstraint(
            model_name="correctionnote",
            constraint=models.CheckConstraint(
                condition=models.Q(("motif__regex", "^\\s*$"), _negated=True),
                name="correction_motif_obligatoire",
            ),
        ),
        migrations.AddConstraint(
            model_name="correctionnote",
            constraint=models.CheckConstraint(
                condition=models.Q(("etat_apres__in", ["evalue", "non_evaluable"])),
                name="correction_etat_apres_valide",
            ),
        ),
    ]
