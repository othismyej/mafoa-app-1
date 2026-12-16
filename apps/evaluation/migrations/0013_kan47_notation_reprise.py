"""KAN-47, lot 2 (voir 0012) : reprise des valeurs « retenues » des notations existantes.

Sens direct : note retenue = note IA (aucune correction n'existe encore). Sens inverse (avant le
retour à 0011, qui rend ``note_globale`` et ``ScoreCritere.note`` obligatoires) : **aucune note
absente n'est transformée en 0**. Les notations sans note globale (en attente, en cours, en
échec, écartées, non calculables, manuelles non saisies) sont supprimées, ainsi que toute
notation dont un critère n'a pas de note (non évaluable, à vérifier, non évalué) : le score
entier, plutôt qu'un 0 inventé. Les corrections humaines sont retirées (la table disparaît avec
0012) ; les notations conservées gardent leur note IA. Transaction distincte des modifications
de schéma (PostgreSQL).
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
    CorrectionNote = apps.get_model("evaluation", "CorrectionNote")
    # Le gestionnaire historique n'a pas les garde-fous d'ajout seul : suppression possible.
    CorrectionNote.objects.all().delete()
    sans_note = Score.objects.filter(note_globale__isnull=True).values("pk")
    critere_sans_note = ScoreCritere.objects.filter(note__isnull=True).values("score_id")
    a_supprimer = Score.objects.filter(pk__in=sans_note) | Score.objects.filter(
        pk__in=critere_sans_note
    )
    ids = list(a_supprimer.values_list("pk", flat=True))
    ScoreCritere.objects.filter(score_id__in=ids).delete()
    Score.objects.filter(pk__in=ids).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("evaluation", "0012_kan47_notation"),
    ]

    operations = [migrations.RunPython(reprendre, annuler)]
