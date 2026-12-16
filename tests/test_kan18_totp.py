"""KAN-18 — Finaliser la double authentification (TOTP).

Spec : docs/specs/KAN-18-totp.md. Comptes fictifs uniquement ; l'heure du calcul TOTP est
figée en remplaçant le module ``time`` vu par allauth (aucune attente réelle).
"""

import importlib
import json
from types import SimpleNamespace

import pytest
from allauth.mfa import app_settings as mfa_settings
from allauth.mfa.models import Authenticator
from allauth.mfa.totp.internal import auth as totp_auth
from allauth.mfa.totp.internal.auth import TOTP, format_hotp_value, generate_totp_secret, hotp_value
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured
from django.core.management import CommandError, call_command
from django.test import Client
from django.urls import reverse

from apps.accounts.models import Role
from apps.audit.models import AuditAction, JournalAudit

from .conftest import make_user

pytestmark = pytest.mark.django_db
PASSWORD = "Mot-de-passe-solide-42"
# Instant figé : 15 s après le début d'une période de 30 s.
T = 1_800_000_015
MESSAGE_HEURE = "heure de votre téléphone"


@pytest.fixture(autouse=True)
def _cache_vide():
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def heure_figee(monkeypatch):
    monkeypatch.setattr(totp_auth, "time", SimpleNamespace(time=lambda: T))
    return T


def code_totp(secret: str, decalage: int = 0) -> str:
    """Code TOTP de la période ``decalage`` (en périodes de 30 s) par rapport à ``T``."""
    return format_hotp_value(hotp_value(secret, T // 30 + decalage))


def utilisateur_avec_totp(email: str, role: str = Role.DIRECTION):
    user = make_user(email, role, mfa=False)
    secret = generate_totp_secret()
    TOTP.activate(user, secret)
    return user, secret


def connexion_mot_de_passe(client, user):
    response = client.post(reverse("account_login"), {"login": user.email, "password": PASSWORD})
    assert response.status_code == 302
    return response


def connexion(client, user, code):
    response = connexion_mot_de_passe(client, user)
    assert response.url == reverse("mfa_authenticate")
    return client.post(reverse("mfa_authenticate"), {"code": code})


def est_connecte(client) -> bool:
    return "_auth_user_id" in client.session


def deconnexion(client):
    client.post(reverse("account_logout"))
    assert not est_connecte(client)


def entrees_texte() -> str:
    """Tout le contenu du journal d'audit, pour vérifier l'absence de secret ou de code."""
    return json.dumps(
        list(
            JournalAudit.objects.values(
                "actor_repr", "object_repr", "before", "after", "metadata", "user_agent"
            )
        ),
        default=str,
    )


def activer_par_l_ecran(client, user, django_capture_on_commit_callbacks, decalage=0):
    """Connexion (sans TOTP) puis activation par la page d'activation ; renvoie (réponse, secret)."""
    connexion_mot_de_passe(client, user)
    client.get(reverse("mfa_activate_totp"))
    secret = client.session[totp_auth.SECRET_SESSION_KEY]
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(reverse("mfa_activate_totp"), {"code": code_totp(secret, decalage)})
    return response, secret


# --------------------------------------------------------------------------------------------
# CA1 — Tolérance de décalage d'horloge
# --------------------------------------------------------------------------------------------


def test_ca1_tolerance_par_defaut_une_periode(settings):
    base = importlib.import_module("config.settings.base")
    assert base.MFA_TOTP_TOLERANCE == 1
    assert settings.MFA_TOTP_TOLERANCE == 1
    assert mfa_settings.TOTP_TOLERANCE == 1
    assert mfa_settings.TOTP_PERIOD == 30


def test_ca1_tolerance_configurable_par_variable_d_environnement(monkeypatch):
    base = importlib.import_module("config.settings.base")
    try:
        monkeypatch.setenv("MFA_TOTP_TOLERANCE", "2")
        assert importlib.reload(base).MFA_TOTP_TOLERANCE == 2
        monkeypatch.setenv("MFA_TOTP_TOLERANCE", "0")
        assert importlib.reload(base).MFA_TOTP_TOLERANCE == 0
        monkeypatch.setenv("MFA_TOTP_TOLERANCE", "5")
        with pytest.raises(ImproperlyConfigured):
            importlib.reload(base)
    finally:
        monkeypatch.undo()
        importlib.reload(base)


@pytest.mark.parametrize("decalage", [-1, 0, 1])
def test_ca1_connexion_accepte_la_periode_precedente_et_suivante(client, heure_figee, decalage):
    user, secret = utilisateur_avec_totp("tolerance@example.com")
    response = connexion(client, user, code_totp(secret, decalage))
    assert response.status_code == 302
    assert est_connecte(client)


@pytest.mark.parametrize("decalage", [-2, 2])
def test_ca1_connexion_refuse_un_decalage_de_deux_periodes(client, heure_figee, decalage):
    user, secret = utilisateur_avec_totp("derive@example.com")
    response = connexion(client, user, code_totp(secret, decalage))
    assert response.status_code == 200
    assert not est_connecte(client)
    assert MESSAGE_HEURE in response.content.decode()


def test_ca1_tolerance_zero_refuse_la_periode_precedente(client, heure_figee, settings):
    settings.MFA_TOTP_TOLERANCE = 0
    user, secret = utilisateur_avec_totp("strict@example.com")
    assert connexion(client, user, code_totp(secret, -1)).status_code == 200
    assert not est_connecte(client)


def test_ca1_activation_accepte_la_periode_precedente(
    client, heure_figee, django_capture_on_commit_callbacks
):
    user = make_user("activation@example.com", Role.DIRECTION, mfa=False)
    response, _ = activer_par_l_ecran(client, user, django_capture_on_commit_callbacks, -1)
    assert response.status_code == 302
    assert Authenticator.objects.filter(user=user, type=Authenticator.Type.TOTP).exists()


def test_ca1_ca4_activation_refuse_deux_periodes_avec_message_clair(
    client, heure_figee, django_capture_on_commit_callbacks
):
    user = make_user("activation2@example.com", Role.DIRECTION, mfa=False)
    response, _ = activer_par_l_ecran(client, user, django_capture_on_commit_callbacks, 2)
    assert response.status_code == 200
    contenu = response.content.decode()
    assert MESSAGE_HEURE in contenu
    assert "réglées automatiquement" in contenu
    assert not Authenticator.objects.filter(user=user).exists()


def test_ca1_espaces_dans_le_code_ignores(client, heure_figee):
    user, secret = utilisateur_avec_totp("espaces@example.com")
    code = code_totp(secret)
    assert connexion(client, user, f"{code[:3]} {code[3:]}").status_code == 302
    assert est_connecte(client)


# --------------------------------------------------------------------------------------------
# CA2 — Rejeu refusé
# --------------------------------------------------------------------------------------------


def test_ca2_code_deja_utilise_refuse(heure_figee):
    user, secret = utilisateur_avec_totp("rejeu@example.com")
    authenticator = Authenticator.objects.get(user=user, type=Authenticator.Type.TOTP)
    code = code_totp(secret)
    assert authenticator.wrap().validate_code(code) is True
    assert authenticator.wrap().validate_code(code) is False


def test_ca2_rejeu_a_la_connexion_refuse(client, heure_figee):
    user, secret = utilisateur_avec_totp("rejeu2@example.com")
    code = code_totp(secret, -1)
    assert connexion(client, user, code).status_code == 302
    deconnexion(client)
    response = connexion(client, user, code)
    assert response.status_code == 200
    assert not est_connecte(client)
    # Un autre code de la fenêtre reste accepté.
    assert client.post(reverse("mfa_authenticate"), {"code": code_totp(secret)}).status_code == 302


def test_ca2_code_d_activation_inutilisable_pour_se_connecter(
    client, heure_figee, django_capture_on_commit_callbacks
):
    user = make_user("activation3@example.com", Role.DIRECTION, mfa=False)
    response, secret = activer_par_l_ecran(client, user, django_capture_on_commit_callbacks)
    assert response.status_code == 302
    deconnexion(client)
    assert connexion(client, user, code_totp(secret)).status_code == 200
    assert not est_connecte(client)
    assert (
        client.post(reverse("mfa_authenticate"), {"code": code_totp(secret, 1)}).status_code == 302
    )


# --------------------------------------------------------------------------------------------
# CA3 et CA4 — Parcours d'activation
# --------------------------------------------------------------------------------------------


def test_ca3_le_secret_reste_stable_quand_on_recharge_la_page(
    client, heure_figee, django_capture_on_commit_callbacks
):
    user = make_user("stable@example.com", Role.DIRECTION, mfa=False)
    connexion_mot_de_passe(client, user)
    client.get(reverse("mfa_activate_totp"))
    secret = client.session[totp_auth.SECRET_SESSION_KEY]
    # Rechargement, second onglet… : le QR code scanné reste valable.
    client.get(reverse("mfa_activate_totp"))
    client.get(reverse("dashboard"))  # redirigé vers l'activation par le middleware
    client.get(reverse("mfa_activate_totp"))
    assert client.session[totp_auth.SECRET_SESSION_KEY] == secret
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(reverse("mfa_activate_totp"), {"code": code_totp(secret)})
    assert response.status_code == 302
    assert totp_auth.SECRET_SESSION_KEY not in client.session
    assert client.get(reverse("dashboard")).status_code == 200


def test_ca4_page_d_activation_guidee_en_francais(client, user_without_mfa):
    connexion_mot_de_passe(client, user_without_mfa)
    response = client.get(reverse("mfa_activate_totp"))
    assert response.status_code == 200
    contenu = response.content.decode()
    secret = client.session[totp_auth.SECRET_SESSION_KEY]
    for attendu in (
        "Activer la double authentification",
        "Google Authenticator",
        "Microsoft Authenticator",
        "Scannez le QR code",
        "Copier la clé",
        "data:image/svg+xml;base64,",
        "codes de récupération",
        'name="csrfmiddlewaretoken"',
    ):
        assert attendu in contenu, attendu
    assert f'value="{secret}"' in contenu
    assert 'src="/static/js/copier.js"' in contenu


# --------------------------------------------------------------------------------------------
# CA5 et CA6 — Codes de récupération
# --------------------------------------------------------------------------------------------


def test_ca5_codes_de_recuperation_generes_et_affiches_apres_activation(
    client, heure_figee, django_capture_on_commit_callbacks
):
    user = make_user("codes@example.com", Role.DIRECTION, mfa=False)
    response, _ = activer_par_l_ecran(client, user, django_capture_on_commit_callbacks)
    assert response.url == reverse("mfa_view_recovery_codes")
    rc = Authenticator.objects.get(user=user, type=Authenticator.Type.RECOVERY_CODES)
    codes = rc.wrap().get_unused_codes()
    assert len(codes) == 10 and all(len(c) == 8 for c in codes)

    page = client.get(response.url)
    assert page.status_code == 200
    contenu = page.content.decode()
    assert "Conservez ces codes en lieu sûr" in contenu
    assert all(code in contenu for code in codes)
    assert reverse("mfa_download_recovery_codes") in contenu
    assert "Imprimer" in contenu

    fichier = client.get(reverse("mfa_download_recovery_codes"))
    assert fichier.status_code == 200
    assert fichier["Content-Disposition"].startswith("attachment")
    assert all(code in fichier.content.decode() for code in codes)
    # Activation journalisée (TOTP et codes), sans secret ni code.
    types = set(
        JournalAudit.objects.filter(action=AuditAction.MFA_ACTIVATED).values_list(
            "metadata__type", flat=True
        )
    )
    assert types == {"totp", "recovery_codes"}
    assert not any(code in entrees_texte() for code in codes)


def test_ca5_sans_nouvelle_authentification_seulement_juste_apres_l_activation(
    client, heure_figee, django_capture_on_commit_callbacks
):
    from apps.accounts.adapters import TOTP_ACTIVATED_SESSION_KEY

    user = make_user("fenetre@example.com", Role.DIRECTION, mfa=False)
    activer_par_l_ecran(client, user, django_capture_on_commit_callbacks)
    # La régénération reste protégée, même juste après l'activation.
    response = client.post(reverse("mfa_generate_recovery_codes"))
    assert reverse("account_reauthenticate") in response.url
    # Hors de la fenêtre (ou dans une autre session) : nouvelle authentification exigée.
    session = client.session
    session[TOTP_ACTIVATED_SESSION_KEY]["at"] -= 301
    session.save()
    response = client.get(reverse("mfa_view_recovery_codes"))
    assert response.status_code == 302
    assert reverse("account_reauthenticate") in response.url


def _utilisateur_avec_codes(email):
    user, secret = utilisateur_avec_totp(email)
    from allauth.mfa.recovery_codes.internal.auth import RecoveryCodes

    codes = RecoveryCodes.activate(user).get_unused_codes()
    return user, secret, codes


def test_ca6_code_de_recuperation_usage_unique_et_journalise(client, heure_figee):
    user, secret, codes = _utilisateur_avec_codes("recup@example.com")
    response = connexion(client, user, codes[0])
    assert response.status_code == 302
    assert est_connecte(client)
    entree = JournalAudit.objects.get(action=AuditAction.MFA_RECOVERY_CODE_USED)
    assert entree.actor == user
    assert entree.metadata["codes_restants"] == 9
    deconnexion(client)
    # Même code : refusé.
    assert connexion(client, user, codes[0]).status_code == 200
    assert not est_connecte(client)
    assert JournalAudit.objects.filter(action=AuditAction.MFA_FAILED).exists()
    # Un autre code fonctionne.
    assert client.post(reverse("mfa_authenticate"), {"code": codes[1]}).status_code == 302
    assert JournalAudit.objects.filter(action=AuditAction.MFA_RECOVERY_CODE_USED).count() == 2
    texte = entrees_texte()
    assert not any(code in texte for code in codes)
    assert secret not in texte


def test_ca6_regeneration_journalisee_et_anciens_codes_invalides(
    client, heure_figee, django_capture_on_commit_callbacks
):
    user, _, anciens = _utilisateur_avec_codes("regen@example.com")
    connexion(client, user, anciens[0])
    # La régénération exige une nouvelle authentification (règle 10).
    response = client.post(reverse("mfa_generate_recovery_codes"))
    assert reverse("account_reauthenticate") in response.url
    assert not JournalAudit.objects.filter(
        action=AuditAction.MFA_RECOVERY_CODES_REGENERATED
    ).exists()
    client.post(reverse("account_reauthenticate"), {"password": PASSWORD})
    with django_capture_on_commit_callbacks(execute=True):
        response = client.post(reverse("mfa_generate_recovery_codes"))
    assert response.status_code == 302
    assert response.url == reverse("mfa_view_recovery_codes")
    entree = JournalAudit.objects.get(action=AuditAction.MFA_RECOVERY_CODES_REGENERATED)
    assert entree.actor == user
    rc = Authenticator.objects.get(user=user, type=Authenticator.Type.RECOVERY_CODES)
    nouveaux = rc.wrap().get_unused_codes()
    assert len(nouveaux) == 10 and set(nouveaux).isdisjoint(anciens[1:])
    assert rc.wrap().validate_code(anciens[1]) is False
    texte = entrees_texte()
    assert not any(code in texte for code in anciens + nouveaux)


def test_ca6_code_refuse_journalise_sans_le_code(client, heure_figee):
    user, secret = utilisateur_avec_totp("refus@example.com")
    connexion(client, user, "000000")
    entree = JournalAudit.objects.get(action=AuditAction.MFA_FAILED)
    assert entree.object_id == str(user.pk)
    assert entree.metadata["type"] == "totp"
    assert "000000" not in entrees_texte()


def test_page_de_connexion_mentionne_les_codes_de_recuperation(client, direction_user):
    connexion_mot_de_passe(client, direction_user)
    contenu = client.get(reverse("mfa_authenticate")).content.decode()
    assert "codes de récupération" in contenu
    assert "administrateur" in contenu


# --------------------------------------------------------------------------------------------
# CA7 à CA10 — Réinitialisation par un administrateur
# --------------------------------------------------------------------------------------------


def admin_reauthentifie(client, admin):
    """Connexion puis ré-authentification récente par mot de passe (règle 13)."""
    client.force_login(admin)
    response = client.post(reverse("account_reauthenticate"), {"password": PASSWORD})
    assert response.status_code == 302


def url_reinit(user):
    return reverse("admin:accounts_user_reinitialiser_totp", args=[user.pk])


DONNEES_VALIDES = {
    "motif": "Téléphone perdu, identité vérifiée par téléphone",
    "confirmation": "on",
}


@pytest.mark.parametrize("role", [Role.DIRECTION, Role.CONSULTANT])
def test_ca7_reinitialisation_refusee_aux_autres_roles(client, role):
    cible, _ = utilisateur_avec_totp("cible@example.com")
    acteur = make_user(f"{role}@example.com", role)
    client.force_login(acteur)
    assert client.get(url_reinit(cible)).status_code == 403
    assert client.post(url_reinit(cible), DONNEES_VALIDES).status_code == 403
    refus = JournalAudit.objects.filter(action=AuditAction.ACCESS_DENIED, actor=acteur)
    assert refus.count() == 2
    assert refus.first().metadata["utilisateur_id"] == cible.pk
    assert Authenticator.objects.filter(user=cible).exists()
    assert not JournalAudit.objects.filter(action=AuditAction.MFA_RESET).exists()


def test_ca7_non_connecte_redirige_vers_la_connexion(client):
    cible, _ = utilisateur_avec_totp("cible2@example.com")
    response = client.post(url_reinit(cible), DONNEES_VALIDES)
    assert response.status_code == 302
    assert reverse("account_login") in response.url
    assert Authenticator.objects.filter(user=cible).exists()


@pytest.mark.parametrize(
    "donnees",
    [
        {"confirmation": "on"},
        {"motif": "   ", "confirmation": "on"},
        {"motif": "Téléphone perdu"},
        {"motif": "x" * 501, "confirmation": "on"},
    ],
)
def test_ca8_motif_et_confirmation_obligatoires(client, admin_user, donnees):
    cible, _ = utilisateur_avec_totp("cible3@example.com")
    admin_reauthentifie(client, admin_user)
    response = client.post(url_reinit(cible), donnees)
    assert response.status_code == 200
    assert response.context["form"].errors
    assert Authenticator.objects.filter(user=cible).exists()
    assert not JournalAudit.objects.filter(action=AuditAction.MFA_RESET).exists()


def test_ca8_affichage_sans_effet(client, admin_user):
    cible, _ = utilisateur_avec_totp("cible4@example.com")
    admin_reauthentifie(client, admin_user)
    response = client.get(url_reinit(cible))
    assert response.status_code == 200
    contenu = response.content.decode()
    assert "Motif" in contenu and "Je confirme" in contenu
    assert 'name="csrfmiddlewaretoken"' in contenu
    assert Authenticator.objects.filter(user=cible).exists()


def test_ca8_fiche_utilisateur_propose_l_action(client, admin_user):
    cible, _ = utilisateur_avec_totp("cible5@example.com")
    client.force_login(admin_user)
    contenu = client.get(reverse("admin:accounts_user_change", args=[cible.pk])).content.decode()
    assert url_reinit(cible) in contenu
    assert "Activée" in contenu
    # Pas d'action sur sa propre fiche.
    propre = client.get(reverse("admin:accounts_user_change", args=[admin_user.pk]))
    assert url_reinit(admin_user) not in propre.content.decode()


def test_ca9_reinitialisation_complete(client, admin_user, heure_figee):
    cible, secret, codes = _utilisateur_avec_codes("perdu@example.com")
    chiffre = Authenticator.objects.get(user=cible, type=Authenticator.Type.TOTP).data["secret"]
    # Deux sessions ouvertes pour la cible, une pour un autre utilisateur.
    sessions_cible = [Client(), Client()]
    for c in sessions_cible:
        c.force_login(cible)
        assert c.get(reverse("dashboard")).status_code == 200
    autre, _ = utilisateur_avec_totp("autre@example.com")
    client_autre = Client()
    client_autre.force_login(autre)

    admin_reauthentifie(client, admin_user)
    response = client.post(url_reinit(cible), DONNEES_VALIDES)
    assert response.status_code == 302
    assert response.url == reverse("admin:accounts_user_change", args=[cible.pk])

    assert not Authenticator.objects.filter(user=cible).exists()
    for c in sessions_cible:
        r = c.get(reverse("dashboard"))
        assert r.status_code == 302 and reverse("account_login") in r.url
    assert client_autre.get(reverse("dashboard")).status_code == 200
    assert client.get(reverse("admin:index")).status_code == 200

    entree = JournalAudit.objects.get(action=AuditAction.MFA_RESET)
    assert entree.actor == admin_user
    assert entree.object_id == str(cible.pk)
    assert entree.metadata["motif"] == DONNEES_VALIDES["motif"]
    assert entree.metadata["origine"] == "admin"
    assert entree.metadata["types_supprimes"] == ["recovery_codes", "totp"]
    assert entree.metadata["sessions_invalidees"] == 2
    texte = entrees_texte()
    assert secret not in texte and chiffre not in texte
    assert not any(code in texte for code in codes)

    # Connexion suivante : mot de passe seul, puis réactivation obligatoire.
    nouveau = Client()
    response = connexion_mot_de_passe(nouveau, cible)
    assert response.url != reverse("mfa_authenticate")
    r = nouveau.get(reverse("dashboard"))
    assert r.status_code == 302 and r.url == reverse("mfa_activate_totp")
    assert nouveau.get(reverse("mfa_activate_totp")).status_code == 200


def _messages(response):
    return " ".join(str(m) for m in response.context["messages"])


def test_ca10_un_admin_ne_peut_pas_reinitialiser_son_propre_totp(client, admin_user):
    make_user("admin-bis@example.com", Role.ADMIN)
    admin_reauthentifie(client, admin_user)
    response = client.post(url_reinit(admin_user), DONNEES_VALIDES, follow=True)
    assert "un autre administrateur" in _messages(response)
    assert Authenticator.objects.filter(user=admin_user).exists()
    assert not JournalAudit.objects.filter(action=AuditAction.MFA_RESET).exists()


def test_ca10_seul_admin_renvoye_a_la_commande(client, admin_user):
    # Un admin désactivé ne compte pas.
    ancien = make_user("ancien-admin@example.com", Role.ADMIN)
    ancien.is_active = False
    ancien.save()
    admin_reauthentifie(client, admin_user)
    response = client.post(url_reinit(admin_user), DONNEES_VALIDES, follow=True)
    assert "reinitialiser_totp" in _messages(response)
    assert Authenticator.objects.filter(user=admin_user).exists()


def test_reinitialisation_sans_double_authentification_refusee(client, admin_user):
    cible = make_user("sans-totp@example.com", Role.DIRECTION, mfa=False)
    admin_reauthentifie(client, admin_user)
    response = client.post(url_reinit(cible), DONNEES_VALIDES, follow=True)
    assert "rien à réinitialiser" in _messages(response)
    assert not JournalAudit.objects.filter(action=AuditAction.MFA_RESET).exists()


def test_reinitialisation_utilisateur_inconnu_404(client, admin_user):
    client.force_login(admin_user)
    url = reverse("admin:accounts_user_reinitialiser_totp", args=[999_999])
    assert client.get(url).status_code == 404


# --------------------------------------------------------------------------------------------
# CA11 — Commande de secours
# --------------------------------------------------------------------------------------------


def test_ca11_commande_reinitialiser_totp(admin_user, capsys):
    autre = Client()
    autre.force_login(admin_user)
    totp = Authenticator.objects.get(user=admin_user, type=Authenticator.Type.TOTP)
    secret_admin = totp.data["secret"]
    call_command(
        "reinitialiser_totp",
        email="ADMIN@example.com",
        acteur="admin@example.com",
        motif="Seul administrateur, téléphone perdu",
    )
    assert "réinitialisée" in capsys.readouterr().out
    assert not Authenticator.objects.filter(user=admin_user).exists()
    assert autre.get(reverse("dashboard")).status_code == 302
    entree = JournalAudit.objects.get(action=AuditAction.MFA_RESET)
    assert entree.actor == admin_user
    assert "admin@example.com" in entree.actor_repr
    assert entree.metadata["utilisateur_systeme"]
    assert entree.metadata["machine"]
    assert entree.object_id == str(admin_user.pk)
    assert entree.metadata["origine"] == "commande"
    assert entree.metadata["motif"] == "Seul administrateur, téléphone perdu"
    assert entree.metadata["sessions_invalidees"] == 1
    assert secret_admin not in entrees_texte()


@pytest.mark.parametrize(
    "options, message",
    [
        ({"email": "inconnu@example.com", "motif": "Perte"}, "Aucun compte"),
        ({"email": "sans@example.com", "motif": "Perte"}, "rien à réinitialiser"),
        ({"email": "avec@example.com", "motif": "  "}, "motif est obligatoire"),
    ],
)
def test_ca11_commande_erreurs(options, message):
    make_user("exploitation@example.com", Role.ADMIN)
    make_user("sans@example.com", Role.DIRECTION, mfa=False)
    make_user("avec@example.com", Role.DIRECTION)
    with pytest.raises(CommandError, match=message):
        call_command("reinitialiser_totp", acteur="exploitation@example.com", **options)
    assert not JournalAudit.objects.filter(action=AuditAction.MFA_RESET).exists()
    assert Authenticator.objects.filter(user__email="avec@example.com").exists()


def test_ca11_commande_arguments_obligatoires():
    with pytest.raises(CommandError):
        call_command("reinitialiser_totp", "--email", "avec@example.com")


@pytest.mark.parametrize("acteur", ["direction@example.com", "ancien@example.com", "x@example.com"])
def test_ca11_acteur_doit_etre_un_admin_actif(admin_user, acteur):
    make_user("direction@example.com", Role.DIRECTION)
    ancien = make_user("ancien@example.com", Role.ADMIN)
    ancien.is_active = False
    ancien.save()
    cible, _ = utilisateur_avec_totp("cible-cmd@example.com")
    with pytest.raises(CommandError, match="administrateur actif"):
        call_command("reinitialiser_totp", email=cible.email, acteur=acteur, motif="Perte")
    assert Authenticator.objects.filter(user=cible).exists()
    assert not JournalAudit.objects.filter(action=AuditAction.MFA_RESET).exists()


def test_ca11_contexte_d_execution_tolere_les_erreurs(admin_user, monkeypatch):
    from apps.accounts.management import operateur as commande

    def echec():
        raise OSError("pas d'utilisateur")

    monkeypatch.setattr(commande.getpass, "getuser", echec)
    monkeypatch.setattr(commande.socket, "gethostname", echec)
    cible, _ = utilisateur_avec_totp("cible-ctx@example.com")
    call_command("reinitialiser_totp", email=cible.email, acteur=admin_user.email, motif="Perte")
    entree = JournalAudit.objects.get(action=AuditAction.MFA_RESET)
    assert entree.metadata["utilisateur_systeme"] == "inconnu"
    assert entree.metadata["machine"] == "inconnue"


# --------------------------------------------------------------------------------------------
# CA13 — Ré-authentification de l'admin avant la réinitialisation
# --------------------------------------------------------------------------------------------


def test_ca13_reinitialisation_exige_une_reauthentification(client, admin_user):
    cible, _ = utilisateur_avec_totp("cible-reauth@example.com")
    client.force_login(admin_user)
    response = client.get(url_reinit(cible))
    assert response.status_code == 302
    assert reverse("account_reauthenticate") in response.url
    response = client.post(url_reinit(cible), DONNEES_VALIDES)
    assert response.status_code == 302
    assert reverse("account_reauthenticate") in response.url
    assert Authenticator.objects.filter(user=cible).exists()
    # Mauvais mot de passe : toujours rien.
    client.post(reverse("account_reauthenticate"), {"password": "faux"})
    assert Authenticator.objects.filter(user=cible).exists()
    # Après ré-authentification, la soumission aboutit.
    client.post(reverse("account_reauthenticate"), {"password": PASSWORD})
    response = client.post(url_reinit(cible), DONNEES_VALIDES)
    assert response.status_code == 302
    assert not Authenticator.objects.filter(user=cible).exists()


# --------------------------------------------------------------------------------------------
# CA5 (compléments) — fenêtre après activation, fichier téléchargé
# --------------------------------------------------------------------------------------------


def test_ca5_fenetre_liee_a_l_utilisateur_et_a_la_session(
    client, heure_figee, django_capture_on_commit_callbacks
):
    from apps.accounts.adapters import TOTP_ACTIVATED_SESSION_KEY

    user = make_user("marqueur@example.com", Role.DIRECTION, mfa=False)
    activer_par_l_ecran(client, user, django_capture_on_commit_callbacks)
    marqueur = client.session[TOTP_ACTIVATED_SESSION_KEY]
    assert marqueur["user_id"] == user.pk and marqueur["at"]
    assert client.get(reverse("mfa_view_recovery_codes")).status_code == 200
    # Autre session du même utilisateur : ré-authentification exigée.
    autre = Client()
    autre.force_login(user)
    r = autre.get(reverse("mfa_view_recovery_codes"))
    assert r.status_code == 302 and reverse("account_reauthenticate") in r.url
    # Marqueur d'un autre utilisateur : sans effet.
    session = client.session
    session[TOTP_ACTIVATED_SESSION_KEY]["user_id"] = user.pk + 1000
    session.save()
    r = client.get(reverse("mfa_view_recovery_codes"))
    assert r.status_code == 302 and reverse("account_reauthenticate") in r.url


def test_ca5_j_ai_conserve_mes_codes_referme_la_fenetre(
    client, heure_figee, django_capture_on_commit_callbacks
):
    from apps.accounts.adapters import TOTP_ACTIVATED_SESSION_KEY

    user = make_user("conserve@example.com", Role.DIRECTION, mfa=False)
    activer_par_l_ecran(client, user, django_capture_on_commit_callbacks)
    page = client.get(reverse("mfa_view_recovery_codes")).content.decode()
    assert reverse("mfa_codes_conserves") in page
    assert client.get(reverse("mfa_codes_conserves")).status_code == 405
    response = client.post(reverse("mfa_codes_conserves"))
    assert response.status_code == 302 and response.url == reverse("dashboard")
    assert TOTP_ACTIVATED_SESSION_KEY not in client.session
    r = client.get(reverse("mfa_view_recovery_codes"))
    assert r.status_code == 302 and reverse("account_reauthenticate") in r.url


def test_ca5_fichier_telecharge_sans_cache_et_en_utf8(
    client, heure_figee, django_capture_on_commit_callbacks
):
    user = make_user("fichier@example.com", Role.DIRECTION, mfa=False)
    activer_par_l_ecran(client, user, django_capture_on_commit_callbacks)
    fichier = client.get(reverse("mfa_download_recovery_codes"))
    assert fichier.status_code == 200
    assert fichier["Content-Type"] == "text/plain; charset=utf-8"
    assert "no-store" in fichier["Cache-Control"]
    assert "récupération" in fichier.content.decode("utf-8")


# --------------------------------------------------------------------------------------------
# CA14 — Secrets chiffrés en base
# --------------------------------------------------------------------------------------------


def _donnees_brutes(user) -> str:
    return json.dumps(list(Authenticator.objects.filter(user=user).values_list("data", flat=True)))


def test_ca14_secrets_chiffres_apres_activation_et_tout_fonctionne(
    client, heure_figee, django_capture_on_commit_callbacks
):
    user = make_user("chiffre@example.com", Role.DIRECTION, mfa=False)
    response, secret = activer_par_l_ecran(client, user, django_capture_on_commit_callbacks)
    assert response.status_code == 302
    totp = Authenticator.objects.get(user=user, type=Authenticator.Type.TOTP)
    rc = Authenticator.objects.get(user=user, type=Authenticator.Type.RECOVERY_CODES)
    assert totp.data["secret"].startswith("fernet:")
    assert rc.data["seed"].startswith("fernet:")
    brut = _donnees_brutes(user)
    assert secret not in brut
    codes = rc.wrap().get_unused_codes()
    assert not any(code in brut for code in codes)
    deconnexion(client)
    assert connexion(client, user, code_totp(secret, 1)).status_code == 302
    deconnexion(client)
    assert connexion(client, user, codes[0]).status_code == 302


def test_ca14_cle_derivee_de_secret_key_en_developpement(settings):
    from apps.accounts import mfa_crypto

    settings.MFA_ENCRYPTION_KEY = ""
    valeur = mfa_crypto.chiffrer("JBSWY3DPEHPK3PXP")
    assert valeur.startswith("fernet:") and "JBSWY3DPEHPK3PXP" not in valeur
    assert mfa_crypto.dechiffrer(valeur) == "JBSWY3DPEHPK3PXP"
    settings.MFA_ENCRYPTION_KEY = mfa_crypto.cle_derivee(settings.SECRET_KEY)
    assert mfa_crypto.dechiffrer(valeur) == "JBSWY3DPEHPK3PXP"


def test_ca14_rotation_des_cles(settings, capsys):
    from cryptography.fernet import Fernet

    from apps.accounts import mfa_crypto

    ancienne = settings.MFA_ENCRYPTION_KEY
    user, secret = utilisateur_avec_totp("rotation@example.com")
    nouvelle = Fernet.generate_key().decode()
    settings.MFA_ENCRYPTION_KEY = nouvelle
    totp = Authenticator.objects.get(user=user, type=Authenticator.Type.TOTP)
    # Sans l'ancienne clé : indéchiffrable, erreur explicite.
    with pytest.raises(ImproperlyConfigured, match="MFA_ENCRYPTION_KEYS_ANCIENNES"):
        mfa_crypto.dechiffrer(totp.data["secret"])
    settings.MFA_ENCRYPTION_KEYS_ANCIENNES = [ancienne]
    assert mfa_crypto.dechiffrer(totp.data["secret"]) == secret
    make_user("admin@example.com", Role.ADMIN, mfa=False)  # aucun secret à rechiffrer
    call_command("rechiffrer_mfa", acteur="admin@example.com")
    assert "1 authentificateur(s) rechiffré(s)" in capsys.readouterr().out
    settings.MFA_ENCRYPTION_KEYS_ANCIENNES = []
    totp.refresh_from_db()
    assert mfa_crypto.dechiffrer(totp.data["secret"]) == secret
    entree = JournalAudit.objects.get(metadata__operation="rechiffrer_mfa")
    assert secret not in entrees_texte() and entree.metadata["authentificateurs"] == 1
    assert entree.actor.email == "admin@example.com" and entree.metadata["machine"]


def test_ca14_migration_chiffre_l_existant_idempotente_et_reversible(heure_figee):
    from django.apps import apps as registre
    from django.db import connection

    from apps.accounts import mfa_crypto

    migration = importlib.import_module("apps.accounts.migrations.0002_kan18_chiffrer_secrets_mfa")
    editeur = SimpleNamespace(connection=connection)
    user = make_user("ancien-format@example.com", Role.DIRECTION, mfa=False)
    secret = generate_totp_secret()
    graine = "ab" * 40
    # Données au format antérieur (en clair), écrites sans passer par l'adaptateur.
    totp = Authenticator.objects.create(user=user, type="totp", data={"secret": "x"})
    rc = Authenticator.objects.create(
        user=user, type="recovery_codes", data={"seed": "x", "used_mask": 0}
    )
    Authenticator.objects.filter(pk=totp.pk).update(data={"secret": secret})
    Authenticator.objects.filter(pk=rc.pk).update(data={"seed": graine, "used_mask": 0})

    migration.chiffrer(registre, editeur)
    totp.refresh_from_db()
    rc.refresh_from_db()
    assert totp.data["secret"].startswith("fernet:") and secret not in _donnees_brutes(user)
    assert rc.data["seed"].startswith("fernet:") and rc.data["used_mask"] == 0
    assert mfa_crypto.dechiffrer(totp.data["secret"]) == secret
    assert mfa_crypto.dechiffrer(rc.data["seed"]) == graine
    # Idempotente : rien n'est rechiffré au second passage.
    avant = (totp.data, rc.data)
    migration.chiffrer(registre, editeur)
    totp.refresh_from_db()
    rc.refresh_from_db()
    assert (totp.data, rc.data) == avant
    # Fonctionne après migration.
    assert totp.wrap().validate_code(code_totp(secret)) is True
    # Réversible.
    migration.dechiffrer(registre, editeur)
    totp.refresh_from_db()
    rc.refresh_from_db()
    assert totp.data["secret"] == secret and rc.data["seed"] == graine


def test_ca14_cle_obligatoire_en_production_et_cle_invalide_refusee(monkeypatch):
    base = importlib.import_module("config.settings.base")
    prod = importlib.import_module("config.settings.prod")
    try:
        monkeypatch.setenv("MFA_ENCRYPTION_KEY", "")
        importlib.reload(base)
        with pytest.raises(ImproperlyConfigured, match="obligatoire en production"):
            importlib.reload(prod)
        monkeypatch.setenv("MFA_ENCRYPTION_KEY", "pas-une-cle")
        with pytest.raises(ImproperlyConfigured, match="clé Fernet invalide"):
            importlib.reload(base)
    finally:
        monkeypatch.undo()
        importlib.reload(base)
        importlib.reload(prod)


@pytest.mark.parametrize("acteur", [None, "direction@example.com", "inconnu@example.com"])
def test_rechiffrer_mfa_exige_un_admin_actif(acteur):
    make_user("direction@example.com", Role.DIRECTION)
    options = {"acteur": acteur} if acteur else {}
    with pytest.raises(CommandError, match="acteur"):
        call_command("rechiffrer_mfa", **options)
    assert not JournalAudit.objects.filter(metadata__operation="rechiffrer_mfa").exists()


def test_rechiffrer_mfa_verifier_compte_les_secrets_en_clair(capsys):
    user, _ = utilisateur_avec_totp("verif@example.com")
    call_command("rechiffrer_mfa", "--verifier")
    assert "Aucun secret" in capsys.readouterr().out
    totp = Authenticator.objects.get(user=user, type=Authenticator.Type.TOTP)
    Authenticator.objects.filter(pk=totp.pk).update(data={"secret": generate_totp_secret()})
    rc = Authenticator.objects.create(user=user, type="recovery_codes", data={})
    Authenticator.objects.filter(pk=rc.pk).update(
        data={"seed": "ab" * 40, "used_mask": 0, "migrated_codes": ["12345678"]}
    )
    avant = list(Authenticator.objects.order_by("pk").values_list("data", flat=True))
    with pytest.raises(CommandError, match="3 secret") as erreur:
        call_command("rechiffrer_mfa", "--verifier")
    assert erreur.value.returncode == 1
    # Rien n'est écrit, ni dans la base ni au journal.
    assert list(Authenticator.objects.order_by("pk").values_list("data", flat=True)) == avant
    assert not JournalAudit.objects.exists()


def test_vues_mfa_ajustees_resolues_avant_allauth():
    from django.urls import resolve

    from apps.accounts import mfa_views

    activation = resolve(reverse("mfa_activate_totp")).func
    telechargement = resolve(reverse("mfa_download_recovery_codes")).func
    assert activation.view_class is mfa_views.ActivationTOTPView
    assert telechargement.view_class is mfa_views.TelechargementCodesView


def test_ca11_commande_auto_reinitialisation_refusee_s_il_existe_un_autre_admin(admin_user):
    make_user("admin-bis@example.com", Role.ADMIN)
    with pytest.raises(CommandError, match="autre administrateur"):
        call_command(
            "reinitialiser_totp", email=admin_user.email, acteur=admin_user.email, motif="Perte"
        )
    assert Authenticator.objects.filter(user=admin_user).exists()
    assert not JournalAudit.objects.filter(action=AuditAction.MFA_RESET).exists()


def test_ca11_commande_auto_reinitialisation_du_seul_admin_tracee(admin_user):
    call_command(
        "reinitialiser_totp", email=admin_user.email, acteur=admin_user.email, motif="Perte"
    )
    entree = JournalAudit.objects.get(action=AuditAction.MFA_RESET)
    assert entree.actor == admin_user
    assert entree.metadata["auto_reinitialisation_seul_admin"] is True
    assert not Authenticator.objects.filter(user=admin_user).exists()


def test_ca11_commande_reinitialisation_d_un_autre_sans_marque_d_auto(admin_user):
    cible, _ = utilisateur_avec_totp("autre-cible@example.com")
    call_command("reinitialiser_totp", email=cible.email, acteur=admin_user.email, motif="Perte")
    entree = JournalAudit.objects.get(action=AuditAction.MFA_RESET)
    assert "auto_reinitialisation_seul_admin" not in entree.metadata
