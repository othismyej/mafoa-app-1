"""KAN-47, lot 1 (voir 0009) : retrait de ``active`` (remplacé par ``statut``) et
contraintes des grilles et des critères (règle 50). Transaction distincte de la reprise des
données (PostgreSQL refuse un ``ALTER TABLE`` sur une table aux déclencheurs en attente)."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("evaluation", "0010_kan47_reprise_grilles"),
    ]

    operations = [
        migrations.RemoveField(model_name="grilleevaluation", name="active"),
        migrations.RemoveConstraint(model_name="critere", name="critere_ponderation_pos"),
        migrations.AddConstraint(
            model_name="critere",
            constraint=models.CheckConstraint(
                condition=models.Q(("ponderation__gt", 0)), name="critere_ponderation_pos"
            ),
        ),
        migrations.AddConstraint(
            model_name="critere",
            constraint=models.UniqueConstraint(
                fields=("grille", "code"), name="uniq_critere_grille_code"
            ),
        ),
        # --- Contraintes de la grille (règle 50) ------------------------------------------
        migrations.AddConstraint(
            model_name="grilleevaluation",
            constraint=models.CheckConstraint(
                condition=models.Q(
                    models.Q(
                        ("concours__isnull", False),
                        ("poste_concours__isnull", True),
                        ("statut", "modele"),
                    ),
                    models.Q(
                        models.Q(("statut", "modele"), _negated=True),
                        ("poste_concours__isnull", False),
                    ),
                    _connector="OR",
                ),
                name="grille_modele_ou_poste",
            ),
        ),
        migrations.AddConstraint(
            model_name="grilleevaluation",
            constraint=models.CheckConstraint(
                condition=models.Q(("offre__isnull", True)), name="grille_sans_offre"
            ),
        ),
        migrations.AddConstraint(
            model_name="grilleevaluation",
            constraint=models.CheckConstraint(
                condition=models.Q(("statut__in", ["modele", "brouillon", "active", "archivee"])),
                name="grille_statut_valide",
            ),
        ),
        migrations.AddConstraint(
            model_name="grilleevaluation",
            constraint=models.UniqueConstraint(
                condition=models.Q(("statut", "modele")),
                fields=("concours",),
                name="uniq_grille_modele",
            ),
        ),
        migrations.AddConstraint(
            model_name="grilleevaluation",
            constraint=models.UniqueConstraint(
                condition=models.Q(("statut", "active")),
                fields=("poste_concours",),
                name="uniq_grille_poste_active",
            ),
        ),
        migrations.AddConstraint(
            model_name="grilleevaluation",
            constraint=models.UniqueConstraint(
                condition=models.Q(("statut", "brouillon")),
                fields=("poste_concours",),
                name="uniq_grille_poste_brouillon",
            ),
        ),
        migrations.AddConstraint(
            model_name="grilleevaluation",
            constraint=models.UniqueConstraint(
                condition=models.Q(("poste_concours__isnull", False)),
                fields=("poste_concours", "version"),
                name="uniq_grille_poste_version",
            ),
        ),
    ]
