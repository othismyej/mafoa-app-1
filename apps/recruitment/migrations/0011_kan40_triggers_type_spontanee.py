"""Déclencheurs PostgreSQL (KAN-40, règles 5 à 7).

- Le type d'une candidature est fixé à sa création (KAN-39, règle 14) : tout ``UPDATE`` qui le
  change est refusé, même hors de Django (``QuerySet.update()``, SQL direct).
- Les souhaits (``DetailsSpontanee``) ne se rattachent qu'à une candidature spontanée (KAN-39,
  règle 7).

Le contrôle applicatif (``DetailsSpontanee.save()``, conflits de type de la synchronisation)
est conservé. Erreur SQLSTATE 23000 : ``IntegrityError`` côté Django.
"""

from django.db import migrations

FORWARD = """
CREATE OR REPLACE FUNCTION recruitment_candidature_type_immuable() RETURNS trigger
SET search_path = public
AS $$
BEGIN
    RAISE EXCEPTION 'Le type d''une candidature est fixé à sa création (KAN-39, règle 14).'
        USING ERRCODE = 'integrity_constraint_violation';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER recruitment_candidature_type_immuable
    BEFORE UPDATE OF type ON recruitment_candidature
    FOR EACH ROW
    WHEN (OLD.type IS DISTINCT FROM NEW.type)
    EXECUTE FUNCTION recruitment_candidature_type_immuable();

CREATE OR REPLACE FUNCTION recruitment_detailsspontanee_type_spontanee() RETURNS trigger
SET search_path = public
AS $$
DECLARE
    type_candidature varchar;
BEGIN
    SELECT type INTO type_candidature
        FROM recruitment_candidature WHERE id = NEW.candidature_id;
    IF type_candidature IS DISTINCT FROM 'spontanee' THEN
        RAISE EXCEPTION 'Les souhaits ne concernent que les candidatures spontanées (KAN-39, règle 7).'
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER recruitment_detailsspontanee_type_spontanee
    BEFORE INSERT OR UPDATE OF candidature_id ON recruitment_detailsspontanee
    FOR EACH ROW EXECUTE FUNCTION recruitment_detailsspontanee_type_spontanee();
"""

REVERSE = """
DROP TRIGGER IF EXISTS recruitment_detailsspontanee_type_spontanee
    ON recruitment_detailsspontanee;
DROP FUNCTION IF EXISTS recruitment_detailsspontanee_type_spontanee();
DROP TRIGGER IF EXISTS recruitment_candidature_type_immuable ON recruitment_candidature;
DROP FUNCTION IF EXISTS recruitment_candidature_type_immuable();
"""


class Migration(migrations.Migration):
    dependencies = [("recruitment", "0010_kan46_presence_verifiee")]

    operations = [migrations.RunSQL(FORWARD, REVERSE)]
