"""KAN-31 (relecture conformité) : le trigger n'accepte plus qu'un effacement monotone.

La variable de session ``mafoa.audit_anonymisation`` (0007) peut être posée par n'importe
quelle session SQL : elle ne suffit plus. Même variable posée, un UPDATE n'est accepté que s'il
**efface** (jamais ne réécrit) :

- ``metadata``, ``before``, ``after`` : même structure (mêmes clés, mêmes longueurs de
  tableaux, mêmes types de conteneurs) ; chaque feuille modifiée vaut exactement
  ``"[anonymisé]"`` ; une feuille déjà effacée ne change plus
  (fonction ``audit_jsonb_effacement_valide``) ;
- ``ip_address`` : inchangée, vidée (NULL), ou réseau /24 (IPv4) ou /48 (IPv6) de l'ancienne
  adresse, calculé depuis OLD ;
- ``object_repr`` : inchangé, ou gabarit déterministe ``<modèle> #<identifiant>``
  (``django_content_type.model`` du type visé, espace, dièse, ``object_id``, tronqué à 255),
  par exemple ``candidature #42`` ;
- ``anonymise_le`` : renseignée à l'instant de la transaction (fenêtre d'une minute autour de
  ``now()``) si elle était vide ; sinon inchangée ;
- toutes les autres colonnes : immuables.

DELETE reste interdit ; TRUNCATE est désormais refusé aussi (trigger ``BEFORE TRUNCATE``),
sauf sur une base de test Django (nom préfixé ``test_``), que le lanceur de tests vide par
TRUNCATE entre deux tests transactionnels.

Pas d'index GIN sur ``metadata`` : mesuré (EXPLAIN ANALYZE, 200 000 entrées), aucune des
recherches de la purge ne l'utiliserait (rapports de synchronisation : index ``action`` ;
recherches : un tiers des lignes ; entrées d'un dossier : OR de conditions), et il
alourdirait chaque écriture du journal.

Réversible : le SQL inverse rétablit la fonction de la 0007 et retire le reste.
"""

from django.db import migrations

FORWARD = r"""
CREATE OR REPLACE FUNCTION audit_jsonb_effacement_valide(ancien jsonb, nouveau jsonb)
RETURNS boolean
LANGUAGE plpgsql IMMUTABLE
SET search_path = public
AS $$
DECLARE
    cle text;
    i integer;
BEGIN
    IF ancien IS NULL OR nouveau IS NULL THEN
        RETURN ancien IS NULL AND nouveau IS NULL;
    END IF;
    IF ancien = nouveau THEN
        RETURN true;
    END IF;
    IF jsonb_typeof(ancien) = 'object' THEN
        IF jsonb_typeof(nouveau) <> 'object' THEN
            RETURN false;
        END IF;
        IF (SELECT coalesce(array_agg(k ORDER BY k), '{}'::text[]) FROM jsonb_object_keys(ancien) k)
           IS DISTINCT FROM
           (SELECT coalesce(array_agg(k ORDER BY k), '{}'::text[]) FROM jsonb_object_keys(nouveau) k)
        THEN
            RETURN false;
        END IF;
        FOR cle IN SELECT jsonb_object_keys(ancien) LOOP
            IF NOT audit_jsonb_effacement_valide(ancien -> cle, nouveau -> cle) THEN
                RETURN false;
            END IF;
        END LOOP;
        RETURN true;
    END IF;
    IF jsonb_typeof(ancien) = 'array' THEN
        IF jsonb_typeof(nouveau) <> 'array'
           OR jsonb_array_length(ancien) <> jsonb_array_length(nouveau) THEN
            RETURN false;
        END IF;
        FOR i IN 0 .. jsonb_array_length(ancien) - 1 LOOP
            IF NOT audit_jsonb_effacement_valide(ancien -> i, nouveau -> i) THEN
                RETURN false;
            END IF;
        END LOOP;
        RETURN true;
    END IF;
    -- Feuille modifiée : seul l'effacement est admis (une feuille effacée ne change plus,
    -- puisque ancien <> nouveau).
    RETURN jsonb_typeof(nouveau) <> 'object' AND jsonb_typeof(nouveau) <> 'array'
        AND nouveau = '"[anonymisé]"'::jsonb;
END;
$$;

CREATE OR REPLACE FUNCTION audit_journalaudit_append_only() RETURNS trigger
SET search_path = public
AS $$
DECLARE
    prefixe integer;
    complet integer;
BEGIN
    IF TG_OP = 'TRUNCATE' THEN
        IF current_database() LIKE 'test\_%' THEN
            RETURN NULL;  -- base de test Django : vidage entre deux tests transactionnels
        END IF;
        RAISE EXCEPTION 'Le journal d''audit est en ajout seul (TRUNCATE interdit).'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF TG_OP = 'UPDATE' AND current_setting('mafoa.audit_anonymisation', true) = 'on' THEN
        IF OLD.ip_address IS NOT NULL THEN
            prefixe := CASE WHEN family(OLD.ip_address) = 4 THEN 24 ELSE 48 END;
            complet := CASE WHEN family(OLD.ip_address) = 4 THEN 32 ELSE 128 END;
        END IF;
        IF NEW.id = OLD.id
           AND NEW."timestamp" = OLD."timestamp"
           AND NEW.actor_id IS NOT DISTINCT FROM OLD.actor_id
           AND NEW.actor_repr = OLD.actor_repr
           AND NEW.action = OLD.action
           AND NEW.content_type_id IS NOT DISTINCT FROM OLD.content_type_id
           AND NEW.object_id = OLD.object_id
           AND NEW.user_agent = OLD.user_agent
           AND audit_jsonb_effacement_valide(OLD.metadata, NEW.metadata)
           AND audit_jsonb_effacement_valide(OLD.before, NEW.before)
           AND audit_jsonb_effacement_valide(OLD.after, NEW.after)
           AND (
               NEW.ip_address IS NOT DISTINCT FROM OLD.ip_address
               OR NEW.ip_address IS NULL
               OR NEW.ip_address = set_masklen(
                   network(set_masklen(OLD.ip_address, prefixe))::inet, complet
               )
           )
           AND (
               NEW.object_repr = OLD.object_repr
               OR (
                   OLD.content_type_id IS NOT NULL
                   AND OLD.object_id <> ''
                   AND NEW.object_repr = left(
                       (SELECT ct.model FROM django_content_type ct
                        WHERE ct.id = OLD.content_type_id) || ' #' || OLD.object_id,
                       255
                   )
               )
           )
           AND (
               (OLD.anonymise_le IS NULL
                AND NEW.anonymise_le BETWEEN now() - interval '1 minute'
                                         AND clock_timestamp() + interval '1 minute')
               OR (OLD.anonymise_le IS NOT NULL AND NEW.anonymise_le = OLD.anonymise_le)
           )
        THEN
            RETURN NEW;
        END IF;
        RAISE EXCEPTION 'Le journal d''audit est en ajout seul : seule une anonymisation par effacement est admise.'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RAISE EXCEPTION 'Le journal d''audit est en ajout seul (% interdit).', TG_OP
        USING ERRCODE = 'insufficient_privilege';
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER audit_journalaudit_no_truncate
    BEFORE TRUNCATE ON audit_journalaudit
    FOR EACH STATEMENT EXECUTE FUNCTION audit_journalaudit_append_only();
"""

# Fonction de la migration 0007, à l'identique.
REVERSE = """
DROP TRIGGER IF EXISTS audit_journalaudit_no_truncate ON audit_journalaudit;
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
DROP FUNCTION IF EXISTS audit_jsonb_effacement_valide(jsonb, jsonb);
"""


class Migration(migrations.Migration):

    dependencies = [
        ("audit", "0007_kan31_anonymisation"),
    ]

    operations = [
        migrations.RunSQL(FORWARD, REVERSE),
    ]
