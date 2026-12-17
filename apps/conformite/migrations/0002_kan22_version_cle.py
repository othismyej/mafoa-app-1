"""KAN-22 (relecture, point 4) : empreinte de la version de la clé HMAC des exclusions.

Si des exclusions existent déjà, la version de la clé en service au moment de la migration
est enregistrée (c'est elle qui les a produites). Réversible.
"""

from django.db import migrations, models


def enregistrer_version(apps, schema_editor):
    Exclusion = apps.get_model("conformite", "ExclusionSynchronisation")
    Version = apps.get_model("conformite", "VersionCleExclusion")
    if Exclusion.objects.exists():
        from apps.conformite.exclusions import version_cle

        Version.objects.get_or_create(pk=1, defaults={"empreinte_version": version_cle()})


class Migration(migrations.Migration):

    dependencies = [
        ("conformite", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="VersionCleExclusion",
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
                    "empreinte_version",
                    models.CharField(
                        max_length=64, verbose_name="empreinte de la version de clé"
                    ),
                ),
                (
                    "created_at",
                    models.DateTimeField(
                        auto_now_add=True, verbose_name="enregistrée le"
                    ),
                ),
            ],
            options={
                "verbose_name": "version de la clé d'exclusion",
                "verbose_name_plural": "versions de la clé d'exclusion",
                "constraints": [
                    models.CheckConstraint(
                        condition=models.Q(("pk", 1)),
                        name="version_cle_exclusion_unique",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("empreinte_version__regex", "^[0-9a-f]{64}$")
                        ),
                        name="version_cle_exclusion_hex",
                    ),
                ],
            },
        ),
        migrations.RunPython(enregistrer_version, migrations.RunPython.noop),
    ]
