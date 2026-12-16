"""KAN-47, lot 1 : grilles versionnées (modèle du concours, versions de poste) et critères
structurés (code, échelle, sources attendues).

Trois migrations réversibles, chacune dans sa propre transaction (PostgreSQL refuse un
``ALTER TABLE`` sur une table dont des lignes viennent d'être modifiées) :

- 0009 : ajout des champs ;
- 0010 : reprise des données (``active`` → ``statut``, codes des critères, gel) ;
- 0011 : retrait de ``active`` et contraintes.

Aucune ligne n'est supprimée ni réécrite silencieusement : une donnée existante incompatible
avec les nouvelles contraintes (grille rattachée à une offre, plusieurs grilles actives pour un
poste, pondération nulle…) arrête la migration 0010 avec un message explicite.
"""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models
from django.utils import timezone

import apps.evaluation.models


class Migration(migrations.Migration):
    dependencies = [
        ("evaluation", "0008_kan46_dossier_modifie_source"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        # --- GrilleEvaluation ---------------------------------------------------------
        migrations.AddField(
            model_name="grilleevaluation",
            name="statut",
            field=models.CharField(
                choices=[
                    ("modele", "Modèle du concours"),
                    ("brouillon", "Brouillon"),
                    ("active", "Active"),
                    ("archivee", "Archivée"),
                ],
                default="brouillon",
                max_length=20,
                verbose_name="statut",
            ),
        ),
        migrations.AddField(
            model_name="grilleevaluation",
            name="revision",
            field=models.PositiveIntegerField(default=1, verbose_name="révision"),
        ),
        migrations.AddField(
            model_name="grilleevaluation",
            name="modele_source",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="copies",
                to="evaluation.grilleevaluation",
                verbose_name="modèle copié",
            ),
        ),
        migrations.AddField(
            model_name="grilleevaluation",
            name="version_modele",
            field=models.PositiveIntegerField(
                blank=True, null=True, verbose_name="version du modèle copiée"
            ),
        ),
        migrations.AddField(
            model_name="grilleevaluation",
            name="figee_le",
            field=models.DateTimeField(
                blank=True,
                help_text="Renseigné à la création du premier score qui référence cette version.",
                null=True,
                verbose_name="figée le",
            ),
        ),
        migrations.AddField(
            model_name="grilleevaluation",
            name="cree_par",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
                verbose_name="créée par",
            ),
        ),
        migrations.AddField(
            model_name="grilleevaluation",
            name="activee_par",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
                verbose_name="activée par",
            ),
        ),
        migrations.AddField(
            model_name="grilleevaluation",
            name="activee_le",
            field=models.DateTimeField(blank=True, null=True, verbose_name="activée le"),
        ),
        migrations.AddField(
            model_name="grilleevaluation",
            name="modifiee_le",
            field=models.DateTimeField(
                auto_now=True, default=timezone.now, verbose_name="modifiée le"
            ),
            preserve_default=False,
        ),
        # --- Critere --------------------------------------------------------------------
        migrations.AddField(
            model_name="critere",
            name="code",
            field=models.CharField(default="", max_length=10, verbose_name="code"),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name="critere",
            name="echelle",
            field=models.JSONField(
                default=apps.evaluation.models.echelle_par_defaut,
                help_text="Liste ordonnée {niveau, libelle, descripteur} (2 à 6 niveaux).",
                verbose_name="échelle",
            ),
        ),
        migrations.AddField(
            model_name="critere",
            name="sources_attendues",
            field=models.JSONField(
                default=list,
                help_text="Codes parmi cv, diplome, attestation, donnees_declarees.",
                verbose_name="sources attendues",
            ),
        ),
    ]
