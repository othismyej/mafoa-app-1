"""KAN-28 — webhooks signés du site et synchronisation de rattrapage.

Spec : docs/specs/KAN-28-webhooks-rattrapage.md. Aucune donnée réelle ; aucune synchronisation
lourde dans la requête ; Celery en mode immédiat ou simulé.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from datetime import timedelta
from io import StringIO
from unittest import mock

import pytest
from django.conf import settings as django_settings
from django.core.cache import cache
from django.core.management import call_command
from django.db import connections
from django.utils import timezone

from apps.audit.models import AuditAction, JournalAudit
from apps.conformite import verrous
from integrations.site_source import checks, rattrapage, tasks, webhooks
from integrations.site_source.models import ExecutionSynchronisation, WebhookRecu

Exe = ExecutionSynchronisation
URL = "/integrations/webhooks/site/"
SECRET = "test-only-webhook-secret-not-secret-0000000"
ANCIEN = "test-only-previous-webhook-secret-not-secret-00"
#: Valeurs fictives qui ne doivent jamais apparaître dans un journal.
OBJET_ID = "CA-0b9c3c1e-1d2f-4a5b-8c7d-6e5f4a3b2c1d"
EMAIL_FICTIF = "candidat.fictif@example.com"


@pytest.fixture(autouse=True)
def _webhooks(settings):
    settings.SITE_WEBHOOK_SECRET = SECRET
    settings.SITE_WEBHOOK_SECRET_PRECEDENT = ""
    settings.SITE_WEBHOOK_LIMITE_PAR_MINUTE = 1000
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def file_celery():
    with mock.patch.object(tasks.sync_webhook_task, "apply_async") as apply_async:
        yield apply_async


def corps(type_="candidature.created", **extra) -> dict:
    data = {"event_id": str(uuid.uuid4()), "type": type_, "object_id": OBJET_ID}
    data.update(extra)
    return data


def envoyer(
    client,
    data,
    *,
    secret=SECRET,
    horodatage=None,
    signature=None,
    content_type="application/json",
    sans_signature=False,
):
    brut = data if isinstance(data, bytes) else json.dumps(data).encode()
    ts = str(int(time.time()) if horodatage is None else horodatage)
    en_tetes = {}
    if not sans_signature:
        en_tetes["HTTP_X_MAFOA_TIMESTAMP"] = ts
        en_tetes["HTTP_X_MAFOA_SIGNATURE"] = signature or f"v1={webhooks.signer(secret, ts, brut)}"
    return client.generic("POST", URL, brut, content_type=content_type, **en_tetes)


def motifs():
    return list(WebhookRecu.objects.order_by("id").values_list("statut", "motif"))


# --------------------------------------------------------------------------------------
# Endpoint
# --------------------------------------------------------------------------------------


@pytest.mark.django_db
def test_ca1_webhook_valide_accepte_et_tache_enfilee_apres_validation(
    client, file_celery, django_capture_on_commit_callbacks, settings
):
    settings.SITE_WEBHOOK_DELAI_SECONDES = 7
    data = corps()
    with django_capture_on_commit_callbacks(execute=True) as rappels:
        r = envoyer(client, data)
    assert r.status_code == 202
    assert r.json() == {"statut": "accepte"}
    assert len(rappels) == 1
    file_celery.assert_called_once_with(countdown=7)
    recu = WebhookRecu.objects.get()
    assert (recu.statut, recu.motif, recu.type_evenement) == ("accepte", "", data["type"])
    assert str(recu.evenement_id) == data["event_id"]
    assert recu.secret_utilise == "courant" and recu.tache_enfilee


@pytest.mark.django_db
def test_ca1_aucune_session_ni_csrf_requis(file_celery):
    from django.test import Client

    r = envoyer(Client(enforce_csrf_checks=True), corps())
    assert r.status_code == 202  # ni redirection vers la connexion, ni refus CSRF


@pytest.mark.django_db
def test_ca1_aucun_traitement_lourd_dans_la_requete(client, file_celery):
    with mock.patch("integrations.site_source.sync.sync_from_source") as sync:
        assert envoyer(client, corps()).status_code == 202
    sync.assert_not_called()


@pytest.mark.django_db
def test_ca2_signature_invalide(client, file_celery):
    r = envoyer(client, corps(), secret="autre-secret-de-test-pas-le-bon-0000000000")
    assert r.status_code == 401
    assert r.json() == {"statut": "refuse"}
    assert motifs() == [("refuse", "signature_invalide")]
    file_celery.assert_not_called()


@pytest.mark.django_db
def test_ca2_corps_modifie_apres_signature(client, file_celery):
    brut = json.dumps(corps()).encode()
    ts = str(int(time.time()))
    sig = webhooks.signer(SECRET, ts, brut)
    r = envoyer(client, brut.replace(b"created", b"updated"), signature=f"v1={sig}", horodatage=ts)
    assert r.status_code == 401
    assert motifs() == [("refuse", "signature_invalide")]


@pytest.mark.django_db
@pytest.mark.parametrize("signature", ["sha256=abc", "v1=" + "0" * 64, "v1=", "n'importe quoi"])
def test_ca2_signature_mal_formee(client, file_celery, signature):
    assert envoyer(client, corps(), signature=signature).status_code == 401
    assert motifs() == [("refuse", "signature_invalide")]


@pytest.mark.django_db
def test_ca2_signature_absente(client, file_celery):
    r = envoyer(client, corps(), sans_signature=True)
    assert r.status_code == 401
    assert motifs() == [("refuse", "signature_absente")]
    file_celery.assert_not_called()


@pytest.mark.django_db
def test_ca2_reponses_identiques_quel_que_soit_le_defaut(client, file_celery):
    """Aucun détail exploitable : même code et même corps pour tout défaut d'authentification."""
    reponses = [
        envoyer(client, corps(), sans_signature=True),
        envoyer(client, corps(), signature="v1=" + "a" * 64),
        envoyer(client, corps(), horodatage=int(time.time()) - 3600),
        envoyer(client, corps(), horodatage="abc"),
    ]
    assert {(r.status_code, r.content) for r in reponses} == {(401, b'{"statut": "refuse"}')}


@pytest.mark.django_db
@pytest.mark.parametrize("decalage", [-301, 301, -86400])
def test_ca3_horodatage_hors_fenetre(client, file_celery, decalage):
    r = envoyer(client, corps(), horodatage=int(time.time()) + decalage)
    assert r.status_code == 401
    assert motifs() == [("refuse", "horodatage_hors_fenetre")]
    file_celery.assert_not_called()


@pytest.mark.django_db
@pytest.mark.parametrize("decalage", [-290, 0, 290])
def test_ca3_horodatage_dans_la_fenetre(client, file_celery, decalage):
    assert envoyer(client, corps(), horodatage=int(time.time()) + decalage).status_code == 202


@pytest.mark.django_db
def test_ca3_horodatage_illisible(client, file_celery):
    assert envoyer(client, corps(), horodatage="2026-12-29T10:00:00").status_code == 401
    assert motifs() == [("refuse", "horodatage_invalide")]


@pytest.mark.django_db
def test_ca4_rejeu_refuse_sans_nouvelle_synchronisation(
    client, file_celery, django_capture_on_commit_callbacks
):
    data = corps()
    with django_capture_on_commit_callbacks(execute=True):
        assert envoyer(client, data).status_code == 202
    cache.clear()  # même sans la marque de regroupement, le rejeu ne relance rien
    with django_capture_on_commit_callbacks(execute=True):
        r = envoyer(client, data)
    assert r.status_code == 200  # le site cesse de renvoyer l'événement
    assert motifs() == [("accepte", ""), ("refuse", "rejeu")]
    assert file_celery.call_count == 1


@pytest.mark.django_db
def test_ca4_rejeu_par_un_autre_horodatage_signe(client, file_celery):
    data = corps()
    assert envoyer(client, data).status_code == 202
    assert envoyer(client, data, horodatage=int(time.time()) - 60).status_code == 200
    assert WebhookRecu.objects.filter(statut="accepte").count() == 1


@pytest.mark.django_db
def test_ca5_corps_trop_gros(client, file_celery, settings):
    settings.SITE_WEBHOOK_MAX_OCTETS = 256
    r = envoyer(client, corps(object_id="CA-" + "a" * 60, type_="ping") | {"x": "y" * 400})
    assert r.status_code == 413
    assert motifs() == [("refuse", "taille")]


@pytest.mark.django_db
def test_ca5_taille_absente_refusee(rf, file_celery):
    brut = json.dumps(corps()).encode()
    requete = rf.generic("POST", URL, brut, content_type="application/json")
    del requete.META["CONTENT_LENGTH"]
    assert webhooks.recevoir_webhook_site(requete).status_code == 411


@pytest.mark.django_db
@pytest.mark.parametrize(
    "content_type", ["text/plain", "application/x-www-form-urlencoded", "multipart/form-data"]
)
def test_ca6_mauvais_type_de_contenu(client, file_celery, content_type):
    r = envoyer(client, corps(), content_type=content_type)
    assert r.status_code == 415
    assert motifs() == [("refuse", "type_contenu")]


@pytest.mark.django_db
@pytest.mark.parametrize("methode", ["GET", "PUT", "DELETE", "PATCH"])
def test_ca6_seul_post(client, file_celery, methode):
    r = client.generic(methode, URL)
    assert r.status_code == 405
    assert r["Allow"] == "POST"


@pytest.mark.django_db
@pytest.mark.parametrize("methode", ["GET", "POST"])
def test_ca7_secret_absent_endpoint_desactive(client, file_celery, settings, methode):
    settings.SITE_WEBHOOK_SECRET = ""
    r = envoyer(client, corps()) if methode == "POST" else client.get(URL)
    assert r.status_code == 404
    assert not WebhookRecu.objects.exists()


@pytest.mark.django_db
def test_ca8_rotation_secret_precedent_accepte(client, file_celery, settings, caplog):
    settings.SITE_WEBHOOK_SECRET_PRECEDENT = ANCIEN
    with caplog.at_level(logging.WARNING, logger="mafoa.site_source.webhooks"):
        assert envoyer(client, corps(), secret=ANCIEN).status_code == 202
    assert envoyer(client, corps(), secret=SECRET).status_code == 202
    assert list(WebhookRecu.objects.order_by("id").values_list("secret_utilise", flat=True)) == [
        "precedent",
        "courant",
    ]
    assert "secret précédent" in caplog.text


@pytest.mark.django_db
def test_ca8_ancien_secret_refuse_apres_rotation(client, file_celery):
    assert envoyer(client, corps(), secret=ANCIEN).status_code == 401


@pytest.mark.django_db
def test_ca8_plusieurs_signatures_dans_l_en_tete(client, file_celery):
    brut = json.dumps(corps()).encode()
    ts = str(int(time.time()))
    en_tete = f"v1={webhooks.signer(ANCIEN, ts, brut)}, v1={webhooks.signer(SECRET, ts, brut)}"
    assert envoyer(client, brut, horodatage=ts, signature=en_tete).status_code == 202


@pytest.mark.django_db
@pytest.mark.parametrize(
    "data",
    [
        corps(email=EMAIL_FICTIF),  # clé hors contrat (donnée personnelle) : refusée
        corps(nom="Candidat Fictif"),
        corps(type_="candidature.supprimee"),
        corps(event_id="pas-un-uuid"),
        corps(object_id=EMAIL_FICTIF),
        corps(object_id=123),
        {"type": "ping"},
        ["liste"],
    ],
)
def test_ca9_corps_strict_identifiants_seulement(client, file_celery, data):
    r = envoyer(client, data)
    assert r.status_code == 400
    assert motifs() == [("refuse", "corps_invalide")]
    file_celery.assert_not_called()


@pytest.mark.django_db
def test_ca9_corps_non_json(client, file_celery):
    assert envoyer(client, b"{pas du json").status_code == 400


@pytest.mark.django_db
def test_ca9_ping_accepte_sans_synchronisation(
    client, file_celery, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        r = envoyer(client, {"event_id": str(uuid.uuid4()), "type": "ping"})
    assert r.status_code == 202
    file_celery.assert_not_called()
    assert WebhookRecu.objects.get().tache_enfilee is False


@pytest.mark.django_db
def test_ca10_limitation_de_debit(client, file_celery, settings):
    settings.SITE_WEBHOOK_LIMITE_PAR_MINUTE = 3
    codes = [envoyer(client, corps(), sans_signature=True).status_code for _ in range(5)]
    assert codes == [401, 401, 401, 429, 429]
    # Les requêtes au-delà de la limite ne remplissent pas le journal technique.
    assert WebhookRecu.objects.count() == 3


@pytest.mark.django_db
def test_ca11_webhooks_rapproches_regroupes(
    client, file_celery, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        for _ in range(3):
            assert envoyer(client, corps()).status_code == 202
    assert file_celery.call_count == 1
    assert list(WebhookRecu.objects.order_by("id").values_list("tache_enfilee", flat=True)) == [
        True,
        False,
        False,
    ]


@pytest.mark.django_db
def test_ca11_nouvelle_tache_apres_demarrage_de_la_precedente(
    client, file_celery, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        envoyer(client, corps())
    with mock.patch.object(rattrapage, "executer_synchronisation") as executer:
        executer.return_value = Exe(statut=Exe.Statut.REUSSIE, mode="incrementale")
        with mock.patch.object(tasks, "executer_synchronisation", executer):
            tasks.sync_webhook_task.apply()  # retire la marque « en attente »
    with django_capture_on_commit_callbacks(execute=True):
        envoyer(client, corps())
    assert file_celery.call_count == 2


@pytest.mark.django_db
def test_ca12_aucune_donnee_personnelle_journalisee(
    client, file_celery, caplog, django_capture_on_commit_callbacks
):
    with caplog.at_level(logging.DEBUG), django_capture_on_commit_callbacks(execute=True):
        envoyer(client, corps())
        envoyer(client, corps(email=EMAIL_FICTIF))
        envoyer(client, corps(), secret="mauvais-secret-de-test-0000000000000000")
    for valeur in (OBJET_ID, EMAIL_FICTIF, SECRET):
        assert valeur not in caplog.text
        for ligne in WebhookRecu.objects.values():
            assert valeur not in json.dumps(ligne, default=str)
        for entree in JournalAudit.objects.values():
            assert valeur not in json.dumps(entree, default=str)
    champs = {f.name for f in WebhookRecu._meta.get_fields()}
    assert not champs & {"ip", "ip_address", "object_id", "objet_id", "corps", "body"}


def test_ca12_verification_signature_a_temps_constant():
    with (
        mock.patch.object(webhooks.hmac, "compare_digest", return_value=False) as comparer,
        mock.patch.object(django_settings, "SITE_WEBHOOK_SECRET", SECRET),
    ):
        assert webhooks.verifier_signature("v1=" + "a" * 64, "1", b"{}") is None
    comparer.assert_called()


# --------------------------------------------------------------------------------------
# Exécutions : rattrapage, quotidienne, verrou
# --------------------------------------------------------------------------------------


def _rapport():
    return mock.Mock(created={"Candidature": 2}, updated={"Piece": 1})


@pytest.fixture
def sync_simulee():
    with mock.patch("integrations.site_source.sync.sync_from_source") as sync:
        sync.return_value = _rapport()
        yield sync


@pytest.mark.django_db
def test_ca13_premier_rattrapage_complet_puis_incremental(settings, sync_simulee):
    settings.SITE_SYNC_RATTRAPAGE = True
    settings.SITE_SYNC_MARGE_SECONDES = 120
    premier = tasks.rattrapage_task.apply().get()
    assert premier["statut"] == "reussie" and premier["mode"] == "complete"
    assert sync_simulee.call_args.kwargs["since"] is None
    exe1 = Exe.objects.get(pk=premier["id"])
    assert exe1.compteurs == {"crees": {"Candidature": 2}, "mis_a_jour": {"Piece": 1}}

    second = tasks.rattrapage_task.apply().get()
    assert second["mode"] == "incrementale"
    assert sync_simulee.call_args.kwargs["since"] == exe1.debut - timedelta(seconds=120)
    assert sync_simulee.call_args.kwargs["declencheur"] == "rattrapage"


@pytest.mark.django_db
def test_ca13_since_ignore_les_echecs(settings, sync_simulee):
    settings.SITE_SYNC_RATTRAPAGE = True
    settings.SITE_SYNC_MARGE_SECONDES = 0
    reussie = rattrapage.executer_synchronisation("rattrapage")
    sync_simulee.side_effect = RuntimeError("détail interne")
    rattrapage.executer_synchronisation("rattrapage")
    sync_simulee.side_effect = None
    rattrapage.executer_synchronisation("rattrapage")
    assert sync_simulee.call_args.kwargs["since"] == reussie.debut


@pytest.mark.django_db
def test_ca14_quotidienne_toujours_complete(settings, sync_simulee):
    settings.SITE_SYNC_RATTRAPAGE = True
    rattrapage.executer_synchronisation("rattrapage")
    resultat = tasks.sync_complete_quotidienne_task.apply().get()
    assert resultat["mode"] == "complete"
    assert sync_simulee.call_args.kwargs["since"] is None
    assert sync_simulee.call_args.kwargs["declencheur"] == "quotidienne"


@pytest.mark.django_db
def test_ca15_desactive_aucune_synchronisation_ni_trace(settings, sync_simulee):
    settings.SITE_SYNC_RATTRAPAGE = False
    assert tasks.rattrapage_task.apply().get()["statut"] == "desactivee"
    assert tasks.sync_complete_quotidienne_task.apply().get() == {"statut": "desactivee"}
    sync_simulee.assert_not_called()
    assert not Exe.objects.exists()


def test_ca15_desactive_par_defaut_avec_la_source_fictive():
    import os
    import subprocess
    import sys

    code = (
        "import django, os; django.setup(); from django.conf import settings; "
        "print(settings.SITE_SYNC_RATTRAPAGE)"
    )
    resultats = {}
    for source, valeur in (("fixture", None), ("api", None), ("api", ""), ("fixture", "true")):
        env = {
            **os.environ,
            "SITE_SOURCE": source,
            "DJANGO_SETTINGS_MODULE": "config.settings.test",
        }
        env.pop("SITE_SYNC_RATTRAPAGE", None)
        if valeur is not None:
            env["SITE_SYNC_RATTRAPAGE"] = valeur  # vide (.env.example) = non définie
        sortie = subprocess.run(  # noqa: S603 — interpréteur courant, code constant
            [sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True
        )
        resultats[(source, valeur)] = sortie.stdout.strip()
    assert resultats == {
        ("fixture", None): "False",
        ("api", None): "True",
        ("api", ""): "True",
        ("fixture", "true"): "True",
    }


def test_ca16_beat_planifie_rattrapage_et_quotidienne():
    from celery.schedules import crontab

    from config.celery import app

    planning = {e["task"]: e["schedule"] for e in django_settings.CELERY_BEAT_SCHEDULE.values()}
    rattrapage_ = planning["site_source.rattrapage"]
    assert isinstance(rattrapage_, crontab)
    assert len(rattrapage_.minute) == 4 and rattrapage_.hour == set(range(24))
    minutes = sorted(rattrapage_.minute)
    assert {b - a for a, b in zip(minutes, minutes[1:], strict=False)} == {15}
    quotidienne = planning["site_source.sync_complete_quotidienne"]
    assert len(quotidienne.hour) == 1 and len(quotidienne.minute) == 1
    # Après la purge quotidienne (KAN-22).
    purge = planning["conformite.purge_quotidienne"]
    assert (min(quotidienne.hour), min(quotidienne.minute)) > (min(purge.hour), min(purge.minute))
    app.loader.import_default_modules()
    for nom in ("site_source.rattrapage", "site_source.sync_complete_quotidienne"):
        assert nom in app.tasks
    assert "site_source.sync_webhook" in app.tasks


@pytest.fixture
def verrou_tenu_ailleurs():
    """Le verrou commun synchronisation / purge détenu par une autre session PostgreSQL."""
    autre = connections.create_connection("default")
    try:
        with autre.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_lock(%s)", [verrous.VERROU_SYNC_SUPPRESSION])
        yield
        with autre.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_unlock(%s)", [verrous.VERROU_SYNC_SUPPRESSION])
    finally:
        autre.close()


@pytest.mark.django_db
def test_ca17_verrou_occupe_synchronisation_ignoree(settings, sync_simulee, verrou_tenu_ailleurs):
    settings.SITE_SYNC_RATTRAPAGE = True
    exe = rattrapage.executer_synchronisation("rattrapage")
    assert (exe.statut, exe.erreur) == ("ignoree", "verrou_occupe")
    sync_simulee.assert_not_called()


@pytest.mark.django_db
def test_ca17_verrou_pris_sans_attendre_et_commun_avec_la_purge(sync_simulee):
    constats = []
    sync_simulee.side_effect = lambda *a, **k: (
        constats.append(verrous.verrou_detenu()) or (_rapport())
    )
    rattrapage.executer_synchronisation("webhook")
    assert constats == [True]


@pytest.mark.django_db
def test_ca17_essai_de_verrou_exige_une_transaction():
    from django.db import transaction

    with (
        pytest.raises(transaction.TransactionManagementError),
        mock.patch.object(verrous.connection, "in_atomic_block", False),
    ):
        verrous.essayer_verrouiller_sync_suppression()


@pytest.mark.django_db
def test_ca17_webhook_verrou_occupe_reessaye(settings):
    ignoree = Exe(statut=Exe.Statut.IGNOREE, mode="incrementale", erreur="verrou_occupe")
    with (
        mock.patch.object(tasks, "executer_synchronisation", return_value=ignoree) as executer,
        mock.patch.object(tasks.sync_webhook_task, "retry", side_effect=RuntimeError) as r,
        pytest.raises(RuntimeError),
    ):
        tasks.sync_webhook_task.run()
    executer.assert_called_once_with("webhook")
    r.assert_called_once_with(countdown=tasks.WEBHOOK_REESSAI_DELAI)


@pytest.mark.django_db
def test_ca17_quotidienne_verrou_occupe_reessaye(settings):
    settings.SITE_SYNC_RATTRAPAGE = True
    ignoree = Exe(statut=Exe.Statut.IGNOREE, mode="complete", erreur="verrou_occupe")
    with (
        mock.patch.object(tasks, "executer_synchronisation", return_value=ignoree),
        mock.patch.object(
            tasks.sync_complete_quotidienne_task, "retry", side_effect=RuntimeError
        ) as r,
        pytest.raises(RuntimeError),
    ):
        tasks.sync_complete_quotidienne_task.run()
    r.assert_called_once_with(countdown=tasks.QUOTIDIENNE_REESSAI_DELAI)


@pytest.mark.django_db
def test_ca17_rattrapage_verrou_occupe_pas_de_nouvel_essai(settings, verrou_tenu_ailleurs):
    settings.SITE_SYNC_RATTRAPAGE = True
    assert tasks.rattrapage_task.apply().get()["erreur"] == "verrou_occupe"


@pytest.mark.django_db
def test_ca18_echec_trace_sans_texte_d_exception(settings, sync_simulee, caplog):
    sync_simulee.side_effect = RuntimeError(f"contenu sensible {EMAIL_FICTIF}")
    with caplog.at_level(logging.DEBUG):
        exe = rattrapage.executer_synchronisation("rattrapage")
    assert (exe.statut, exe.erreur) == ("echec", "RuntimeError")
    assert exe.fin is not None
    assert EMAIL_FICTIF not in caplog.text


@pytest.mark.django_db
def test_ca18_erreur_de_synchronisation_et_source_indisponible(settings, sync_simulee):
    from integrations.site_source.sync import SyncError

    sync_simulee.side_effect = SyncError("identifiant hérité")
    assert rattrapage.executer_synchronisation("rattrapage").erreur == "erreur_synchronisation"
    # Source pas encore disponible : ses méthodes lèvent NotImplementedError.
    sync_simulee.side_effect = lambda source, **kwargs: source.list_organisations()
    settings.SITE_SOURCE = "api"
    exe = rattrapage.executer_synchronisation("rattrapage")
    assert (exe.statut, exe.erreur, exe.source) == ("echec", "source_indisponible", "api")


@pytest.mark.django_db
def test_ca18_execution_interrompue_marquee(settings):
    ancienne = Exe.objects.create(
        declencheur="rattrapage",
        mode="incrementale",
        source="fixture",
        debut=timezone.now() - timedelta(hours=2),
        statut=Exe.Statut.EN_COURS,
    )
    recente = Exe.objects.create(
        declencheur="rattrapage",
        mode="incrementale",
        source="fixture",
        debut=timezone.now(),
        statut=Exe.Statut.EN_COURS,
    )
    assert rattrapage.marquer_interrompues() == 1
    ancienne.refresh_from_db()
    recente.refresh_from_db()
    assert (ancienne.statut, ancienne.erreur) == ("echec", "interrompue")
    assert recente.statut == "en_cours"


@pytest.mark.django_db
def test_ca19_synchronisation_reelle_fictive_audit_avec_declencheur(settings):
    """Bout en bout avec la source fictive : complète, puis incrémentale ; l'audit ``sync``
    porte le mode et le déclencheur."""
    settings.SITE_SYNC_RATTRAPAGE = True
    settings.SITE_SOURCE = "fixture"
    complete = rattrapage.executer_synchronisation("quotidienne", complete=True)
    assert complete.statut == "reussie", complete.erreur
    incr = rattrapage.executer_synchronisation("webhook")
    assert (incr.statut, incr.mode) == ("reussie", "incrementale")
    entrees = JournalAudit.objects.filter(action=AuditAction.SYNC).order_by("id")
    assert [(e.metadata["mode"], e.metadata["declencheur"]) for e in entrees] == [
        ("complete", "quotidienne"),
        ("incrementale", "webhook"),
    ]


@pytest.mark.django_db
def test_ca20_purge_du_journal_technique(settings):
    settings.SITE_SYNC_JOURNAL_JOURS = 30
    vieux = timezone.now() - timedelta(days=31)
    ancien = WebhookRecu.objects.create(statut="refuse", motif="taille")
    WebhookRecu.objects.filter(pk=ancien.pk).update(recu_le=vieux)
    WebhookRecu.objects.create(statut="refuse", motif="taille")
    commun = {"declencheur": "rattrapage", "mode": "incrementale", "source": "fixture"}
    seule_reussie = Exe.objects.create(**commun, debut=vieux, statut="reussie")
    Exe.objects.create(**commun, debut=vieux - timedelta(days=1), statut="reussie")
    Exe.objects.create(**commun, debut=vieux, statut="echec")
    assert rattrapage.purger_journal_technique() == {"webhooks": 1, "executions": 2}
    assert list(Exe.objects.values_list("pk", flat=True)) == [seule_reussie.pk]


@pytest.mark.django_db
def test_ca21_commande_etat_synchronisation(settings, sync_simulee, client, file_celery):
    settings.SITE_SYNC_RATTRAPAGE = True
    rattrapage.executer_synchronisation("rattrapage")
    sync_simulee.side_effect = RuntimeError("x")
    rattrapage.executer_synchronisation("webhook")
    envoyer(client, corps())
    envoyer(client, corps(), sans_signature=True)
    sortie = StringIO()
    call_command("etat_synchronisation", stdout=sortie)
    texte = sortie.getvalue()
    assert "Rattrapage automatique : actif" in texte
    assert "Webhooks : configurés" in texte
    assert "Complète : " in texte and "(rattrapage)" in texte
    assert "Dernier webhook accepté : " in texte and "candidature.created" in texte
    assert "signature_absente : 1" in texte
    assert "RuntimeError" in texte


@pytest.mark.django_db
def test_ca21_journal_technique_en_lecture_seule_dans_l_admin(admin_user, rf):
    from django.contrib import admin

    requete = rf.get("/")
    requete.user = admin_user
    for modele in (WebhookRecu, Exe):
        model_admin = admin.site._registry[modele]
        assert not model_admin.has_add_permission(requete)
        assert not model_admin.has_change_permission(requete)
        assert not model_admin.has_delete_permission(requete)


@pytest.mark.parametrize(
    ("courant", "precedent", "ids"),
    [
        ("", "", []),
        (SECRET, "", []),
        ("court", "", ["site_source.E002"]),
        (SECRET, "court", ["site_source.E002"]),
        ("", ANCIEN, ["site_source.E003"]),
        (SECRET, SECRET, ["site_source.W001"]),
    ],
)
def test_ca22_controle_systeme_des_secrets(settings, courant, precedent, ids):
    settings.SITE_WEBHOOK_SECRET = courant
    settings.SITE_WEBHOOK_SECRET_PRECEDENT = precedent
    assert [m.id for m in checks.check_webhook_secrets()] == ids


def test_ca22_secret_facultatif_en_production():
    """Le secret n'est pas exigé par les réglages de production (endpoint alors désactivé)."""
    import os
    import subprocess
    import sys

    env = {**os.environ, "DJANGO_SETTINGS_MODULE": "config.settings.prod"}
    env.pop("SITE_WEBHOOK_SECRET", None)
    code = "import django; django.setup(); from django.conf import settings; print(repr(settings.SITE_WEBHOOK_SECRET))"
    sortie = subprocess.run(  # noqa: S603 — interpréteur courant, code constant
        [sys.executable, "-c", code], env=env, capture_output=True, text=True, check=False
    )
    assert sortie.returncode == 0, sortie.stderr[-500:]
    assert sortie.stdout.strip() == "''"
