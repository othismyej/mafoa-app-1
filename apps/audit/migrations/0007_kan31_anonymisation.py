"""KAN-31 : anonymisation contrôlée du journal d'audit.

- colonne ``anonymise_le`` (ajout d'une colonne nullable : aucune ligne réécrite, aucun
  déclenchement du trigger) ;
- nouvelles actions (purge, droits des personnes, anonymisation) ;
- le trigger d'ajout seul refuse toujours DELETE, et refuse tout UPDATE **sauf** dans la
  procédure d'anonymisation : variable de session ``mafoa.audit_anonymisation = 'on'``
  (``set_config(..., true)``, locale à la transaction), date ``anonymise_le`` renseignée, et
  aucune modification de l'identifiant, de l'horodatage, de l'acteur, de l'action, de l'objet
  visé (type et identifiant) ni du navigateur. Seuls ``metadata``, ``before``, ``after``,
  ``object_repr``, ``ip_address`` et ``anonymise_le`` peuvent changer.

Réversible : le SQL inverse rétablit la fonction de la migration 0002 (refus inconditionnel).
"""

from django.db import migrations, models

FORWARD = """
CREATE OR REPLACE FUNCTION audit_journalaudit_append_only() RETURNS trigger
SET search_path = public
AS $$
BEGIN
    IF TG_OP = 'UPDATE'
       AND current_setting('mafoa.audit_anonymisation', true) = 'on'
       AND NEW.anonymise_le IS NOT NULL
       AND NEW.id = OLD.id
       AND NEW."timestamp" = OLD."timestamp"
       AND NEW.actor_id IS NOT DISTINCT FROM OLD.actor_id
       AND NEW.actor_repr = OLD.actor_repr
       AND NEW.action = OLD.action
       AND NEW.content_type_id IS NOT DISTINCT FROM OLD.content_type_id
       AND NEW.object_id = OLD.object_id
       AND NEW.user_agent = OLD.user_agent
    THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'Le journal d''audit est en ajout seul (% interdit).', TG_OP
        USING ERRCODE = 'insufficient_privilege';
END;
$$ LANGUAGE plpgsql;
"""

# Fonction de la migration 0002, à l'identique.
REVERSE = """
CREATE OR REPLACE FUNCTION audit_journalaudit_append_only() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'Le journal d''audit est en ajout seul (% interdit).', TG_OP
        USING ERRCODE = 'insufficient_privilege';
END;
$$ LANGUAGE plpgsql;
ALTER FUNCTION audit_journalaudit_append_only() RESET search_path;
"""


class Migration(migrations.Migration):

    dependencies = [
        ("audit", "0006_kan18_actions_mfa"),
    ]

    operations = [
        migrations.AddField(
            model_name="journalaudit",
            name="anonymise_le",
            field=models.DateTimeField(
                blank=True, editable=False, null=True, verbose_name="anonymisée le"
            ),
        ),
        migrations.AlterField(
            model_name="journalaudit",
            name="action",
            field=models.CharField(
                choices=[
                    ("login", "Connexion"),
                    ("login_failed", "Échec de connexion"),
                    ("logout", "Déconnexion"),
                    ("mfa_activated", "Double authentification activée"),
                    ("mfa_deactivated", "Double authentification désactivée"),
                    ("mfa_failed", "Code de double authentification refusé"),
                    ("mfa_recovery_code_used", "Code de récupération utilisé"),
                    (
                        "mfa_recovery_codes_regenerated",
                        "Codes de récupération régénérés",
                    ),
                    ("mfa_reset", "Double authentification réinitialisée"),
                    ("invitation_created", "Invitation créée"),
                    ("invitation_accepted", "Invitation acceptée"),
                    ("view", "Consultation"),
                    ("create", "Création"),
                    ("update", "Modification"),
                    ("delete", "Suppression"),
                    ("decision", "Décision"),
                    ("sync", "Synchronisation site"),
                    ("export", "Export"),
                    ("ai_call", "Appel IA"),
                    ("access_denied", "Accès refusé"),
                    ("lot", "Action en lot"),
                    ("detection", "Détection d'anomalies"),
                    ("purge_donnees", "Purge des données personnelles"),
                    ("droit_acces", "Droit d'accès (export des données)"),
                    ("droit_suppression", "Droit de suppression"),
                    ("audit_anonymisation", "Anonymisation du journal"),
                ],
                db_index=True,
                max_length=40,
                verbose_name="action",
            ),
        ),
        migrations.RunSQL(FORWARD, REVERSE),
    ]
