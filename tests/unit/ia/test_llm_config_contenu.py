"""Le contenu livré de `llm-config.yaml` : catalogue, tâches et chaînes du routeur (plan 0.5 IA, I17h)."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from popote_api.ia.config import ProviderTier
from popote_api.ia.llm_config import (
    CONFIG_PATH,
    ChainEntry,
    DatedSetting,
    Estimate,
    LlmConfig,
    Task,
    load_llm_config,
)

TACHES_DU_ROUTEUR = {
    "aiguillage",
    "repas_dit",
    "estimer",
    "repondre_directe",
    "repondre_outils",
    "resumer",
    "aider",
    "declarer_charges",
    "lire_recette_texte",
    "lire_recette_photo",
    "lire_ticket",
    "lire_etiquette",
    "lire_frigo",
    "inventer",
    "remplacer",
    "extraire_filtres",
    "classer_operations",
    "transcrire",
    "parler",
}
PETIT = "gemini_payant/gemini-3.5-flash-lite"
FORT = "gemini_payant/gemini-4-hydrogen"
# Les hypothèses de `preuves-ia/budget-ia.py` (plan, 14/11/2026) : le premier maillon payant de la tâche et
# les jetons d'un appel (entrée, sortie, réflexion), ou les secondes d'audio. Le coût visé du fichier en est
# le produit par ses prix.
HYPOTHESES_DU_BUDGET: dict[str, tuple[str, int, int, int]] = {
    "aiguillage": (PETIT, 2_100, 80, 0),
    "repas_dit": (PETIT, 4_340, 450, 200),
    "estimer": (FORT, 3_000, 500, 400),
    "repondre_directe": (PETIT, 4_900, 450, 300),
    # Une passe, les données utiles préchargées dans le contexte.
    "repondre_outils": (FORT, 6_400, 450, 400),
    "resumer": (PETIT, 3_040, 350, 100),
    "aider": (PETIT, 6_000, 400, 300),
    "declarer_charges": (FORT, 4_900, 450, 400),
    "lire_recette_texte": (FORT, 6_000, 1_200, 400),
    "lire_recette_photo": (FORT, 2_400, 2_000, 400),
    "lire_ticket": (FORT, 3_500, 800, 400),
    "lire_etiquette": (FORT, 2_200, 300, 400),
    "lire_frigo": (FORT, 3_000, 600, 400),
    "inventer": (FORT, 1_800, 2_500, 600),
    "remplacer": (FORT, 1_500, 300, 300),
    "extraire_filtres": (PETIT, 1_200, 150, 0),
    # Un lot de 25 opérations, en API Batch.
    "classer_operations": (FORT, 2_600, 300, 300),
    # 300 caractères dits : 75 jetons de texte en entrée, 20 s ≈ 500 jetons d'audio en sortie.
    "parler": ("gemini_payant/gemini-3.8-flash-lite-tts", 75, 500, 0),
}
DICTEE_SECONDES = 25
# Appels par jour d'un foyer en usage fort, au départ (B : 5 % des 50 réponses avec outils), même script.
VOLUMES_DU_BUDGET: dict[str, float] = {
    "aiguillage": 14,
    "repas_dit": 3,
    "estimer": 1.5,
    "repondre_directe": 47.5,
    "repondre_outils": 2.5,
    "resumer": 4,
    "aider": 3,
    "lire_recette_texte": 2,
    "lire_recette_photo": 1,
    "lire_ticket": 1,
    "lire_etiquette": 2,
    "lire_frigo": 1,
    "inventer": 2,
    "extraire_filtres": 2,
    "classer_operations": 3,
    "parler": 8,
}


@pytest.fixture(scope="module")
def configuration() -> LlmConfig:
    return load_llm_config()


def premier_maillon_payant(configuration: LlmConfig, tache: str) -> ChainEntry:
    return next(
        entree
        for entree in configuration.chains[tache]
        if configuration.links[entree.link].prices.output
        or configuration.links[entree.link].prices.audio_minute
    )


def pire_cas_microusd(configuration: LlmConfig, tache: Task, entree: ChainEntry) -> float:
    """La réserve d'un appel : l'entrée et la sortie maximales (réflexion comprise) aux prix du maillon."""
    prix = configuration.links[entree.link].prices
    if prix.audio_minute is not None:
        assert tache.max_audio_seconds is not None
        return tache.max_audio_seconds * prix.audio_minute / 60
    if entree.batch:
        assert prix.batch_input is not None and prix.batch_output is not None
        return (tache.max_input_tokens * prix.batch_input + tache.max_output_tokens * prix.batch_output) / 1e6
    return (tache.max_input_tokens * prix.input + tache.max_output_tokens * prix.output) / 1e6


def test_chaque_tache_du_routeur_a_sa_chaine(configuration: LlmConfig) -> None:
    assert set(configuration.tasks) == TACHES_DU_ROUTEUR
    assert set(configuration.chains) == TACHES_DU_ROUTEUR


def test_la_dictee_les_reponses_et_le_repas_dit_ne_gardent_jamais_leur_lecture(
    configuration: LlmConfig,
) -> None:
    gardees = {nom for nom, tache in configuration.tasks.items() if tache.result_cache}

    assert gardees.isdisjoint({"transcrire", "repondre_directe", "repondre_outils", "repas_dit"})
    assert {
        "lire_recette_texte",
        "lire_recette_photo",
        "lire_ticket",
        "lire_etiquette",
        "lire_frigo",
    } <= gardees


def test_ce_que_l_ecran_montre_d_un_palier_a_ses_apostrophes_courbes(configuration: LlmConfig) -> None:
    shown = [
        text
        for provider in configuration.providers.values()
        for text in (provider.label, provider.location, provider.keeps)
    ]

    assert [text for text in shown if "'" in text] == []


def test_le_palier_gratuit_attend_la_decision_datee(configuration: LlmConfig) -> None:
    gratuit = configuration.providers[ProviderTier.GEMINI_FREE]

    assert not gratuit.active
    assert gratuit.activated_by == DatedSetting.FREE_GEMINI_ACCEPTED == "ia_gemini_gratuit_accepte_le"


def test_les_noeuds_des_plans_voisins_gardent_leur_nom(configuration: LlmConfig) -> None:
    assert configuration.nodes == {
        "cuisiner_lire": "lire_recette_texte",
        "cuisiner_inventer": "inventer",
        "cuisiner_corriger": "inventer",
        "cuisiner_filtres": "extraire_filtres",
        "cuisiner_ticket": "lire_ticket",
        "cuisiner_remplacer": "remplacer",
    }


@pytest.mark.parametrize("tache", sorted(HYPOTHESES_DU_BUDGET))
def test_le_cout_vise_suit_le_budget_a_5_pour_cent(configuration: LlmConfig, tache: str) -> None:
    maillon, entree, sortie, reflexion = HYPOTHESES_DU_BUDGET[tache]
    premier = premier_maillon_payant(configuration, tache)
    prix = configuration.links[maillon].prices
    if premier.batch:
        assert prix.batch_input is not None and prix.batch_output is not None
        cout = (entree * prix.batch_input + (sortie + reflexion) * prix.batch_output) / 1e6
    else:
        cout = (entree * prix.input + (sortie + reflexion) * prix.output) / 1e6

    assert premier.link == maillon
    assert configuration.tasks[tache].target_cost_microusd == pytest.approx(cout, rel=0.05)


def test_l_estimation_d_une_tache_est_celle_du_budget(configuration: LlmConfig) -> None:
    attendues = {
        tache: Estimate(
            calls_per_day=volume,
            input_tokens=HYPOTHESES_DU_BUDGET[tache][1],
            output_tokens=HYPOTHESES_DU_BUDGET[tache][2],
            thinking_tokens=HYPOTHESES_DU_BUDGET[tache][3],
        )
        for tache, volume in VOLUMES_DU_BUDGET.items()
    }

    assert {nom: tache.estimate for nom, tache in configuration.tasks.items() if tache.estimate} == attendues


def test_le_cout_vise_de_la_dictee_suit_le_prix_a_la_minute(configuration: LlmConfig) -> None:
    premier = premier_maillon_payant(configuration, "transcrire")
    par_minute = configuration.links[premier.link].prices.audio_minute
    assert par_minute is not None

    assert premier.link == "gemini_payant/gemini-3.5-transcribe"
    assert configuration.tasks["transcrire"].target_cost_microusd == pytest.approx(
        DICTEE_SECONDES * par_minute / 60, rel=0.05
    )


@pytest.mark.parametrize(("maillon", "reserve"), [(PETIT, 12_250), (FORT, 48_750)])
@pytest.mark.parametrize("tache", ["repondre_directe", "repondre_outils"])
def test_la_reserve_de_repondre_est_celle_du_quota(
    configuration: LlmConfig, tache: str, maillon: str, reserve: int
) -> None:
    entree = next(entree for entree in configuration.chains[tache] if entree.link == maillon)

    assert pire_cas_microusd(configuration, configuration.tasks[tache], entree) == reserve


@pytest.mark.parametrize("tache", sorted(TACHES_DU_ROUTEUR))
def test_la_reserve_couvre_le_cout_vise(configuration: LlmConfig, tache: str) -> None:
    donnees = configuration.tasks[tache]

    assert pire_cas_microusd(configuration, donnees, premier_maillon_payant(configuration, tache)) >= (
        donnees.target_cost_microusd
    )


def test_les_plafonds_sont_ceux_du_plan(configuration: LlmConfig) -> None:
    assert (configuration.caps.household_day_microusd, configuration.caps.household_month_microusd) == (
        1_000_000,
        15_000_000,
    )


def test_les_modeles_ecartes_sont_au_catalogue_sans_maillon(configuration: LlmConfig) -> None:
    ecartes = {nom for nom, modele in configuration.models.items() if not modele.candidate}

    assert ecartes == {
        "gemini-3.8-flash",
        "gemini-3.7-flash",
        "gemini-3.6-flash",
        "gemini-3.1-pro-preview",
        "openai/gpt-oss-20b",
    }


def test_un_modele_non_epingle_empeche_le_chargement(tmp_path: Path) -> None:
    fichier = tmp_path / "llm-config.yaml"
    fichier.write_text(CONFIG_PATH.read_text().replace("gemini-4-hydrogen", "gemini-4-hydrogen-latest"))

    with pytest.raises(ValidationError, match="gemini-4-hydrogen-latest : alias mobile"):
        load_llm_config(fichier)
