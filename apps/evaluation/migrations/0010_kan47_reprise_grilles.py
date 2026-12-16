"""KAN-47, lot 1 : reprise des données des grilles et des critères (voir 0009)."""

from django.db import migrations, models


def verifier_donnees(apps, schema_editor):
    Grille = apps.get_model("evaluation", "GrilleEvaluation")
    Critere = apps.get_model("evaluation", "Critere")
    problemes = []
    if Grille.objects.filter(offre__isnull=False).exists():
        problemes.append("grille rattachée à une offre d'emploi (Q7 : interdit)")
    if Grille.objects.filter(poste_concours__isnull=True, concours__isnull=True).exists():
        problemes.append("grille rattachée ni à un concours ni à un poste")
    modeles = (
        Grille.objects.filter(poste_concours__isnull=True, concours__isnull=False)
        .values("concours")
        .annotate(n=models.Count("id"))
        .filter(n__gt=1)
    )
    if modeles.exists():
        problemes.append("plusieurs grilles sans poste pour un même concours")
    actives = (
        Grille.objects.filter(active=True, poste_concours__isnull=False)
        .values("poste_concours")
        .annotate(n=models.Count("id"))
        .filter(n__gt=1)
    )
    if actives.exists():
        problemes.append("plusieurs grilles actives pour un même poste")
    versions = (
        Grille.objects.filter(poste_concours__isnull=False)
        .values("poste_concours", "version")
        .annotate(n=models.Count("id"))
        .filter(n__gt=1)
    )
    if versions.exists():
        problemes.append("deux grilles de même version pour un même poste")
    Score = apps.get_model("evaluation", "Score")
    if Score.objects.filter(grille__poste_concours__isnull=True).exists():
        # Une grille sans poste deviendrait le modèle du concours, qui ne note jamais (règle 5).
        problemes.append("score rattaché à une grille sans poste (deviendrait le modèle)")
    if Critere.objects.filter(ponderation__lte=0).exists():
        problemes.append("critère de pondération nulle")
    if problemes:
        raise RuntimeError(
            "Migration KAN-47 impossible sans intervention humaine : " + " ; ".join(problemes)
        )


def statut_depuis_active(apps, schema_editor):
    Grille = apps.get_model("evaluation", "GrilleEvaluation")
    Score = apps.get_model("evaluation", "Score")
    # Grille rattachée au concours seul : c'est le modèle du concours (règle 5).
    Grille.objects.filter(poste_concours__isnull=True).update(statut="modele")
    postes = Grille.objects.filter(poste_concours__isnull=False)
    postes.filter(active=True).update(statut="active")
    postes.filter(active=False).update(statut="archivee")
    # Retour d'un aller-retour 0011 → 0008 → 0011 : une version inactive plus récente que la
    # version active du poste ne peut être qu'un brouillon (l'activation archive toujours les
    # versions antérieures).
    for active in postes.filter(active=True).values("poste_concours", "version"):
        brouillon = (
            postes.filter(
                active=False,
                poste_concours=active["poste_concours"],
                version__gt=active["version"],
            )
            .order_by("-version")
            .first()
        )
        if brouillon is not None:
            Grille.objects.filter(pk=brouillon.pk).update(statut="brouillon")
    # Poste sans aucune version active (brouillon v1 initialisé, jamais activé) : sa version la
    # plus récente redevient un brouillon, à condition qu'aucun score ne la référence ; elle
    # reste ainsi modifiable et activable. Les versions plus anciennes restent archivées.
    sans_active = (
        postes.values_list("poste_concours", flat=True)
        .order_by()
        .distinct()
        .exclude(poste_concours__in=postes.filter(active=True).values("poste_concours"))
    )
    for poste_id in sans_active:
        derniere = postes.filter(poste_concours=poste_id).order_by("-version").first()
        if derniere is not None and not Score.objects.filter(grille_id=derniere.pk).exists():
            Grille.objects.filter(pk=derniere.pk).update(statut="brouillon")
    # Règle 19 : une version déjà référencée par un score est figée.
    for grille_id in Score.objects.values_list("grille_id", flat=True).order_by().distinct():
        premier = Score.objects.filter(grille_id=grille_id).order_by("created_at").first()
        Grille.objects.filter(pk=grille_id).update(figee_le=premier.created_at)


def active_depuis_statut(apps, schema_editor):
    Grille = apps.get_model("evaluation", "GrilleEvaluation")
    Grille.objects.update(active=False)
    Grille.objects.filter(statut__in=["active", "modele"]).update(active=True)


def attribuer_codes(apps, schema_editor):
    Critere = apps.get_model("evaluation", "Critere")
    grilles = Critere.objects.values_list("grille_id", flat=True).order_by().distinct()
    for grille_id in grilles:
        criteres = Critere.objects.filter(grille_id=grille_id).order_by("ordre", "id")
        for n, critere in enumerate(criteres, start=1):
            Critere.objects.filter(pk=critere.pk).update(code=f"k{n}")


class Migration(migrations.Migration):
    dependencies = [
        ("evaluation", "0009_kan47_grilles_versionnees"),
    ]

    operations = [
        migrations.RunPython(verifier_donnees, migrations.RunPython.noop),
        migrations.RunPython(statut_depuis_active, active_depuis_statut),
        migrations.RunPython(attribuer_codes, migrations.RunPython.noop),
    ]
