"""KAN-47, lot 2 (voir 0012) : reprise des valeurs « retenues » des notations existantes.

Sens direct : note retenue = note IA (aucune correction n'existe encore). Sens inverse (avant le
retour à 0011, qui rend ``note_globale`` et ``ScoreCritere.note`` obligatoires) : une note
absente est ramenée à 0 et les corrections sont retirées (la table disparaît avec 0012).
Transaction distincte des modifications de schéma (PostgreSQL).
"""

from django.db import migrations
from django.db.models import F


def reprendre(apps, schema_editor):
    Score = apps.get_model("evaluation", "Score")
    ScoreCritere = apps.get_model("evaluation", "ScoreCritere")
    Score.objects.filter(note_retenue__isnull=True, note_globale__isnull=False).update(
        note_retenue=F("note_globale")
    )
    ScoreCritere.objects.filter(note_retenue__isnull=True, note__isnull=False).update(
        note_retenue=F("note")
    )


def annuler(apps, schema_editor):
    Score = apps.get_model("evaluation", "Score")
    ScoreCritere = apps.get_model("evaluation", "ScoreCritere")
    Score.objects.filter(note_globale__isnull=True).update(note_globale=0)
    ScoreCritere.objects.filter(note__isnull=True).update(note=0)


class Migration(migrations.Migration):
    dependencies = [
        ("evaluation", "0012_kan47_notation"),
    ]

    operations = [migrations.RunPython(reprendre, annuler)]
