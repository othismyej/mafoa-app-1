"""KAN-31 (relecture conformité) : le trigger n'accepte plus qu'un effacement monotone.

La variable de session ``mafoa.audit_anonymisation`` (0007) peut être posée par n'importe
quelle session SQL : elle ne suffit plus. Même variable posée, un UPDATE n'est accepté que s'il
**efface** (jamais ne réécrit) :

- ``metadata``, ``before``, ``after`` : même structure (mêmes clés, mêmes longueurs de
  tableaux, mêmes types de conteneurs) ; une feuille ne peut changer que pour devenir
  exactement ``"[anonymisé]"``, et seulement si l'un de ses ancêtres porte une **clé
  effaçable** (liste figée ci-dessous : ``CLES_EFFACABLES``) ; une feuille déjà effacée ne
  change plus (fonction ``audit_jsonb_effacement_valide``) ;
- ``ip_address`` : inchangée, vidée (NULL), ou réseau /24 (IPv4) ou /48 (IPv6) de l'ancienne
  adresse, calculé depuis OLD ;
- ``object_repr`` : inchangé, ou gabarit ``<modèle> #<object_id>`` où ``<modèle>`` est l'un des
  noms **figés** dans ``MODELES_LIBELLE_NEUTRE``, **et** le nom du type de contenu de OLD
  (un libellé ne peut pas prendre le nom d'un autre modèle de la liste ; renommer une ligne
  de ``django_content_type`` ne permet au mieux qu'un nom de la liste figée), et
  ``object_id`` celui de OLD ;
- ``anonymise_le`` : vide, elle peut le rester (effacement partiel, par exemple des seuls
  identifiants d'une personne supprimée dans un rapport de synchronisation) ou prendre
  l'instant de la transaction (fenêtre d'une minute autour de ``now()``) ; posée, elle ne
  change plus ;
- ``anonymise_version`` (version de l'inventaire appliqué) : ne fait que croître, sans
  dépasser la version courante figée (``VERSION_INVENTAIRE``), et exige ``anonymise_le`` ;
- toutes les autres colonnes : immuables.

Les listes sont figées ici, et non importées du code : un test vérifie qu'elles restent
identiques à ``apps.audit.anonymisation`` (toute évolution de l'inventaire exige une nouvelle
migration).

DELETE reste interdit ; TRUNCATE est désormais refusé aussi (trigger ``BEFORE TRUNCATE``),
sauf sur une base de test Django (nom préfixé ``test_``), que le lanceur de tests vide par
TRUNCATE entre deux tests transactionnels.

Limite : ces protections valent contre le code applicatif. Tant que le rôle applicatif est
propriétaire de la table, il peut supprimer ou désactiver le trigger, ou remplacer ses
fonctions ; la cible de production (rôle dédié propriétaire, ``SECURITY DEFINER``,
``REVOKE``) est décrite dans la spécification.

Pas d'index GIN sur ``metadata`` : mesuré (EXPLAIN ANALYZE, 200 000 entrées), aucune des
recherches de la purge ne l'utiliserait (rapports de synchronisation : index ``action`` ;
recherches : un tiers des lignes ; entrées d'un dossier : OR de conditions), et il
alourdirait chaque écriture du journal.

Réversible : le SQL inverse rétablit la fonction de la 0007 et retire le reste.
"""

from django.db import migrations, models

#: Clés dont les valeurs (à toute profondeur) peuvent être effacées : inventaire KAN-31,
#: version 2 (``CLES_PERSONNELLES | CLES_IP`` de ``apps.audit.anonymisation``).
CLES_EFFACABLES = (
    "adresse_ip",
    "cin",
    "cin_normalise",
    "cle_identite",
    "commentaire",
    "date_naissance",
    "disponibilite",
    "donnees_declarees",
    "email",
    "email_normalise",
    "identifiant",
    "ip",
    "ip_address",
    "lieu_souhaite",
    "message",
    "motif",
    "motif_forcage",
    "motif_resolution",
    "nom",
    "nom_complet",
    "nom_fichier",
    "nom_normalise",
    "pays_recherche",
    "pieces_trop_volumineuses_detail",
    "poste_actuel",
    "prenom",
    "q",
    "recherche",
    "region",
    "sexe",
    "souhaits_ignores_detail",
    "source_id",
    "storage_key",
    "telephone",
    "telephone_normalise",
    "ville",
)
#: Version courante de l'inventaire (``VERSION_INVENTAIRE`` de ``apps.audit.anonymisation``) :
#: borne haute de ``anonymise_version`` (une entrée ne peut pas être sortie des passages
#: futurs) ; toute nouvelle version de l'inventaire exige une nouvelle migration.
VERSION_INVENTAIRE = 2
#: Noms de modèles admis dans un libellé neutre (``MODELES_DOSSIER``).
MODELES_LIBELLE_NEUTRE = (
    "candidat",
    "candidature",
    "piece",
    "detailsspontanee",
    "decision",
    "anomalie",
    "score",
    "verificationeligibilite",
    "extraction",
    "analyseadequation",
)


def _tableau(valeurs) -> str:
    return "ARRAY[" + ", ".join(f"'{v}'" for v in valeurs) + "]::text[]"


FORWARD = (
    r"""
CREATE OR REPLACE FUNCTION audit_cles_effacables() RETURNS text[]
LANGUAGE sql IMMUTABLE
SET search_path = public
AS $$ SELECT """
    + _tableau(CLES_EFFACABLES)
    + r""" $$;

CREATE OR REPLACE FUNCTION audit_modeles_libelle_neutre() RETURNS text[]
LANGUAGE sql IMMUTABLE
SET search_path = public
AS $$ SELECT """
    + _tableau(MODELES_LIBELLE_NEUTRE)
    + r""" $$;

CREATE OR REPLACE FUNCTION audit_jsonb_effacement_valide(
    ancien jsonb, nouveau jsonb, effacable boolean DEFAULT false
)
RETURNS boolean
LANGUAGE plpgsql IMMUTABLE
SET search_path = public
AS $$
DECLARE
    cle text;
    i integer;
    cles text[] := audit_cles_effacables();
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
            IF NOT audit_jsonb_effacement_valide(
                ancien -> cle, nouveau -> cle, effacable OR cle = ANY (cles)
            ) THEN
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
            IF NOT audit_jsonb_effacement_valide(ancien -> i, nouveau -> i, effacable) THEN
                RETURN false;
            END IF;
        END LOOP;
        RETURN true;
    END IF;
    -- Feuille modifiée : seul l'effacement est admis, et seulement sous une clé effaçable
    -- (une feuille effacée ne change plus, puisque ancien <> nouveau).
    RETURN effacable AND nouveau = '"[anonymisé]"'::jsonb;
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
                   AND NEW.object_repr IN (
                       SELECT m || ' #' || OLD.object_id
                       FROM unnest(audit_modeles_libelle_neutre()) AS m
                       JOIN django_content_type ct
                         ON ct.id = OLD.content_type_id AND ct.model = m
                   )
               )
           )
           AND (
               (OLD.anonymise_le IS NULL
                AND (NEW.anonymise_le IS NULL
                     OR NEW.anonymise_le BETWEEN now() - interval '1 minute'
                                             AND clock_timestamp() + interval '1 minute'))
               OR (OLD.anonymise_le IS NOT NULL AND NEW.anonymise_le = OLD.anonymise_le)
           )
           AND (
               NEW.anonymise_version IS NOT DISTINCT FROM OLD.anonymise_version
               OR (NEW.anonymise_version IS NOT NULL
                   AND NEW.anonymise_version <= """
    + str(VERSION_INVENTAIRE)
    + r"""
                   AND (OLD.anonymise_version IS NULL
                        OR NEW.anonymise_version > OLD.anonymise_version))
           )
           AND (NEW.anonymise_version IS NULL OR NEW.anonymise_le IS NOT NULL)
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
)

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
DROP FUNCTION IF EXISTS audit_jsonb_effacement_valide(jsonb, jsonb, boolean);
DROP FUNCTION IF EXISTS audit_cles_effacables();
DROP FUNCTION IF EXISTS audit_modeles_libelle_neutre();
"""


class Migration(migrations.Migration):
    dependencies = [
        ("audit", "0007_kan31_anonymisation"),
    ]

    operations = [
        migrations.AddField(
            model_name="journalaudit",
            name="anonymise_version",
            field=models.PositiveSmallIntegerField(
                blank=True,
                editable=False,
                null=True,
                verbose_name="version de l'inventaire appliquée",
            ),
        ),
        migrations.RunSQL(FORWARD, REVERSE),
    ]
