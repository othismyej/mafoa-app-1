
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("evaluation", "0007_kan42_piece_non_lue"),
    ]

    operations = [
        migrations.AlterField(
            model_name="anomalie",
            name="type",
            field=models.CharField(
                choices=[
                    ("piece_manquante", "Pièce manquante"),
                    ("doublon_candidat", "Doublon de candidat"),
                    ("doublon_piece", "Pièce en double"),
                    ("incoherence_dates", "Incohérence de dates"),
                    ("incoherence_nom", "Incohérence de nom"),
                    ("empreinte_differente", "Empreinte de pièce différente"),
                    (
                        "plusieurs_postes_concours",
                        "Plusieurs candidatures dans un même concours",
                    ),
                    ("ecart_declaration", "Écart entre déclaration et pièce"),
                    ("piece_non_lue", "Pièce non lue automatiquement"),
                    (
                        "dossier_modifie_source",
                        "Dossier modifié sur le site après son dépôt",
                    ),
                    ("autre", "Autre"),
                ],
                max_length=30,
                verbose_name="type",
            ),
        ),
    ]
