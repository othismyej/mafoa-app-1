"""KAN-46, lot 2 : candidat en nom complet, « un poste par concours » devenu anomalie,
empreinte des données sources, pièces remplacées ou absentes, documents demandés.

Données : ``nom_complet`` rempli par « prénom nom » pour les candidats existants (``nom`` et
``prenom`` conservés, fiables pour ces données fictives) et clés de rapprochement recalculées
(règles 37 et 39). Réversible : l'annulation recalcule les clés depuis nom et prénom (et recopie
le nom complet dans ``nom`` quand celui-ci est vide). Fonctions de normalisation recopiées,
figées, pour ne pas dépendre du code courant.

Limites de l'annulation : la colonne ``nom_complet`` est supprimée (le nom complet tel que saisi
est perdu, sauf la copie faite dans ``nom``, **tronquée à 150 caractères**) ; elle est refusée si
un candidat a plusieurs candidatures dans un même concours (aucune suppression de données).
"""

import re
import unicodedata

from django.db import migrations, models


def _normalize_text(value):
    value = unicodedata.normalize("NFKD", value or "")
    value = "".join(c for c in value if not unicodedata.combining(c))
    value = re.sub(r"[^a-z0-9+]+", " ", value.lower())
    return re.sub(r"\s+", " ", value).strip()


def _cles(texte, date_naissance):
    nom = " ".join(sorted(_normalize_text(texte).split()))
    cle = f"{nom}|{date_naissance.isoformat()}" if date_naissance else ""
    return nom, cle


def remplir_nom_complet(apps, schema_editor):
    Candidat = apps.get_model("recruitment", "Candidat")
    for c in Candidat.objects.all().only("id", "nom", "prenom", "nom_complet", "date_naissance"):
        if not (c.nom_complet or "").strip():
            c.nom_complet = f"{c.prenom or ''} {c.nom or ''}".strip()
        c.nom_normalise, c.cle_identite = _cles(c.nom_complet, c.date_naissance)
        c.save(update_fields=["nom_complet", "nom_normalise", "cle_identite"])


def restaurer_nom_prenom(apps, schema_editor):
    Candidat = apps.get_model("recruitment", "Candidat")
    for c in Candidat.objects.all().only("id", "nom", "prenom", "nom_complet", "date_naissance"):
        if not (c.nom or "").strip() and not (c.prenom or "").strip() and c.nom_complet:
            c.nom = c.nom_complet[:150]
        c.nom_normalise, c.cle_identite = _cles(f"{c.nom} {c.prenom}", c.date_naissance)
        c.save(update_fields=["nom", "nom_normalise", "cle_identite"])


def verifier_annulation_possible(apps, schema_editor):
    """Annulation : la contrainte « un poste par concours » ne peut être recréée que si aucun
    candidat n'a plusieurs candidatures dans un même concours. Rien n'est supprimé : en cas de
    conflit, l'annulation est refusée avec un message explicite."""
    Candidature = apps.get_model("recruitment", "Candidature")
    conflits = (
        Candidature.objects.filter(concours__isnull=False)
        .values("candidat_id", "concours_id")
        .annotate(n=models.Count("id"))
        .filter(n__gt=1)
        .count()
    )
    if conflits:
        raise RuntimeError(
            f"Annulation impossible : {conflits} candidat(s) ont plusieurs candidatures dans un "
            "même concours (permis depuis KAN-46). Aucune donnée n'est supprimée par une "
            "migration ; traiter ces candidatures avant d'annuler."
        )


class Migration(migrations.Migration):

    dependencies = [
        ("recruitment", "0007_kan46_identifiants_site"),
    ]

    operations = [
        migrations.AlterModelOptions(
            name="candidat",
            options={
                "ordering": ["nom_normalise", "id"],
                "verbose_name": "candidat",
                "verbose_name_plural": "candidats",
            },
        ),
        migrations.RemoveConstraint(
            model_name="candidature",
            name="uniq_candidature_un_poste_par_concours",
        ),
        migrations.RunPython(migrations.RunPython.noop, verifier_annulation_possible),
        migrations.AddField(
            model_name="candidat",
            name="nom_complet",
            field=models.CharField(
                blank=True,
                help_text="Nom complet tel que saisi sur le site (source de vérité).",
                max_length=255,
                verbose_name="nom complet",
            ),
        ),
        migrations.AddField(
            model_name="candidature",
            name="empreinte_source",
            field=models.CharField(
                blank=True,
                editable=False,
                max_length=64,
                verbose_name="empreinte des données sources",
            ),
        ),
        migrations.AddField(
            model_name="candidature",
            name="modifiee_source_apres_decision",
            field=models.BooleanField(
                default=False,
                editable=False,
                verbose_name="modifiée après une décision humaine",
            ),
        ),
        migrations.AddField(
            model_name="candidature",
            name="modifiee_source_le",
            field=models.DateTimeField(
                blank=True,
                editable=False,
                help_text="Dernière modification du dossier constatée sur le site après son dépôt.",
                null=True,
                verbose_name="modifiée sur le site le",
            ),
        ),
        migrations.AddField(
            model_name="piece",
            name="absente_du_site_le",
            field=models.DateTimeField(
                blank=True, null=True, verbose_name="absente du site le"
            ),
        ),
        migrations.AddField(
            model_name="piece",
            name="remplacee_le",
            field=models.DateTimeField(
                blank=True,
                help_text="Version remplacée par une nouvelle version sur le site (CV).",
                null=True,
                verbose_name="remplacée sur le site le",
            ),
        ),
        migrations.AddField(
            model_name="posteconcours",
            name="documents_demandes",
            field=models.BooleanField(
                default=True,
                help_text="Faux : le site ne demande aucun document (aucune pièce obligatoire).",
                verbose_name="documents demandés",
            ),
        ),
        migrations.AlterField(
            model_name="candidat",
            name="nom",
            field=models.CharField(
                blank=True,
                help_text="Seulement si fourni séparément et fiable.",
                max_length=150,
                verbose_name="nom",
            ),
        ),
        migrations.AlterField(
            model_name="candidat",
            name="prenom",
            field=models.CharField(
                blank=True,
                help_text="Seulement si fourni séparément et fiable.",
                max_length=150,
                verbose_name="prénom",
            ),
        ),
        migrations.RunPython(remplir_nom_complet, restaurer_nom_prenom),
        migrations.AddConstraint(
            model_name="candidature",
            constraint=models.UniqueConstraint(
                condition=models.Q(("poste_concours__isnull", False)),
                fields=("candidat", "poste_concours"),
                name="uniq_candidature_par_poste",
                violation_error_message="Ce candidat a déjà postulé à ce poste.",
            ),
        ),
    ]
