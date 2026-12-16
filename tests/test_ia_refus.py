"""KAN-21 — Repli quand l'IA refuse : appel, exception et trace ``AppelIA`` (IA simulée)."""

from types import SimpleNamespace

import pytest

from ai.client import AIClient, AIError, AIRefusal, categorie_refus
from ai.client import anthropic_transport as transport_reel  # importé avant le garde-fou
from ai.models import AppelIA
from ai.prompts import load_prompt
from ai.schemas import ExtractionCV

pytestmark = pytest.mark.django_db
EXPLICATION = "Explication citant l'entrée : Sara ALAOUI ZZ123456"


class FauxSDK:
    """SDK ``anthropic`` simulé : enregistre l'appel et renvoie ``reponse``."""

    reponse = None
    appels: list = []

    def __init__(self, **kwargs):
        def parse(chemin):
            def _parse(**kw):
                FauxSDK.appels.append((chemin, kw))
                return FauxSDK.reponse

            return _parse

        self.beta = SimpleNamespace(messages=SimpleNamespace(parse=parse("beta")))
        self.messages = SimpleNamespace(parse=parse("stable"))


def refus(*, model="claude-opus-4-8", fallback=True, categorie="cyber"):
    return SimpleNamespace(
        stop_reason="refusal",
        stop_details=SimpleNamespace(type="refusal", category=categorie, explanation=EXPLICATION),
        model=model,
        parsed_output=None,
        content=[SimpleNamespace(type="fallback")] if fallback else [],
        usage=SimpleNamespace(input_tokens=10, output_tokens=0, iterations=None),
    )


@pytest.fixture
def sdk(settings, monkeypatch):
    import anthropic

    settings.ANTHROPIC_API_KEY = "cle-factice-pour-tests"
    FauxSDK.appels = []
    monkeypatch.setattr(anthropic, "Anthropic", FauxSDK)
    return FauxSDK


def test_ca1_refus_final_apres_repli(sdk, settings):
    settings.AI_FALLBACKS = True
    sdk.reponse = refus()
    with pytest.raises(AIRefusal) as err:
        transport_reel("claude-opus-5-5", "système", "texte", ExtractionCV)
    chemin, kwargs = sdk.appels[0]
    assert chemin == "beta" and kwargs["fallbacks"] == "default"
    assert kwargs["betas"] == ["server-side-fallback-2026-07-01"]
    exc = err.value
    assert (exc.code, exc.modele, exc.repli, exc.categorie) == (
        "refus",
        "claude-opus-4-8",
        True,
        "cyber",
    )
    assert "ALAOUI" not in str(exc)
    # Repli signalé par ``usage.iterations`` (tour « collant », sans bloc ``fallback``).
    sdk.reponse = refus(fallback=False)
    sdk.reponse.usage.iterations = [SimpleNamespace(type="fallback_message")]
    with pytest.raises(AIRefusal) as err:
        transport_reel("claude-opus-5-5", "système", "texte", ExtractionCV)
    assert err.value.repli is True


def test_ca2_repli_desactive(sdk, settings):
    settings.AI_FALLBACKS = False
    sdk.reponse = refus(model="claude-opus-5-5", fallback=False, categorie=None)
    with pytest.raises(AIRefusal) as err:
        transport_reel("claude-opus-5-5", "système", "texte", ExtractionCV)
    chemin, kwargs = sdk.appels[0]
    assert chemin == "stable" and "fallbacks" not in kwargs and "betas" not in kwargs
    assert (err.value.modele, err.value.repli, err.value.categorie) == (
        "claude-opus-5-5",
        False,
        "",
    )


def _client(exc):
    def transport(*args, **kwargs):
        raise exc

    return AIClient(transport=transport, model="modele-demande")


def _appel(client):
    with pytest.raises(AIError) as err:
        client.structured(
            task="t", prompt=load_prompt("extraction_cv", "1"), user_text="x", schema=ExtractionCV
        )
    return err.value, AppelIA.objects.get()


def test_ca3_trace_du_refus():
    exc, appel = _appel(
        _client(AIRefusal("refusé", modele="modele-de-repli", repli=True, categorie="bio"))
    )
    assert exc.appel == appel
    assert appel.statut == AppelIA.Statut.ERREUR
    assert (appel.refus, appel.refus_categorie) == (True, "bio")
    assert (appel.modele, appel.modele_demande, appel.repli) == (
        "modele-de-repli",
        "modele-demande",
        True,
    )
    assert "[refus]" in appel.erreur and EXPLICATION not in appel.erreur


def test_ca3_refus_sans_repli_garde_le_modele_demande():
    _, appel = _appel(_client(AIRefusal("refusé")))
    assert (appel.refus, appel.modele, appel.repli, appel.refus_categorie) == (
        True,
        "modele-demande",
        False,
        "",
    )


def test_ca3_transport_reel_jusqu_a_la_trace(sdk, settings):
    """Chaîne complète : SDK simulé → transport réel → client → ``AppelIA``."""
    settings.AI_FALLBACKS = True
    sdk.reponse = refus(categorie="reasoning_extraction")
    client = AIClient(transport=transport_reel, model="claude-opus-5-5")
    _, appel = _appel(client)
    assert (appel.modele, appel.modele_demande, appel.repli, appel.refus) == (
        "claude-opus-4-8",
        "claude-opus-5-5",
        True,
        True,
    )
    assert appel.refus_categorie == "reasoning_extraction"
    assert "ALAOUI" not in str(appel.__dict__)


def test_ca4_autre_erreur_n_est_pas_un_refus():
    _, appel = _appel(_client(AIError("panne", code="ia_indisponible")))
    assert appel.refus is False and appel.refus_categorie == ""
    assert appel.modele == "modele-demande" and appel.repli is False


def test_categorie_assainie():
    assert categorie_refus("cyber") == "cyber"
    assert categorie_refus("<script>x</script> " + "a" * 80) == ("scriptxscript" + "a" * 80)[:50]
    assert categorie_refus(None) == "" and categorie_refus(42) == ""
