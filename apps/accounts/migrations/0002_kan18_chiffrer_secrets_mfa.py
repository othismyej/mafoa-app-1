"""KAN-18 : chiffre (Fernet) les secrets de double authentification déjà en base.

Idempotente : une valeur déjà chiffrée (préfixe « fernet: ») n'est pas rechiffrée.
Réversible : le retour arrière remet les secrets en clair (format attendu par allauth sans
adaptateur de chiffrement).
"""

from django.db import migrations


def chiffrer(apps, schema_editor):
    from apps.accounts.mfa_crypto import appliquer, chiffrer_data

    Authenticator = apps.get_model("mfa", "Authenticator")
    appliquer(Authenticator.objects.using(schema_editor.connection.alias).all(), chiffrer_data)


def dechiffrer(apps, schema_editor):
    from apps.accounts.mfa_crypto import appliquer, dechiffrer_data

    Authenticator = apps.get_model("mfa", "Authenticator")
    appliquer(Authenticator.objects.using(schema_editor.connection.alias).all(), dechiffrer_data)


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0001_initial"),
        ("mfa", "0003_authenticator_type_uniq"),
    ]

    operations = [migrations.RunPython(chiffrer, dechiffrer)]
