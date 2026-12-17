"""Le réglage de modèle par tâche (plan § 11, I17d) : ce que le foyer peut choisir, ce que l'écran annonce, et
les services où ses données peuvent partir. Tout vient de `llm-config.yaml`."""

import math
from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

from popote_api.ia.adaptateurs.base import Usage
from popote_api.ia.config import ProviderTier
from popote_api.ia.llm_config import CONFIG_PATH, LlmConfig, PresetChoice, PresetName, ThinkingLevel
from popote_api.ia.prix import call_cost_microusd
from popote_api.ia.reglage import (
    HouseholdSetting,
    affordable,
    euro_cents,
    month_cost_microusd,
    options,
    preset_month_microusd,
    services,
)

GRATUIT = "gemini_gratuit/gemini-3.5-flash-lite"
PETIT = "gemini_payant/gemini-3.5-flash-lite"
FORT = "gemini_payant/gemini-4-hydrogen"
QWEN = "groq/qwen/qwen3.8-27b"
OSS = "groq/openai/gpt-oss-120b"
CF = "cloudflare/@cf/qwen/qwen3.8-27b"
SOURCES = Path(__file__).parents[3] / "src" / "popote_api"


def configuration(
    admis: Mapping[str, Mapping[str, str]], retouche: dict[str, Any] | None = None
) -> LlmConfig:
    """Le catalogue livré ; seuls les maillons de `admis` (`{tâche: {maillon: niveau}}`) ont un rapport."""
    donnees = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    for chemin, valeur in (retouche or {}).items():
        *parents, cle = chemin.split(".")
        noeud = donnees
        for parent in parents:
            noeud = noeud[parent]
        noeud[cle] = valeur
    for tache, chaine in donnees["chains"].items():
        donnees["chains"][tache] = [
            {
                **maillon,
                "admission": {
                    "report": "0" * 64,
                    "level": admis[tache][maillon["link"]],
                    "date": "2026-11-20",
                },
            }
            if maillon["link"] in admis.get(tache, {})
            else {cle: valeur for cle, valeur in maillon.items() if cle != "admission"}
            for maillon in chaine
        ]
    return LlmConfig.model_validate(donnees)


def tous_admis(tache: str, niveau: str = "equivalent") -> dict[str, dict[str, str]]:
    chaine = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))["chains"][tache]
    return {tache: {maillon["link"]: niveau for maillon in chaine}}


def liens(config: LlmConfig, tache: str) -> list[str]:
    return [option.link for option in options(config, tache)]


# --- les options ---------------------------------------------------------------------------------------


def test_seul_un_maillon_admis_se_propose() -> None:
    config = configuration({"repondre_outils": {GRATUIT: "reduit", FORT: "equivalent"}})

    assert liens(config, "repondre_outils") == [FORT, GRATUIT]
    assert liens(config, "aider") == []


def test_une_option_dit_son_fournisseur_ou_il_tourne_ce_qu_il_garde_et_son_niveau() -> None:
    config = configuration({"repondre_outils": {GRATUIT: "reduit", FORT: "equivalent"}})
    payant = config.providers[ProviderTier.GEMINI_PAID]

    fort, gratuit = options(config, "repondre_outils")

    assert (fort.label, fort.location, fort.keeps) == (
        f"{payant.label} (gemini-4-hydrogen)",
        payant.location,
        payant.keeps,
    )
    assert (fort.reduced, gratuit.reduced) == (False, True)


def test_une_option_dit_si_son_fournisseur_entraine_et_si_une_personne_relit() -> None:
    config = configuration({"repondre_outils": {GRATUIT: "reduit", FORT: "equivalent"}})

    fort, gratuit = options(config, "repondre_outils")

    assert (fort.trains, fort.human_review, gratuit.trains, gratuit.human_review) == (
        False,
        False,
        True,
        True,
    )


def test_une_variante_privee_d_une_capacite_de_la_tache_se_propose_en_mode_reduit() -> None:
    config = configuration(tous_admis("repondre_directe"))

    reduits = {option.link for option in options(config, "repondre_directe") if option.reduced}

    assert reduits == {QWEN, OSS}


def test_un_maillon_appele_en_lot_ne_se_propose_pas() -> None:
    config = configuration(tous_admis("classer_operations"))

    assert liens(config, "classer_operations") == [PETIT]


def test_une_tache_exacte_ne_propose_pas_une_variante_privee_d_une_capacite() -> None:
    sans_json = {"max_input_tokens": 4000, "max_output_tokens": 1200, "required_capabilities": []}
    config = configuration(
        {"estimer": {FORT: "equivalent", GRATUIT: "equivalent"}},
        {
            "tasks.estimer.variants": {"sans_json": sans_json},
            "chains.estimer": [{"link": FORT}, {"link": GRATUIT, "variant": "sans_json"}],
        },
    )

    assert liens(config, "estimer") == [FORT]


def test_un_fournisseur_endormi_ne_se_propose_pas() -> None:
    config = configuration(tous_admis("repondre_outils"), {"providers.cloudflare.active": False})

    assert CF not in liens(config, "repondre_outils")


def test_le_gratuit_dit_combien_par_jour_et_ne_coute_rien() -> None:
    config = configuration(tous_admis("aider"))

    gratuit, petit, _ = options(config, "aider")

    assert (gratuit.link, gratuit.free_per_day, gratuit.month_microusd) == (GRATUIT, 12, 0)
    assert petit.free_per_day is None


def test_le_cout_d_un_mois_est_l_estimation_de_la_tache_a_ses_prix() -> None:
    config = configuration(tous_admis("repondre_directe"))
    estimation = config.tasks["repondre_directe"].estimate
    assert estimation is not None
    appel = call_cost_microusd(
        config.links[PETIT],
        Usage(
            input_tokens=estimation.input_tokens,
            output_tokens=estimation.output_tokens,
            thinking_tokens=estimation.thinking_tokens,
        ),
    )

    petit = next(option for option in options(config, "repondre_directe") if option.link == PETIT)

    assert petit.month_microusd == math.ceil(appel * Decimal("47.5") * 30)


def test_une_tache_sans_estimation_n_annonce_aucun_cout() -> None:
    config = configuration(tous_admis("remplacer"))

    assert [option.month_microusd for option in options(config, "remplacer")] == [None, None]
    assert month_cost_microusd(config, "remplacer", FORT) is None


def test_le_cout_en_euros_s_arrondit_au_centime_superieur() -> None:
    assert euro_cents(10_000, Decimal("1.00")) == 1
    assert euro_cents(10_001, Decimal("1.00")) == 2
    assert euro_cents(1_100_000, Decimal("1.10")) == 100


# --- les préréglages -----------------------------------------------------------------------------------


def test_qualite_depasse_le_plafond_de_15_dollars_econome_et_equilibre_non() -> None:
    config = configuration({})

    assert [affordable(config, preset, 15_000_000) for preset in PresetName] == [True, True, False]
    assert preset_month_microusd(config, PresetName.THRIFTY) < preset_month_microusd(
        config, PresetName.BALANCED
    )


def test_qualite_se_choisit_quand_le_plafond_est_releve() -> None:
    config = configuration({})
    mois = preset_month_microusd(config, PresetName.QUALITY)

    assert affordable(config, PresetName.QUALITY, mois)
    assert not affordable(config, PresetName.QUALITY, mois - 1)


def test_le_choix_du_foyer_passe_devant_le_prereglage() -> None:
    config = configuration({})
    qualite = HouseholdSetting(PresetName.QUALITY, {"repondre_directe": PETIT})

    assert qualite.choice(config, "repondre_directe") == PresetChoice(first=PETIT)
    assert qualite.choice(config, "inventer") == PresetChoice(first=FORT, thinking=ThinkingLevel.MEDIUM)
    assert HouseholdSetting().choice(config, "inventer") is None


def test_le_meme_maillon_que_le_prereglage_garde_sa_reflexion() -> None:
    config = configuration({})

    choix = HouseholdSetting(PresetName.QUALITY, {"inventer": FORT}).choice(config, "inventer")

    assert choix == PresetChoice(first=FORT, thinking=ThinkingLevel.MEDIUM)


# --- les services --------------------------------------------------------------------------------------


def test_les_services_sont_ceux_des_chaines_avec_leurs_taches() -> None:
    config = configuration({})

    par_nom = {service.name: service for service in services(config)}

    assert set(par_nom) == {
        config.providers[tier].label
        for tier in (
            ProviderTier.GEMINI_FREE,
            ProviderTier.GEMINI_PAID,
            ProviderTier.GROQ,
            ProviderTier.CLOUDFLARE,
        )
    }
    groq = par_nom[config.providers[ProviderTier.GROQ].label]
    assert groq.used_for == (
        "aiguillage",
        "extraire_filtres",
        "lire_recette_texte",
        "repas_dit",
        "repondre_directe",
        "resumer",
        "transcrire",
    )
    assert (groq.location, groq.trains) == (config.providers[ProviderTier.GROQ].location, False)


def test_un_service_se_nomme_comme_le_dit_le_fichier() -> None:
    config = configuration({}, {"providers.groq.label": "Un autre nom"})

    assert "Un autre nom" in {service.name for service in services(config)}


def test_aucun_nom_de_fournisseur_n_est_ecrit_dans_le_reglage_ni_ses_routes() -> None:
    noms = {fournisseur.label for fournisseur in configuration({}).providers.values()}
    fichiers = [
        SOURCES / "ia" / "reglage.py",
        SOURCES / "api" / "assistant.py",
        SOURCES / "schemas" / "assistant.py",
    ]

    ecrits = {(fichier.name, nom) for fichier in fichiers for nom in noms if nom in fichier.read_text()}

    assert ecrits == set()
