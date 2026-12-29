"""Tests de KAN-26 (``DatabaseSource`` sur la base du site simulée) et KAN-27 (pièces Spaces).

Spécification : ``docs/specs/KAN-26-27-database-source-spaces.md`` (critères CA1 à CA24).
La base du site est **simulée** (``integrations/site_source/simulation``), créée dans des bases
PostgreSQL jetables et lue par un rôle en lecture seule (``tests/site_simule.py``). Les lectures
Spaces passent par un client ``boto3`` stubbé (``botocore.stub.Stubber``) : aucun appel réseau.
"""

from __future__ import annotations

import dataclasses
import hashlib
import io
import os
import re
import subprocess
import sys
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from botocore.exceptions import ReadTimeoutError
from botocore.response import StreamingBody
from botocore.stub import Stubber
from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.audit.models import AuditAction, JournalAudit
from apps.recruitment.models import (
    Candidat,
    Candidature,
    Concours,
    DetailsSpontanee,
    OffreEmploi,
    Organisation,
    Piece,
    PosteConcours,
    PublicationPoste,
)
from integrations.site_source import simulation
from integrations.site_source.base import CleNonAutorisee, PieceTooLarge, get_source, lire_piece
from integrations.site_source.configuration import (
    configuration_base_site,
    lecture_seule_imposee,
)
from integrations.site_source.database_source import (
    COLONNES_INTERDITES,
    COLONNES_LUES,
    AccesSiteNonSur,
    DatabaseSource,
    cles_hors_liste_blanche,
    statut_offre,
    texte_depuis_html,
)
from integrations.site_source.privileges import verifier_privileges
from integrations.site_source.router import refuser_hors_lecture
from integrations.site_source.spaces import (
    ConfigurationSpaces,
    EmpreinteDivergente,
    LecteurSpaces,
    SpacesIndisponible,
    SpacesNonConfigure,
    creer_client,
)
from integrations.site_source.sync import sync_from_source

from .site_simule import LecteurFictif, admin, alias_site, connexion_site

BASE_DIR = settings.BASE_DIR
DOC = BASE_DIR / "docs" / "site" / "database-source.md"

CA = "CA-f1000000-0000-4000-8000-00000000000{}".format
CLE_DOSSIER = (
    "media/concour_applications/concours-fictif-srm-nord-2026/ingenieur-reseaux/"
    "u-0a0a0a0a0a0a0a0a0a0a0a01/7c1d0b2e-0000-4000-8000-000000000001.pdf"
)


def _ids(objets) -> set[str]:
    return {o.source_id for o in objets}


# --------------------------------------------------------------------------------------
# CA1 à CA3 — base simulée : script unique, données fictives
# --------------------------------------------------------------------------------------


def test_ca1_script_des_vues_identique_au_contrat():
    """Le SQL remis au développeur du site (§4 du contrat) est celui que les tests exécutent."""
    doc = DOC.read_text(encoding="utf-8")
    debut = doc.index("## 4. Vues SQL")
    a = doc.index("```sql\n", debut) + len("```sql\n")
    b = doc.index("```", a)
    assert doc[a:b] == simulation.VUES.read_text(encoding="utf-8")


def test_ca1_chaque_vue_lue_est_creee_et_inversement():
    script = simulation.VUES.read_text(encoding="utf-8")
    creees = set(re.findall(r"CREATE VIEW mafoa_ro\.([a-z_]+)", script))
    assert creees == set(COLONNES_LUES)
    # Vues filtrées sur des données personnelles : security_barrier.
    for vue in ("profils", "experiences", "formations", "langues", "certificats"):
        assert f"CREATE VIEW mafoa_ro.{vue} WITH (security_barrier) AS" in script, vue


@pytest.mark.django_db
def test_ca1_colonnes_des_vues_egales_aux_colonnes_lues(source_base_simulee):
    """Chaque vue expose exactement les colonnes lues : ni manquante, ni non lue."""
    lignes = source_base_simulee._lignes(
        "SELECT table_name, column_name FROM information_schema.columns "
        "WHERE table_schema = 'mafoa_ro'"
    )
    reelles: dict[str, set[str]] = {}
    for ligne in lignes:
        reelles.setdefault(ligne["table_name"], set()).add(ligne["column_name"])
    assert reelles == {vue: set(cols) for vue, cols in COLONNES_LUES.items()}
    source = (BASE_DIR / "integrations" / "site_source" / "database_source.py").read_text()
    assert not re.findall(r'"[^"\n]*\bSELECT\s+(?:\w+\.)?\*[^"\n]*"', source)


def test_ca2_donnees_fictives_uniquement():
    donnees = simulation.DONNEES.read_text(encoding="utf-8")
    emails = set(re.findall(r"[\w.+-]+@[\w.-]+", donnees))
    assert emails and all(e.endswith("@exemple.test") for e in emails), emails
    assert set(re.findall(r"'(ZZ\d+)'", donnees))
    assert not re.findall(r"'(?!ZZ)[A-Z]{1,2}\d{5,6}'", donnees)  # aucune CIN hors « ZZ »
    noms = re.findall(r"\(\d{3}, \d+, (?:'[A-Z]+'|NULL), '([^']*)'", donnees)
    assert noms and all(n == "" or "fictif" in n.lower() for n in noms), noms
    for tel in re.findall(r"'(0[5-7]\d{8})'", donnees):
        assert tel.startswith("0600"), tel


@pytest.mark.django_db
def test_ca3_vues_et_snapshots_sans_donnee_sensible(source_base_simulee):
    """Aucune colonne sensible exposée ; aucune CIN (ni e-mail, civilité…) dans les snapshots ;
    CIN et date de naissance seulement dans ``mafoa_ro.profils``."""
    lignes = source_base_simulee._lignes(
        "SELECT table_name, column_name FROM information_schema.columns "
        "WHERE table_schema = 'mafoa_ro'"
    )
    exposees = {(ligne["table_name"], ligne["column_name"]) for ligne in lignes}
    assert not {c for _v, c in exposees} & COLONNES_INTERDITES
    assert {v for v, c in exposees if c in ("cin", "birth_date")} == {"profils"}
    snapshot = source_base_simulee._lignes(
        "SELECT profile_snapshot FROM mafoa_ro.candidatures_concours "
        "UNION ALL SELECT profile_snapshot FROM mafoa_ro.candidatures_offres"
    )
    for ligne in snapshot:
        assert not cles_hors_liste_blanche(ligne["profile_snapshot"])
        texte = ligne["profile_snapshot"] or ""
        for cle in ("gender", "address", "region", "linkedin", "current_salary", "cin", "email"):
            assert f'"{cle}' not in texte, cle


# --------------------------------------------------------------------------------------
# CA4 à CA7 — configuration de l'alias « site »
# --------------------------------------------------------------------------------------


def test_ca4_configuration_lecture_seule():
    config = configuration_base_site(
        "postgres://lecteur:secret@site.exemple.test:25060/site?sslmode=require&options=-c%20search_path%3Dmafoa_ro"
    )
    assert config["ENGINE"] == "django.db.backends.postgresql"
    assert config["ATOMIC_REQUESTS"] is False and config["AUTOCOMMIT"] is True
    assert config["CONN_MAX_AGE"] == 0 and config["TEST"] == {"MIGRATE": False}
    options = config["OPTIONS"]
    assert options["sslmode"] == "require"
    assert "-c default_transaction_read_only=on" in options["options"]
    assert "search_path" in options["options"]  # options de l'URL conservées
    assert lecture_seule_imposee(config)
    assert not lecture_seule_imposee({**config, "ATOMIC_REQUESTS": True})
    assert not lecture_seule_imposee({**config, "OPTIONS": {}})
    with pytest.raises(ValueError):
        configuration_base_site("mysql://u:p@h/db")


def test_ca5_alias_absent_sans_url():
    assert "site" not in settings.DATABASES
    with pytest.raises(ImproperlyConfigured, match="SITE_DATABASE_URL"):
        get_source("database")


def _settings_dans_un_processus(env: dict, code: str) -> str:
    environnement = {k: v for k, v in os.environ.items() if not k.startswith(("SITE_", "SPACES_"))}
    environnement.update(
        {
            "DJANGO_SECRET_KEY": "test-only-not-secret",
            "DATABASE_URL": "postgres://mafoa:mafoa@localhost:5432/mafoa",
            "PYTHONPATH": str(BASE_DIR),
            **env,
        }
    )
    resultat = subprocess.run(  # noqa: S603 — interpréteur courant, code constant
        [sys.executable, "-c", f"import config.settings.base as b\n{code}"],
        cwd=BASE_DIR,
        env=environnement,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    return resultat.stdout.strip()


def test_ca6_alias_declare_si_url_sans_reglage_django():
    """L'URL (qui contient le mot de passe) n'est jamais un réglage Django : seul l'alias
    ``site`` en lecture seule en est déduit."""
    sortie = _settings_dans_un_processus(
        {"SITE_DATABASE_URL": "postgres://lecteur:motdepassefictif@site.exemple.test:5432/site"},
        "d = b.DATABASES['site']\n"
        "print(d['NAME'], d['ATOMIC_REQUESTS'], d['OPTIONS']['options'])\n"
        "print(any('motdepassefictif' in repr(getattr(b, n)) for n in dir(b) if n.isupper() "
        "and n != 'DATABASES'), hasattr(b, 'SITE_DATABASE_URL'), hasattr(b, '_site_database_url'))",
    )
    ligne1, ligne2 = sortie.splitlines()
    assert ligne1.startswith("site False -c default_transaction_read_only=on")
    assert ligne2 == "False False False"
    sortie = _settings_dans_un_processus({}, "print('site' in b.DATABASES)")
    assert sortie == "False"


def test_ca7_controles_systeme(settings):
    from integrations.site_source.checks import check_base_du_site

    settings.SITE_SOURCE = "database"
    erreurs = check_base_du_site()
    assert [e.id for e in erreurs] == ["site_source.E005"]
    assert "SITE_DATABASE_URL" in erreurs[0].msg and "SPACES_BUCKET" in erreurs[0].msg
    settings.SITE_SOURCE = "fixture"
    assert check_base_du_site() == []
    from django.conf import settings as dj_settings

    with pytest.MonkeyPatch.context() as mp:
        mp.setitem(
            dj_settings.DATABASES,
            "site",
            {"ENGINE": "django.db.backends.postgresql", "OPTIONS": {}},
        )
        assert [e.id for e in check_base_du_site()] == ["site_source.E006"]
        settings.SITE_SOURCE = "database"
        for nom in ("SPACES_ENDPOINT_URL", "SPACES_BUCKET", "SPACES_REGION"):
            setattr(settings, nom, "fictif")
        settings.SPACES_ACCESS_KEY_ID = settings.SPACES_SECRET_ACCESS_KEY = "fictif"
        # Alias déclaré : E005 ne porte plus sur la base (présence de DATABASES["site"]).
        assert [e.id for e in check_base_du_site()] == ["site_source.E006"]
    assert "site" not in dj_settings.DATABASES


# --------------------------------------------------------------------------------------
# CA8 à CA12 — DatabaseSource : méthodes, conversions, incrémental
# --------------------------------------------------------------------------------------


def test_ca8_get_source_database_branchee(base_site, django_db_blocker):
    """Avec l'alias déclaré (comme par SITE_DATABASE_URL), ``get_source("database")`` lit la
    base du site ; la garde de lecture seule est posée sur la connexion."""
    from django.db import connections

    with alias_site(base_site), django_db_blocker.unblock():
        source = get_source("database")
        assert isinstance(source, DatabaseSource)
        assert len(source.list_concours()) == 2
        assert refuser_hors_lecture in connections["site"].execute_wrappers


@pytest.mark.django_db
def test_ca9_conversions(source_base_simulee):
    s = source_base_simulee
    postes = {p.intitule: p for p in s.list_postes()}
    ingenieur = postes["Ingénieur réseaux d'eau (Tanger Fictive)"]
    assert ingenieur.description == "Poste fictif d'ingénieur."  # HTML retiré
    assert ingenieur.missions == "- Piloter les études\n- Suivre les travaux"
    assert ingenieur.autres_criteres.startswith("Diplôme d'ingénieur")
    assert (ingenieur.fonction, ingenieur.fonction_id_site, ingenieur.secteur) == (
        "ingenieur",
        45,
        "Eau et assainissement",
    )
    assert ingenieur.heure_limite.hour == 16 and ingenieur.niveau_etudes_code_site == "Bac+5"
    assert [e.rang for e in ingenieur.etapes] == [1, 2, 3]
    assert ingenieur.types_diplome_acceptes == ["Ingénieur d'État", "Master"]
    assert not postes["Technicien électricité (fictif)"].documents_demandes
    offres = {o.source_id: o for o in s.list_offres()}
    assert offres["JO-1001"].entreprise_confidentielle and offres["JO-1001"].salaire == ""
    assert offres["JO-1002"].experience_libre == "1-2/3-5"
    publications = {p.nature: p for p in s.list_publications()}
    assert publications["resultats"].publiee and not publications["actualite"].publiee
    candidats = {c.source_id: c for c in s.list_candidats()}
    assert set(candidats) == {f"U-{i}" for i in (1, 2, 3, 4, 5, 6, 9, 10)}
    assert candidats["U-1"].email == "amina.contact@exemple.test"  # e-mail du profil
    assert candidats["U-2"].nom_complet == "FICTIF Youssef"  # jamais découpé
    candidatures = {a.source_id: a for a in s.list_candidatures()}
    assert candidatures[CA(1)].donnees_declarees["niveau_declare"] == "Bac+5"
    assert "experiences" not in candidatures[CA(1)].donnees_declarees  # formulaire simplifié
    assert candidatures[CA(3)].donnees_declarees["experiences"][0]["employeur"] == (
        "Commune Fictive"
    )
    spontanee = candidatures["CP-506"]
    assert spontanee.type == "spontanee" and spontanee.profil.pays_recherche == "Maroc"
    assert len(spontanee.donnees_declarees["experiences"]) == 2
    assert "CP-507" not in candidatures and "CP-508" not in candidatures  # hors périmètre
    pieces = {p.source_id: p for p in s.list_pieces()}
    assert pieces[f"{CA(1)}-doc"].storage_key == CLE_DOSSIER
    assert not any(k.startswith(CA(2)) for k in pieces)  # poste sans document
    cv = next(p for p in pieces.values() if p.candidature_source_id == "JA-2002")
    assert cv.content_type.endswith("wordprocessingml.document")
    assert cv.storage_key == "media/resumes/cv_nadia_fictif.docx"
    assert pieces["JA-2002-cv-" + cv.version].version == cv.version
    identifiants = s.list_identifiants()
    assert identifiants.comptes_desactives == {"U-9"}
    assert {"CP-507"} <= identifiants.profils and "CP-508" not in identifiants.profils
    assert identifiants.pieces == set(pieces)


def test_ca9_utilitaires_purs():
    assert texte_depuis_html("<p>A&nbsp;&amp; B</p><ul><li>x</li></ul>") == "A & B\n- x"
    assert texte_depuis_html(None) == ""
    maintenant = datetime(2027, 1, 31, 23, 30, tzinfo=UTC)  # 1er février 00:30 au site
    assert statut_offre(True, datetime(2027, 1, 31).date(), maintenant) == "fermee"
    assert statut_offre(True, datetime(2027, 2, 1).date(), maintenant) == "ouverte"
    assert statut_offre(False, None, maintenant) == "fermee"


@pytest.mark.django_db
def test_ca10_incremental_since(source_base_simulee):
    s = source_base_simulee
    since = datetime(2026, 11, 1, tzinfo=UTC)
    assert _ids(s.list_candidatures(since)) == {
        CA(3),
        CA(4),
        "JA-2001",
        "JA-2002",
        "JA-2003",
        "CP-506",
        "CP-510",
    }
    assert _ids(s.list_candidats(since)) == {"U-3", "U-4", "U-5", "U-6", "U-10"}
    assert {p.candidature_source_id for p in s.list_pieces(since)} == {
        CA(3),
        CA(4),
        "JA-2001",
        "JA-2002",
        "JA-2003",
        "CP-506",
        "CP-510",
    }
    # Après tout : seules les spontanées (sous-listes sans horodatage, relues en entier).
    futur = datetime(2030, 1, 1, tzinfo=UTC)
    assert _ids(s.list_candidatures(futur)) == {"CP-506", "CP-510"}
    assert _ids(s.list_candidats(futur)) == {"U-6", "U-10"}


@pytest.mark.django_db
def test_ca11_incremental_cv_remplace(db, base_site_modifiable):
    """Un CV remplacé (profil modifié) fait relire la candidature à l'offre et sa nouvelle
    version de CV, même si la candidature elle-même est ancienne."""
    simulation.executer(
        admin(),
        base_site_modifiable,
        "UPDATE condidat_candidateprofile SET resume = %s, updated_at = %s WHERE id = 504",
        ["cv/u-0a0a0a0a0a0a0a0a0a0a0a04/autre-version.pdf", "2027-01-05 10:00+00"],
    )
    with connexion_site(base_site_modifiable) as c:
        s = DatabaseSource(connexion=c, lecteur=LecteurFictif())
        since = datetime(2027, 1, 1, tzinfo=UTC)
        assert _ids(s.list_candidatures(since)) == {"JA-2001", "CP-506", "CP-510"}
        pieces = [p for p in s.list_pieces(since) if p.candidature_source_id == "JA-2001"]
        assert [p.storage_key for p in pieces] == [
            "media/cv/u-0a0a0a0a0a0a0a0a0a0a0a04/autre-version.pdf"
        ]
        assert "U-4" in _ids(s.list_candidats(since))


@pytest.mark.django_db
def test_ca12_concours_sans_etablissement(db, base_site_modifiable):
    simulation.executer(
        admin(),
        base_site_modifiable,
        "UPDATE concours_concourbundle SET etablissement_id = NULL "
        "WHERE id = 'b1000000-0000-4000-8000-000000000002'",
    )
    with connexion_site(base_site_modifiable) as c:
        s = DatabaseSource(connexion=c, lecteur=LecteurFictif())
        orgs = {o.source_id: o for o in s.list_organisations()}
        sud = next(x for x in s.list_concours() if x.intitule.endswith("Sud 2026"))
        assert orgs[sud.organisation_source_id].nom == "Établissement non renseigné"
        assert orgs[sud.organisation_source_id].type == "public"


# --------------------------------------------------------------------------------------
# CA13 à CA15 — jamais d'écriture : garde, droits, session
# --------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_ca13_ecriture_refusee_avant_la_base_et_par_la_base(base_site):
    with connexion_site(base_site) as c:
        with pytest.raises(PermissionError), c.cursor() as cursor:
            cursor.execute("UPDATE mafoa_ro.comptes SET is_active = false")
        with pytest.raises(PermissionError), c.cursor() as cursor:
            cursor.execute("DELETE FROM job_offer_jobapplication")
        # Même en contournant la garde (connexion brute), la base refuse : session en lecture
        # seule, puis droits (après SET TRANSACTION READ WRITE).
        c.ensure_connection()
        raw = c.connection
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction), raw.transaction():
            raw.execute("DELETE FROM job_offer_jobapplication")
        with pytest.raises(psycopg.errors.InsufficientPrivilege), raw.transaction():
            raw.execute("SET TRANSACTION READ WRITE")
            raw.execute("DELETE FROM job_offer_jobapplication")
        with pytest.raises(psycopg.errors.InsufficientPrivilege), raw.transaction():
            raw.execute("SET TRANSACTION READ WRITE")
            raw.execute("SELECT * FROM users_mycustomuser")  # table hors mafoa_ro
        # Jamais de transaction imbriquée : SAVEPOINT (transaction.atomic imbriqué) refusé.
        with pytest.raises(PermissionError), c.cursor() as cursor:
            cursor.execute("SAVEPOINT s1")


@pytest.mark.django_db
def test_ca14_session_non_sure_refusee(base_site):
    """Connexion d'un superutilisateur : aucune lecture (contrôle à la première requête)."""
    a = admin()
    url = f"postgres://{a['USER']}:{a['PASSWORD']}@{a.get('HOST') or 'localhost'}:{a.get('PORT') or 5432}/{base_site.nom}"
    with connexion_site(url=url) as c, pytest.raises(AccesSiteNonSur, match="trop de droits"):
        DatabaseSource(connexion=c).list_concours()


def test_ca15_router_et_alias():
    from integrations.site_source.router import SiteRouter

    assert SiteRouter().allow_migrate("site", "recruitment") is False
    assert "integrations.site_source.router.SiteRouter" in settings.DATABASE_ROUTERS


# --------------------------------------------------------------------------------------
# CA16 et CA17 — vérification des privilèges à l'ouverture de l'accès
# --------------------------------------------------------------------------------------


def _privileges(base=None, *, url=None):
    with connexion_site(base, url=url) as c:
        return verifier_privileges(connexion=c)


def _ecarts(controles) -> dict[str, str]:
    return {c.code: c.detail for c in controles if not c.ok}


@pytest.mark.django_db
def test_ca16_privileges_conformes(base_site, monkeypatch, capsys):
    controles = _privileges(base_site)
    assert _ecarts(controles) == {}
    codes = {c.code for c in controles}
    assert {
        "configuration",
        "schema_mafoa_ro",
        "session_lecture_seule",
        "role_lecture_seule",
        "attributs_role",
        "droits_creation",
        "appartenance",
        "objets_hors_mafoa_ro",
        "colonnes_hors_mafoa_ro",
        "sequences",
        "fonctions_security_definer",
        "vues_attendues",
        "colonnes_interdites",
        "cles_snapshot",
        "ecriture_temporaire_rw",
        "ecriture_mafoa_ro_rw",
        "ecriture_public_rw",
    } <= codes
    # Commande : résultat affiché et journalisé (codes seulement, acteur système).
    from integrations.site_source.management.commands import verifier_acces_site

    monkeypatch.setattr(verifier_acces_site, "verifier_privileges", lambda alias: controles)
    call_command("verifier_acces_site")
    assert "Accès à la base du site conforme" in capsys.readouterr().out
    entree = JournalAudit.objects.get(action=AuditAction.VERIFICATION_ACCES_SITE)
    assert entree.actor is None and entree.actor_repr == "système (verifier_acces_site)"
    assert entree.metadata["conforme"] is True and entree.metadata["controles_en_ecart"] == []
    assert set(entree.metadata["controles_ok"]) == codes


def _role_de_test(base, nom: str, droits: str) -> str:
    """Rôle jetable avec les droits standard du §4 (SELECT sur mafoa_ro, lecture seule par
    défaut) plus ``droits`` ; supprimé avec la base modifiable."""
    role = f"{nom}_t{os.getpid()}"
    simulation.executer(
        admin(),
        base,
        f"DROP ROLE IF EXISTS {role}; CREATE ROLE {role} LOGIN PASSWORD 'motdepassefictif0123';"
        f"ALTER ROLE {role} SET default_transaction_read_only = on;"
        f"GRANT USAGE ON SCHEMA mafoa_ro TO {role}; GRANT SELECT ON ALL TABLES IN SCHEMA "
        f"mafoa_ro TO {role};" + droits.format(role=role, base=base.nom),
    )
    return role


def _url(base, role: str) -> str:
    return f"postgres://{role}:motdepassefictif0123@{base.hote}:{base.port}/{base.nom}"


def _supprimer_role(base, role: str) -> None:
    simulation.supprimer(admin(), base.nom)
    simulation.executer_maintenance(admin(), f"DROP ROLE IF EXISTS {role}")


@pytest.mark.django_db
def test_ca17_privileges_trop_larges_refuses(base_site_modifiable, monkeypatch):
    """Rôle qui peut écrire (droit INSERT, pas de lecture seule par défaut, TEMPORARY) : la
    commande échoue, liste les écarts et journalise leurs codes."""
    base = base_site_modifiable
    role = _role_de_test(
        base,
        "mafoa_ecriture",
        "ALTER ROLE {role} RESET default_transaction_read_only;"
        "GRANT INSERT ON job_offer_jobapplication TO {role};"
        'GRANT TEMPORARY ON DATABASE "{base}" TO {role};',
    )
    try:
        with connexion_site(url=_url(base, role)) as c:
            controles = verifier_privileges(connexion=c)
        ecarts = _ecarts(controles)
        assert {"role_lecture_seule", "droits_creation", "objets_hors_mafoa_ro"} <= set(ecarts)
        assert "ecriture_temporaire_rw" in ecarts
        from integrations.site_source.management.commands import verifier_acces_site

        monkeypatch.setattr(verifier_acces_site, "verifier_privileges", lambda alias: controles)
        with pytest.raises(CommandError, match="écart"):
            call_command("verifier_acces_site")
        entree = JournalAudit.objects.get(action=AuditAction.VERIFICATION_ACCES_SITE)
        assert entree.metadata["conforme"] is False
        assert set(entree.metadata["controles_en_ecart"]) == set(ecarts)
        assert "job_offer_jobapplication" not in str(entree.metadata)  # codes, jamais le détail
    finally:
        _supprimer_role(base, role)


@pytest.mark.django_db
def test_ca17_droit_sur_une_seule_colonne_sequence_et_security_definer(base_site_modifiable):
    """Droits invisibles pour has_table_privilege : une colonne seule, une séquence, une
    fonction SECURITY DEFINER exécutable (par PUBLIC, par défaut) hors des schémas système."""
    base = base_site_modifiable
    role = _role_de_test(
        base,
        "mafoa_colonne",
        "GRANT UPDATE (is_active) ON users_mycustomuser TO {role};"
        "CREATE SEQUENCE public.mafoa_verif_seq; GRANT USAGE ON SEQUENCE public.mafoa_verif_seq "
        "TO {role};"
        "CREATE FUNCTION public.mafoa_verif_definer() RETURNS int LANGUAGE sql "
        "SECURITY DEFINER AS 'SELECT 1';",
    )
    try:
        ecarts = _ecarts(_privileges(url=_url(base, role)))
        assert set(ecarts) == {"colonnes_hors_mafoa_ro", "sequences", "fonctions_security_definer"}
        assert ecarts["colonnes_hors_mafoa_ro"] == "public.users_mycustomuser (UPDATE)"
        assert ecarts["sequences"] == "public.mafoa_verif_seq (USAGE)"
        assert ecarts["fonctions_security_definer"] == "public.mafoa_verif_definer"
    finally:
        _supprimer_role(base, role)


@pytest.mark.django_db
def test_ca17_cle_de_snapshot_hors_liste_blanche(base_site_modifiable):
    """Une vue qui laisserait passer le snapshot brut (identité, CIN…) est un écart, même si
    ses colonnes sont celles attendues ; sous-listes comprises."""
    base = base_site_modifiable
    simulation.executer(
        admin(),
        base,
        "UPDATE job_offer_jobapplication SET profile_snapshot = jsonb_build_object("
        "'education_level', 'Bac+5', 'cin', 'ZZ999999', 'educations', "
        "jsonb_build_array(jsonb_build_object('degree', 'Master', 'mention', 'Bien'))) "
        "WHERE id = 2001;"
        "CREATE OR REPLACE VIEW mafoa_ro.candidatures_offres AS "
        "SELECT id, user_id, job_offer_id, applied_at, profile_snapshot "
        "FROM job_offer_jobapplication;",
    )
    ecarts = _ecarts(_privileges(base))
    assert set(ecarts) == {"cles_snapshot"}
    cites = set(ecarts["cles_snapshot"].split(", "))
    # Snapshot modifié (CIN, clé de sous-liste) et snapshots bruts des autres lignes (identité).
    assert {
        "candidatures_offres: cin",
        "candidatures_offres: educations.mention",
        "candidatures_offres: full_name",
    } <= cites
    assert all(c.startswith("candidatures_offres: ") for c in cites)
    assert "ZZ999999" not in ecarts["cles_snapshot"]  # noms de clés seulement


def test_ca17_cles_hors_liste_blanche():
    assert cles_hors_liste_blanche('{"education_level": "Bac+5"}') == set()
    assert cles_hors_liste_blanche(None) == set()
    assert cles_hors_liste_blanche(
        {"email": "x", "languages": [{"language": "FR", "level": 1}, "x"], "certificates": {}}
    ) == {"email", "languages.level", "languages (élément non objet)", "certificates (non liste)"}


@pytest.mark.django_db
def test_ca17_schema_mafoa_ro_absent(base_site_modifiable):
    base = base_site_modifiable
    simulation.executer(admin(), base, "DROP SCHEMA mafoa_ro CASCADE")
    controles = _privileges(base)
    assert _ecarts(controles) == {"schema_mafoa_ro": "schéma mafoa_ro absent"}
    assert [c.code for c in controles] == ["configuration", "schema_mafoa_ro"]


@pytest.mark.django_db
def test_ca17_vue_avec_colonne_non_lue(base_site_modifiable):
    base = base_site_modifiable
    simulation.executer(
        admin(),
        base,
        "CREATE OR REPLACE VIEW mafoa_ro.comptes AS SELECT id, is_active, last_login "
        "FROM users_mycustomuser",
    )
    assert _ecarts(_privileges(base)) == {"vues_attendues": "comptes : non lues last_login"}


@pytest.mark.django_db
def test_ca17_alias_absent_et_connexion_impossible(monkeypatch):
    with pytest.raises(CommandError):
        call_command("verifier_acces_site")
    entree = JournalAudit.objects.get(action=AuditAction.VERIFICATION_ACCES_SITE)
    assert entree.metadata["controles_en_ecart"] == ["configuration"]
    # Seul l'alias « site » : jamais la base de l'application (tentatives d'écriture).
    with pytest.raises(CommandError, match="Seul l'alias « site »"):
        call_command("verifier_acces_site", "--database", "default")
    assert JournalAudit.objects.filter(action=AuditAction.VERIFICATION_ACCES_SITE).count() == 1
    from integrations.site_source.management.commands import verifier_acces_site

    def injoignable(alias):
        raise psycopg.OperationalError("connexion à site.exemple.test refusée pour lecteur")

    monkeypatch.setattr(verifier_acces_site, "verifier_privileges", injoignable)
    with pytest.raises(CommandError, match="OperationalError"):
        call_command("verifier_acces_site")
    entree = JournalAudit.objects.filter(action=AuditAction.VERIFICATION_ACCES_SITE).latest("id")
    assert entree.metadata["erreur_connexion"] == "OperationalError"
    assert "exemple.test" not in str(entree.metadata)


def test_ca17_metadonnees_conformes_a_l_inventaire():
    """Aucune clé du journal de vérification n'est une clé personnelle de l'inventaire."""
    from apps.audit.anonymisation import CLES_IP, CLES_PERSONNELLES

    cles = {"alias", "conforme", "controles_ok", "controles_en_ecart", "erreur_connexion"}
    source = (
        BASE_DIR / "integrations/site_source/management/commands/verifier_acces_site.py"
    ).read_text()
    assert all(f'"{c}"' in source for c in cles)
    assert not cles & (CLES_PERSONNELLES | CLES_IP)


# --------------------------------------------------------------------------------------
# CA18 à CA22 — lecture des pièces dans Spaces (client stubbé, aucun réseau)
# --------------------------------------------------------------------------------------

CONFIG = ConfigurationSpaces(
    endpoint_url="https://fra1.digitaloceanspaces.example.test",
    bucket="bucket-fictif",
    region="fra1",
    access_key_id="CLE-FICTIVE",
    secret_access_key="secret-fictif",
    max_bytes=1000,
    timeout=5.0,
)


def _lecteur(config=CONFIG):
    client = creer_client(config)
    return LecteurSpaces(config, client=client), Stubber(client)


def _corps(contenu: bytes) -> StreamingBody:
    return StreamingBody(io.BytesIO(contenu), len(contenu))


def _attendre_lecture(stubber, cle, contenu, *, annonce=None):
    params = {"Bucket": CONFIG.bucket, "Key": cle}
    stubber.add_response(
        "head_object", {"ContentLength": len(contenu) if annonce is None else annonce}, params
    )
    stubber.add_response("get_object", {"Body": _corps(contenu)}, params)


def test_ca18_lecture_get_object_seulement():
    lecteur, stubber = _lecteur()
    contenu = b"%PDF-1.4 dossier fictif"
    _attendre_lecture(stubber, CLE_DOSSIER, contenu)
    with stubber:
        assert lecteur.lire(CLE_DOSSIER, max_bytes=500) == contenu
        sha = hashlib.sha256(contenu).hexdigest()
        _attendre_lecture(stubber, CLE_DOSSIER, contenu)
        assert lecteur.lire(CLE_DOSSIER, sha256_attendu=sha.upper()) == contenu
        stubber.assert_no_pending_responses()
    source = (BASE_DIR / "integrations" / "site_source" / "spaces.py").read_text()
    for interdit in ("list_objects", "put_object", "delete_object", "presigned", "open("):
        assert interdit not in source, interdit


@pytest.mark.parametrize(
    "cle",
    [
        "media/profile_picture/u-abc/photo.jpg",
        "media/tmp/uploads/cv/x.pdf",
        "media/cv/../profile_picture/p.jpg",
        "media/cv//x.pdf",
        "concour_applications/x.pdf",
        "",
        None,
    ],
)
def test_ca19_prefixes_refuses_sans_appel(cle):
    lecteur, stubber = _lecteur()
    with stubber, pytest.raises(CleNonAutorisee) as exc:
        lecteur.lire(cle)
    stubber.assert_no_pending_responses()  # aucune réponse consommée, aucun appel
    assert "profile_picture" not in str(exc.value)


def test_ca20_taille_bornee():
    lecteur, stubber = _lecteur()
    cle = "media/cv/u-abc/cv.pdf"
    with stubber:
        # Taille annoncée au-delà de la borne : refus sans téléchargement.
        stubber.add_response(
            "head_object", {"ContentLength": 501}, {"Bucket": CONFIG.bucket, "Key": cle}
        )
        with pytest.raises(PieceTooLarge) as exc:
            lecteur.lire(cle, max_bytes=500)
        assert exc.value.size == 501
        # Plafond SPACES_LECTURE_MAX_BYTES (1000) appliqué sans max_bytes de l'appelant.
        stubber.add_response(
            "head_object", {"ContentLength": 1001}, {"Bucket": CONFIG.bucket, "Key": cle}
        )
        with pytest.raises(PieceTooLarge):
            lecteur.lire(cle)
        # Objet grossi entre HeadObject et GetObject : jamais plus de max_bytes + 1 octets.
        _attendre_lecture(stubber, cle, b"x" * 800, annonce=10)
        with pytest.raises(PieceTooLarge) as exc:
            lecteur.lire(cle, max_bytes=500)
        assert exc.value.size is None
        stubber.assert_no_pending_responses()


def test_ca21_empreinte_divergente():
    lecteur, stubber = _lecteur()
    contenu = b"%PDF-1.4 modifie"
    _attendre_lecture(stubber, CLE_DOSSIER, contenu)
    with stubber, pytest.raises(EmpreinteDivergente) as exc:
        lecteur.lire(CLE_DOSSIER, sha256_attendu="0" * 64)
    assert exc.value.constatee == hashlib.sha256(contenu).hexdigest()
    assert "concour_applications" not in str(exc.value)


def test_ca22_erreurs_du_stockage_sans_cle():
    lecteur, stubber = _lecteur()
    cle = "media/cv/user_ZZ100010/cv.pdf"  # ancien chemin avec CIN fictive
    params = {"Bucket": CONFIG.bucket, "Key": cle}
    with stubber:
        stubber.add_client_error("head_object", "404", http_status_code=404, expected_params=params)
        with pytest.raises(FileNotFoundError) as exc:
            lecteur.lire(cle)
        assert "ZZ100010" not in str(exc.value)
        stubber.add_client_error(
            "head_object", "AccessDenied", http_status_code=403, expected_params=params
        )
        with pytest.raises(SpacesIndisponible) as exc:
            lecteur.lire(cle)
        assert "ZZ100010" not in str(exc.value) and "AccessDenied" in str(exc.value)
        # Délai total dépassé : aucun appel.
        with pytest.raises(TimeoutError):
            lecteur.lire(cle, timeout=-1)
        stubber.assert_no_pending_responses()


def test_ca22_delai_de_lecture_du_corps():
    class CorpsLent:
        closed = False

        def read(self, n):
            raise ReadTimeoutError(endpoint_url=CONFIG.endpoint_url)

        def close(self):
            CorpsLent.closed = True

    class ClientFictif:
        def head_object(self, **kwargs):
            return {"ContentLength": 3}

        def get_object(self, **kwargs):
            return {"Body": CorpsLent()}

    with pytest.raises(TimeoutError):
        LecteurSpaces(CONFIG, client=ClientFictif()).lire(CLE_DOSSIER)
    assert CorpsLent.closed  # corps toujours fermé


def test_ca22_lecture_bornee_une_tentative_delai_restant():
    """Toute lecture (visionneuse avec ``timeout``, synchronisation sans) : chaque appel passe
    par un client à une seule tentative dont le délai de lecture est au plus le temps restant,
    le délai total étant plafonné par SPACES_TIMEOUT."""
    construits = []
    client = creer_client(CONFIG)
    stubber = Stubber(client)

    def fabrique(config, *, read_timeout, tentatives):
        construits.append((read_timeout, tentatives))
        return client

    lecteur = LecteurSpaces(CONFIG, client=client, fabrique=fabrique)
    contenu = b"%PDF-1.4"
    _attendre_lecture(stubber, CLE_DOSSIER, contenu)
    _attendre_lecture(stubber, CLE_DOSSIER, contenu)
    with stubber:
        assert lecteur.lire(CLE_DOSSIER, timeout=60) == contenu  # plafonné à 5 s
        assert [n for _d, n in construits] == [1, 1]  # head puis get, une tentative chacun
        assert all(0 < d <= CONFIG.timeout for d, _n in construits)
        assert construits[1][0] <= construits[0][0]  # temps restant décroissant
        construits.clear()
        assert lecteur.lire(CLE_DOSSIER) == contenu  # sans timeout : SPACES_TIMEOUT
        assert [n for _d, n in construits] == [1, 1]
        assert all(0 < d <= CONFIG.timeout for d, _n in construits)
    # Client réel construit pour une lecture bornée : options effectives.
    reel = creer_client(CONFIG, read_timeout=1.5, tentatives=1)
    assert reel.meta.config.read_timeout == 1.5
    assert reel.meta.config.retries["total_max_attempts"] == 1  # aucune reprise
    assert creer_client(CONFIG).meta.config.read_timeout == CONFIG.timeout
    # Fabrique par défaut : paliers de 0,5 s arrondis vers le bas, clients réutilisés.
    from integrations.site_source.spaces import DELAI_MIN, client_borne

    a = client_borne(CONFIG, read_timeout=4.93)
    assert a.meta.config.read_timeout == 4.5 and a.meta.config.retries["total_max_attempts"] == 1
    assert client_borne(CONFIG, read_timeout=4.51) is a
    assert client_borne(CONFIG, read_timeout=0.2).meta.config.read_timeout == DELAI_MIN
    assert LecteurSpaces(CONFIG)._fabrique is client_borne


def test_ca22_cles_secretes_jamais_affichees():
    texte = repr(CONFIG)
    assert "CLE-FICTIVE" not in texte and "secret-fictif" not in texte
    assert "bucket-fictif" in texte
    base = simulation.BaseSimulee("test_site_simule_x", "mafoa_lecture_tx", "a" * 32, "h", 1)
    assert "a" * 32 not in repr(base)


@pytest.mark.parametrize(
    "cle",
    [
        "media/cv/./x.pdf",
        "media/cv/u/.",
        "media/cv/x\x00.pdf",
        "media/cv/x\n.pdf",
        "media/cv/x\u200b.pdf",  # espace sans chasse (invisible)
        "media/cv/x\u202e.pdf",  # inversion de sens d'écriture (Cf)
        "media/cv/x\u2028.pdf",  # séparateur de ligne (Zl)
        "media/cv/x\u2029.pdf",  # séparateur de paragraphe (Zp)
        "media/cv/x\ue000.pdf",  # usage privé (Co)
        "media/cv/x\u0378.pdf",  # non attribué (Cn)
        "media/cv/x\ud800.pdf",  # substitution isolée (Cs)
        "media/profile_picture/e\u0301te.jpg",  # NFD, mais préfixe refusé
    ],
)
def test_ca19_cles_ambigues_refusees(cle):
    from integrations.site_source.stockage import cle_objet_autorisee

    assert not cle_objet_autorisee(cle)


def test_ca19_cles_normales_acceptees():
    from integrations.site_source.stockage import cle_objet_autorisee

    assert cle_objet_autorisee("media/cv/\u00e9t\u00e9 fictif.pdf")  # NFC, espace imprimable
    assert cle_objet_autorisee(CLE_DOSSIER)
    assert cle_objet_autorisee("media/resumes/cv.v2.docx")
    assert cle_objet_autorisee("media/cv/e\u0301te\u0301.pdf")  # NFD : contrôlée en NFC
    assert cle_objet_autorisee("media/cv/cv\u00a0fictif.pdf")  # espace insécable (Zs)
    assert cle_objet_autorisee("media/cv/cv\u202ffictif.pdf")  # espace fine insécable (Zs)


def test_ca19_cle_nfd_lue_telle_quelle():
    """La clé d'origine (NFD), inchangée, sert à HeadObject et GetObject."""
    cle = "media/cv/e\u0301te\u0301.pdf"
    lecteur, stubber = _lecteur()
    _attendre_lecture(stubber, cle, b"%PDF")  # paramètres attendus : Key == cle (NFD)
    with stubber:
        assert lecteur.lire(cle) == b"%PDF"
        stubber.assert_no_pending_responses()


def test_ca22_configuration_spaces(settings):
    for nom in ("SPACES_ENDPOINT_URL", "SPACES_BUCKET", "SPACES_ACCESS_KEY_ID"):
        setattr(settings, nom, "")
    with pytest.raises(SpacesNonConfigure, match="SPACES_BUCKET"):
        ConfigurationSpaces.depuis_settings()
    exemple = (BASE_DIR / ".env.example").read_text(encoding="utf-8")
    for nom in (
        "SITE_DATABASE_URL",
        "SPACES_ENDPOINT_URL",
        "SPACES_BUCKET",
        "SPACES_REGION",
        "SPACES_ACCESS_KEY_ID",
        "SPACES_SECRET_ACCESS_KEY",
    ):
        assert re.search(rf"^{nom}=$", exemple, re.MULTILINE), nom


@pytest.mark.django_db
def test_ca22_read_piece_passe_par_la_garde(source_base_simulee):
    lecteur = source_base_simulee.lecteur
    with pytest.raises(CleNonAutorisee):
        lire_piece(source_base_simulee, "media/profile_picture/u-x/p.jpg")
    assert lecteur.lectures == []
    assert lire_piece(source_base_simulee, CLE_DOSSIER).startswith(b"%PDF")


# --------------------------------------------------------------------------------------
# CA23 et CA24 — synchronisation de bout en bout depuis DatabaseSource
# --------------------------------------------------------------------------------------


def _contenu(cle: str) -> bytes:
    return b"%PDF-1.4\n% piece fictive\n" + hashlib.sha256(cle.encode()).hexdigest().encode()


@pytest.mark.django_db
def test_ca23_synchronisation_complete_de_bout_en_bout(base_site):
    with connexion_site(base_site) as c:
        lecteur, stubber = _lecteur(dataclasses.replace(CONFIG, max_bytes=10**8))
        source = DatabaseSource(connexion=c, lecteur=lecteur)
        pieces = source.list_pieces()
        for p in pieces:
            _attendre_lecture(stubber, p.storage_key, _contenu(p.storage_key))
        with stubber:
            report = sync_from_source(source)
            stubber.assert_no_pending_responses()
    assert report.created["Organisation"] == 4
    assert report.created["Concours"] == 2 and report.created["PosteConcours"] == 4
    assert report.created["OffreEmploi"] == 2 and report.created["Candidat"] == 8
    assert report.created["Candidature"] == 10 and report.created["Piece"] == 9
    assert report.refus_par_motif == {} and report.pieces_ignorees == []
    assert report.publications == {"importees": 1, "non_publiees": 1, "retirees": 0}
    assert report.disparitions == "appliquees"
    assert Concours.objects.count() == 2 and PosteConcours.objects.count() == 4
    assert OffreEmploi.objects.get(source_id="JO-1001").entreprise_confidentielle
    assert PublicationPoste.objects.count() == 1
    assert Organisation.objects.filter(type="prive").count() == 2
    for p in Piece.objects.all():
        assert p.sha256 == hashlib.sha256(_contenu(p.storage_key)).hexdigest()
        assert "cv_nadia" not in p.nom_fichier and "/" not in p.nom_fichier
    omar = Candidat.objects.get(source_id="U-6")
    assert omar.nom_complet == "Omar Fictif" and omar.sexe == "" and omar.region == ""
    spontanee = Candidature.objects.get(source_id="CP-506")
    assert spontanee.type == "spontanee"
    assert DetailsSpontanee.objects.filter(candidature=spontanee).exists()
    assert Candidature.objects.get(source_id=CA(1)).poste_concours.concours.formulaire_simplifie
    entree = JournalAudit.objects.filter(action=AuditAction.SYNC).latest("id")
    assert entree.metadata["source"] == "database"
    texte = str(entree.metadata)
    for interdit in ("ZZ1000", "exemple.test", "concour_applications", "cv_nadia"):
        assert interdit not in texte


@pytest.mark.django_db
def test_ca23_idempotence_et_incremental(source_base_simulee):
    sync_from_source(source_base_simulee, compute_hashes=False)
    report = sync_from_source(source_base_simulee, compute_hashes=False)
    assert report.created == {}
    since = datetime(2026, 11, 1, tzinfo=UTC)
    report = sync_from_source(source_base_simulee, compute_hashes=False, since=since)
    assert report.created == {} and report.disparitions == "incrementale"


@pytest.mark.django_db
def test_ca24_retraits_depuis_la_base(db, base_site_modifiable, settings, direction_user):
    settings.SYNC_DISPARITIONS_MAX_POURCENT = 60
    with connexion_site(base_site_modifiable) as c:
        sync_from_source(DatabaseSource(connexion=c, lecteur=LecteurFictif()), compute_hashes=False)
    simulation.executer(
        admin(),
        base_site_modifiable,
        "DELETE FROM job_offer_jobapplication WHERE id = 2003;"  # candidature supprimée
        "UPDATE users_mycustomuser SET is_active = false WHERE id = 1;"  # compte désactivé
        "DELETE FROM users_mycustomuser WHERE id = 2;"  # compte supprimé (cascade)
        "UPDATE condidat_candidateprofile SET resume = NULL WHERE id = 510;",  # CV retiré
    )
    with connexion_site(base_site_modifiable) as c:
        report = sync_from_source(
            DatabaseSource(connexion=c, lecteur=LecteurFictif()), compute_hashes=False
        )
    assert report.disparitions == "appliquees", report.disparitions_detail
    ja = Candidature.objects.get(source_id="JA-2003")
    assert ja.absente_du_site_le is not None and ja.motif_absence == "supprimee"
    assert Candidature.objects.get(source_id=CA(1)).motif_absence == "compte_desactive"
    assert Candidature.objects.get(source_id=CA(2)).motif_absence == "compte_supprime"
    assert Candidat.objects.get(source_id="U-2").compte_absent_le is not None
    assert Candidat.objects.get(source_id="U-1").compte_desactive_le is not None
    rachid = Candidature.objects.get(source_id="CP-510")
    assert rachid.motif_hors_perimetre == "cv_retire"
    assert Piece.objects.get(source_id__startswith="JA-2003-cv-").absente_du_site_le
    # Rien n'est jamais supprimé.
    assert Candidature.objects.count() == 10


def test_ca25_tache_celery_sans_detail_de_connexion(monkeypatch):
    from django.db import OperationalError

    from integrations.site_source import tasks

    def injoignable(source, **kwargs):
        raise OperationalError('connexion à "site.exemple.test" refusée pour "lecteur"')

    monkeypatch.setattr(tasks, "get_source", lambda name=None: object())
    monkeypatch.setattr(tasks, "sync_from_source", injoignable)
    with pytest.raises(tasks.SyncSiteIndisponible) as exc:
        tasks.sync_site_task()
    assert str(exc.value) == "Synchronisation du site interrompue (OperationalError)."
    assert exc.value.__cause__ is None and exc.value.__suppress_context__

    def non_sure(source, **kwargs):
        raise AccesSiteNonSur("Base du site : la session n'est pas en lecture seule.")

    monkeypatch.setattr(tasks, "sync_from_source", non_sure)
    with pytest.raises(tasks.SyncSiteIndisponible, match=r"\(AccesSiteNonSur\)"):
        tasks.sync_site_task()


@pytest.mark.django_db
def test_ca25_base_du_site_injoignable(monkeypatch):
    from integrations.site_source.management.commands import sync_site

    url = "postgres://lecteur:motdepassefictif@127.0.0.1:1/base_absente"
    with connexion_site(url=url) as c:
        monkeypatch.setattr(sync_site, "get_source", lambda nom=None: DatabaseSource(connexion=c))
        with pytest.raises(CommandError) as exc:
            call_command("sync_site", "--source", "database")
    message = str(exc.value)
    assert "OperationalError" in message
    assert "127.0.0.1" not in message and "lecteur" not in message
    assert not Concours.objects.exists()


# --------------------------------------------------------------------------------------
# CA26 et CA27 — garde SQL, contrôle de session par connexion, base simulée protégée
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT set_config('default_transaction_read_only', 'off', false)",
        "SELECT pg_terminate_backend(123)",
        "SELECT pg_cancel_backend(123)",
        "SELECT lo_import('/etc/passwd')",
        "SELECT lo_export(1, '/tmp/x')",
        "SELECT * FROM dblink('host=x', 'DELETE FROM t') AS t(x int)",
        "SELECT dblink_exec('host=x', 'DROP TABLE t')",
        "SELECT pg_advisory_lock(1)",
        "SELECT nextval('s')",
        "SELECT query_to_xml('DELETE FROM t RETURNING 1', true, false, '')",
        "SELECT table_to_xml('users_mycustomuser', true, false, '')",
        "SELECT cursor_to_xml('c', 1, true, false, '')",
        "SELECT schema_to_xmlschema('public', true, false, '')",
    ],
)
def test_ca26_garde_fonctions_interdites(sql):
    from integrations.site_source.router import requete_en_lecture

    assert not requete_en_lecture(sql)


def test_ca26_garde_lectures_admises():
    from integrations.site_source.router import requete_en_lecture

    assert requete_en_lecture("SELECT current_setting('transaction_read_only')")
    assert requete_en_lecture("SELECT id, location FROM mafoa_ro.offres")  # « lo » sans « _ »
    assert requete_en_lecture("SELECT 'lo_import' AS texte")  # dans une chaîne


@pytest.mark.django_db
def test_ca26_session_controlee_a_chaque_nouvelle_connexion(base_site, monkeypatch):
    with connexion_site(base_site) as c:
        source = DatabaseSource(connexion=c, lecteur=LecteurFictif())
        appels = []
        controler = DatabaseSource.controler_session

        def compter(self):
            appels.append(1)
            controler(self)

        monkeypatch.setattr(DatabaseSource, "controler_session", compter)
        source.list_concours()
        source.list_offres()
        assert len(appels) == 1  # même connexion : un seul contrôle
        c.close()
        source.list_concours()
        assert len(appels) == 2  # connexion rouverte : contrôlée à nouveau


@pytest.mark.parametrize(
    ("nom", "role", "message"),
    [
        ("mafoa", "mafoa_lecture_simule", "doit commencer par"),
        ("site_prod", "mafoa_lecture_simule", "doit commencer par"),
        ("mafoa_site_simule", "mafoa_lecture", "doit commencer par"),
        ("mafoa_site_simule", "postgres", "doit commencer par"),
    ],
)
def test_ca27_simuler_base_site_noms_imposes(nom, role, message):
    with pytest.raises(CommandError, match=message):
        call_command("simuler_base_site", "--nom", nom, "--role", role)
    with pytest.raises(CommandError, match=message):
        call_command("simuler_base_site", "--nom", nom, "--role", role, "--supprimer")


def test_ca27_simuler_base_site_refuse_base_declaree_et_role_courant(settings):
    from django.conf import settings as dj_settings

    with pytest.MonkeyPatch.context() as mp:
        defaut = {**dj_settings.DATABASES["default"], "NAME": "mafoa_site_simule_app"}
        mp.setitem(dj_settings.DATABASES, "default", defaut)
        with pytest.raises(CommandError, match="déclarée dans DATABASES"):
            call_command("simuler_base_site", "--nom", "mafoa_site_simule_app", "--supprimer")
        defaut = {**dj_settings.DATABASES["default"], "USER": "mafoa_lecture_simule_x"}
        mp.setitem(dj_settings.DATABASES, "default", defaut)
        with pytest.raises(CommandError, match="rôle de connexion courant"):
            call_command("simuler_base_site", "--role", "mafoa_lecture_simule_x", "--supprimer")
    # Les fonctions de la simulation imposent aussi les préfixes (tests, scripts).
    with pytest.raises(ValueError, match="doit commencer par"):
        simulation.supprimer(admin(), "mafoa")
    with pytest.raises(ValueError, match="doit commencer par"):
        simulation.supprimer(admin(), "test_site_simule_x", role="mafoa")


def test_ca27_simuler_base_site_refuse_en_production(settings):
    settings.MAFOA_PRODUCTION = True
    with pytest.raises(CommandError, match="production"):
        call_command("simuler_base_site")


# --------------------------------------------------------------------------------------
# CA28 — rattrapage KAN-28 avec SITE_SOURCE=database (base simulée)
# --------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_ca28_rattrapage_incremental_puis_complet(base_site_modifiable, settings, monkeypatch):
    """``executer_synchronisation`` (KAN-28) sur ``DatabaseSource`` : première exécution
    complète, puis incrémentale depuis la dernière réussite (nouvelle candidature importée,
    aucune marque), puis complète quotidienne (retrait marqué)."""
    from integrations.site_source import base as base_source
    from integrations.site_source.models import ExecutionSynchronisation as Exe
    from integrations.site_source.rattrapage import executer_synchronisation

    settings.SITE_SOURCE = "database"
    settings.SYNC_DISPARITIONS_MAX_POURCENT = 60
    with connexion_site(base_site_modifiable) as c:
        source = DatabaseSource(connexion=c, lecteur=LecteurFictif())
        monkeypatch.setattr(base_source, "get_source", lambda name=None: source)

        premiere = executer_synchronisation(Exe.Declencheur.RATTRAPAGE)
        assert (premiere.statut, premiere.mode, premiere.source) == (
            "reussie",
            "complete",
            "database",
        )
        assert premiere.compteurs["crees"]["Candidature"] == 10

        simulation.executer(
            admin(),
            base_site_modifiable,
            "INSERT INTO job_offer_jobapplication (id, user_id, job_offer_id, applied_at, "
            "profile_snapshot) VALUES (2004, 4, 1002, now(), NULL);"
            "DELETE FROM job_offer_jobapplication WHERE id = 2003;",
        )
        incrementale = executer_synchronisation(Exe.Declencheur.RATTRAPAGE)
        assert (incrementale.statut, incrementale.mode) == ("reussie", "incrementale")
        assert incrementale.depuis == premiere.debut - timedelta(
            seconds=settings.SITE_SYNC_MARGE_SECONDES
        )
        assert Candidature.objects.filter(source_id="JA-2004").exists()
        # Incrémentale : aucun retrait constaté.
        assert Candidature.objects.get(source_id="JA-2003").absente_du_site_le is None

        complete = executer_synchronisation(Exe.Declencheur.QUOTIDIENNE, complete=True)
        assert (complete.statut, complete.mode) == ("reussie", "complete")
        assert Candidature.objects.get(source_id="JA-2003").motif_absence == "supprimee"
    entree = JournalAudit.objects.filter(action=AuditAction.SYNC).latest("id")
    assert entree.metadata["declencheur"] == "quotidienne"


@pytest.mark.django_db
def test_ca28_rattrapage_base_injoignable_trace_le_type_seul(settings, monkeypatch):
    from integrations.site_source import base as base_source
    from integrations.site_source.models import ExecutionSynchronisation as Exe
    from integrations.site_source.rattrapage import executer_synchronisation

    settings.SITE_SOURCE = "database"
    url = "postgres://lecteur:motdepassefictif@127.0.0.1:1/base_absente"
    with connexion_site(url=url) as c:
        monkeypatch.setattr(
            base_source, "get_source", lambda name=None: DatabaseSource(connexion=c)
        )
        exe = executer_synchronisation(Exe.Declencheur.RATTRAPAGE)
    assert (exe.statut, exe.erreur) == ("echec", "OperationalError")
    # Sans alias « site » (SITE_DATABASE_URL vide) : échec tracé, sans détail.
    monkeypatch.undo()
    settings.SITE_SOURCE = "database"
    exe = executer_synchronisation(Exe.Declencheur.RATTRAPAGE)
    assert (exe.statut, exe.erreur) == ("echec", "ImproperlyConfigured")


@pytest.mark.django_db
def test_ca28_sync_site_incremental_depuis_le_rattrapage(source_base_simulee, monkeypatch, capsys):
    from django.utils import timezone

    from integrations.site_source.management.commands import sync_site
    from integrations.site_source.models import ExecutionSynchronisation as Exe

    monkeypatch.setattr(sync_site, "get_source", lambda nom=None: source_base_simulee)
    with pytest.raises(CommandError, match="complète"):
        call_command("sync_site", "--incremental", "--forcer-disparitions", "--acteur", "x@y.z")
    # Aucune synchronisation automatique réussie : complète.
    call_command("sync_site", "--incremental")
    assert "synchronisation complète" in capsys.readouterr().out
    entree = JournalAudit.objects.filter(action=AuditAction.SYNC).latest("id")
    assert entree.metadata["disparitions"] != "incrementale"
    debut = timezone.now() - timedelta(hours=1)
    Exe.objects.create(
        declencheur=Exe.Declencheur.RATTRAPAGE,
        mode=Exe.Mode.COMPLETE,
        source="database",
        debut=debut,
        fin=debut,
        statut=Exe.Statut.REUSSIE,
    )
    call_command("sync_site", "--incremental")
    assert "Incrémentale depuis" in capsys.readouterr().out
    entree = JournalAudit.objects.filter(action=AuditAction.SYNC).latest("id")
    assert entree.metadata["disparitions"] == "incrementale"
    assert entree.metadata["declencheur"] == "manuel"


# --------------------------------------------------------------------------------------
# Contre-relecture : vues non lues, security_barrier, SECURITY DEFINER dans mafoa_ro,
# pièces à clé refusée
# --------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_ca17_vue_non_lue_dans_mafoa_ro(base_site_modifiable):
    role = base_site_modifiable.role
    creation = (
        "CREATE VIEW mafoa_ro.comptes_complets AS SELECT id, is_active FROM users_mycustomuser;"
    )
    droit = f"GRANT SELECT ON mafoa_ro.comptes_complets TO {role}"  # noqa: S608 — rôle de test
    simulation.executer(admin(), base_site_modifiable, creation + droit)
    assert _ecarts(_privileges(base_site_modifiable)) == {
        "vues_attendues": "comptes_complets (vue non lue)"
    }


@pytest.mark.django_db
def test_ca17_security_barrier_exige(base_site_modifiable):
    simulation.executer(
        admin(),
        base_site_modifiable,
        "ALTER VIEW mafoa_ro.profils RESET (security_barrier);"
        "ALTER VIEW mafoa_ro.identifiants_pieces SET (security_barrier = false);",
    )
    assert _ecarts(_privileges(base_site_modifiable)) == {
        "security_barrier": "identifiants_pieces, profils"
    }


@pytest.mark.django_db
def test_ca17_security_definer_dans_mafoa_ro(base_site_modifiable):
    """mafoa_ro n'est pas exclu : une fonction SECURITY DEFINER y est aussi un écart (les
    fonctions du §4 ne le sont pas, la simulation reste conforme : CA16)."""
    simulation.executer(
        admin(),
        base_site_modifiable,
        "CREATE FUNCTION mafoa_ro.mafoa_verif_definer() RETURNS int LANGUAGE sql "
        "SECURITY DEFINER AS 'SELECT 1'",
    )
    assert _ecarts(_privileges(base_site_modifiable)) == {
        "fonctions_security_definer": "mafoa_ro.mafoa_verif_definer"
    }


@pytest.mark.django_db
def test_ca23_piece_a_cle_refusee_signalee(base_site_modifiable):
    """Clé refusée (préfixe hors liste blanche) : pièce non importée, comptée à part, anomalie
    sur la candidature ; clé jamais journalisée. Clé NFD : importée, lue telle quelle."""
    from apps.evaluation.models import Anomalie

    simulation.executer(
        admin(),
        base_site_modifiable,
        "UPDATE condidat_candidateprofile SET resume = 'profile_picture/u-fictif/photo.jpg' "
        "WHERE id = 504;"
        "UPDATE condidat_candidateprofile SET resume = 'cv/u-fictif/e\u0301te\u0301.pdf' "
        "WHERE id = 505;",
    )
    with connexion_site(base_site_modifiable) as c:
        lecteur = LecteurFictif()
        source = DatabaseSource(connexion=c, lecteur=lecteur)
        report = sync_from_source(source)
        assert [p.split("-cv-")[0] for p in report.pieces_cle_refusee] == ["JA-2001"]
        assert report.pieces_ignorees == []
        assert not Piece.objects.filter(candidature__source_id="JA-2001").exists()
        anomalie = Anomalie.objects.get(candidature__source_id="JA-2001")
        assert anomalie.type == "piece_emplacement_non_autorise"
        assert anomalie.gravite == "moyenne" and anomalie.cle.startswith("piece_cle_refusee:")
        for texte in (anomalie.description, anomalie.cle, str(anomalie.details)):
            assert "profile_picture" not in texte and "JA-2001" not in texte
        nfd = "media/cv/u-fictif/e\u0301te\u0301.pdf"
        assert nfd in lecteur.lectures  # clé d'origine, non normalisée
        assert Piece.objects.get(candidature__source_id="JA-2002").storage_key == nfd
        # Seconde synchronisation : pas de nouvelle anomalie.
        sync_from_source(source)
        assert Anomalie.objects.filter(candidature__source_id="JA-2001").count() == 1
    entree = JournalAudit.objects.filter(action=AuditAction.SYNC).latest("id")
    assert entree.metadata["pieces_cle_refusee"] == 1
    for e in JournalAudit.objects.all():
        assert "profile_picture" not in str(e.metadata) + str(e.after) + e.object_repr
