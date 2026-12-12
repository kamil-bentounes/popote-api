"""Les clés des modèles (plan 0.5 IA, I1) : une par fournisseur-palier, facultatives, jamais écrites."""

import logging

import pytest
from _commun import CLE_DE_MODELE, CLE_PAYANTE, CLES_DES_MODELES, reglages
from pydantic import ValidationError

from popote_api.ia.config import AiSettings, ProviderTier
from popote_api.main import create_app

CLE = CLE_DE_MODELE
COMPTE = CLES_DES_MODELES["cloudflare_account_id"]


def test_sans_aucune_cle_l_assistant_est_indisponible() -> None:
    reglage = AiSettings()

    assert not reglage.assistant_available
    assert reglage.absent_tiers == tuple(ProviderTier)


@pytest.mark.parametrize(
    ("cles", "palier"),
    [
        ({"gemini_api_key": CLE}, ProviderTier.GEMINI_FREE),
        ({"gemini_api_key_payant": CLE}, ProviderTier.GEMINI_PAID),
        ({"groq_api_key": CLE}, ProviderTier.GROQ),
        ({"cloudflare_account_id": COMPTE, "cloudflare_ai_token": CLE}, ProviderTier.CLOUDFLARE),
        ({"anthropic_api_key": CLE}, ProviderTier.ANTHROPIC),
    ],
)
def test_une_cle_rend_son_palier_present_et_seulement_lui(cles: dict[str, str], palier: ProviderTier) -> None:
    reglage = AiSettings.model_validate(cles)

    assert reglage.assistant_available
    assert reglage.absent_tiers == tuple(p for p in ProviderTier if p is not palier)


def test_toutes_les_cles_rendent_tous_les_paliers() -> None:
    assert AiSettings.model_validate(CLES_DES_MODELES).absent_tiers == ()


def test_les_cles_se_lisent_dans_l_environnement(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POPOTE_GROQ_API_KEY", CLE)
    monkeypatch.setenv("POPOTE_GEMINI_API_KEY_PAYANT", CLE)

    reglage = AiSettings()

    assert reglage.groq_api_key is not None
    assert reglage.groq_api_key.get_secret_value() == CLE
    assert ProviderTier.GEMINI_PAID not in reglage.absent_tiers


def test_une_cle_vide_vaut_absente(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POPOTE_GROQ_API_KEY", "")

    assert AiSettings().groq_api_key is None


@pytest.mark.parametrize(
    "cles",
    [{"cloudflare_account_id": COMPTE}, {"cloudflare_ai_token": CLE}],
    ids=["compte-sans-jeton", "jeton-sans-compte"],
)
def test_cloudflare_demande_le_compte_et_le_jeton_ensemble(cles: dict[str, str]) -> None:
    with pytest.raises(ValidationError, match="cloudflare_account_id et cloudflare_ai_token") as erreur:
        AiSettings.model_validate(cles)

    assert CLE not in str(erreur.value)


def test_un_compte_cloudflare_mal_forme_est_refuse_sans_etre_recopie() -> None:
    # Un jeton collé à la place du compte finirait dans les adresses appelées : il est refusé, et tu.
    with pytest.raises(ValidationError, match="cloudflare_account_id") as erreur:
        AiSettings(cloudflare_account_id=CLE, cloudflare_ai_token=CLE)

    assert CLE not in str(erreur.value)


def test_les_deux_paliers_de_gemini_ont_deux_cles_differentes() -> None:
    # Deux paliers, deux projets : la même clé ferait passer le payant pour le gratuit, ou l'inverse.
    with pytest.raises(ValidationError, match="gemini_api_key_payant") as erreur:
        AiSettings(gemini_api_key=CLE, gemini_api_key_payant=CLE)

    assert CLE not in str(erreur.value)


def test_aucune_cle_n_apparait_dans_une_representation() -> None:
    reglage = AiSettings.model_validate(CLES_DES_MODELES)
    textes = (repr(reglage), str(reglage), reglage.model_dump_json(), repr(reglages("local", ai=reglage)))

    for texte in textes:
        assert CLE not in texte
        assert CLE_PAYANTE not in texte


async def test_sans_aucune_cle_le_demarrage_le_dit_et_l_api_demarre(caplog: pytest.LogCaptureFixture) -> None:
    app = create_app(reglages("local", ai=AiSettings()))

    with caplog.at_level(logging.WARNING, logger="popote_api.main"):
        async with app.router.lifespan_context(app):
            pass

    assert caplog.text.count("aucune clé de modèle") == 1


async def test_une_cle_absente_ecarte_son_palier_en_une_ligne(caplog: pytest.LogCaptureFixture) -> None:
    cles = CLES_DES_MODELES | {"groq_api_key": None, "anthropic_api_key": None}
    app = create_app(reglages("local", ai=AiSettings.model_validate(cles)))

    with caplog.at_level(logging.WARNING, logger="popote_api.main"):
        async with app.router.lifespan_context(app):
            pass

    lignes = [r.getMessage() for r in caplog.records if "palier" in r.getMessage()]
    assert lignes == ["Clé de modèle absente, palier écarté : groq, anthropic."]
    assert CLE not in caplog.text


async def test_avec_toutes_les_cles_le_demarrage_ne_dit_rien_des_paliers(
    caplog: pytest.LogCaptureFixture,
) -> None:
    app = create_app(reglages("local", ai=AiSettings.model_validate(CLES_DES_MODELES)))

    with caplog.at_level(logging.WARNING, logger="popote_api.main"):
        async with app.router.lifespan_context(app):
            pass

    assert "palier" not in caplog.text
    assert "clé de modèle" not in caplog.text
    assert CLE not in caplog.text
