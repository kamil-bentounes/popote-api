"""Le schéma fermé de `llm-config.yaml` et ses validations, en échec fermé (plan 0.5 IA, I17a)."""

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from _commun import reglages
from pydantic import ValidationError

from popote_api.ia import llm_config
from popote_api.ia.llm_config import LlmConfig, load_llm_config, missing_reports
from popote_api.main import create_app

RAPPORTS = Path(__file__).parents[3] / "evals" / "ia" / "rapports"
RAPPORT = hashlib.sha256(b"rapport d'evaluation").hexdigest()
ADMIS = {"report": RAPPORT, "level": "equivalent", "date": "2026-11-20"}
REDUIT = {**ADMIS, "level": "reduit"}
PRIX = {"input": 300_000, "cached_input": 30_000, "output": 2_500_000}
GRATUIT = "gemini_gratuit/gemini-3.5-flash-lite"
PETIT = "gemini_payant/gemini-3.5-flash-lite"
FORT = "gemini_payant/gemini-4-hydrogen"
QWEN = "groq/qwen/qwen3.8-27b"
OSS = "groq/openai/gpt-oss-120b"


def fournisseur(
    classes: list[str], *, entraine: bool = False, datees: dict[str, str] | None = None
) -> dict[str, Any]:
    return {
        "label": "Un fournisseur",
        "location": "n'importe quel pays",
        "keeps": "rien",
        "trains": entraine,
        "human_review": entraine,
        "active": True,
        "data_classes": classes,
        "dated_classes": datees or {},
    }


def tache(
    classe: str, *, exactitude: bool, capacites: list[str], reflexion: str | None = "low"
) -> dict[str, Any]:
    return {
        "data_class": classe,
        "exactness": exactitude,
        "required_capabilities": capacites,
        "max_input_tokens": 5_000,
        "max_output_tokens": 600,
        "thinking": reflexion,
        "timeout_seconds": 20,
        "target_cost_microusd": 3_300,
        "result_cache": False,
    }


def valide() -> dict[str, Any]:
    return {
        "config_version": "1.0.0",
        "providers": {
            "gemini_gratuit": fournisseur(["D0", "D1"], entraine=True),
            "gemini_payant": fournisseur(["D0", "D1", "D2", "D3", "D5"], datees={"D4": "ia_aipd_banque_le"}),
            "groq": fournisseur(["D0", "D1", "D3"], datees={"D5": "ia_groq_zdr_confirme_le"}),
        },
        "models": {
            "gemini-3.5-flash-lite": {
                "capabilities": ["vision", "audio", "tools", "json"],
                "status": "ga",
                "thinking_levels": ["minimal", "low", "medium", "high"],
            },
            "gemini-4-hydrogen": {
                "capabilities": ["vision", "audio", "tools", "json"],
                "status": "ga",
                "thinking_levels": ["low", "medium", "high", "xhigh"],
                "not_retired_before": "2027-06-01",
            },
            "qwen/qwen3.8-27b": {"capabilities": ["tools", "json"], "status": "apercu"},
            "openai/gpt-oss-120b": {"capabilities": ["tools", "json"], "status": "ga"},
        },
        "links": {
            GRATUIT: {"prices": {"input": 0, "cached_input": 0, "output": 0}},
            PETIT: {"prices": PRIX},
            FORT: {"prices": {"input": 1_500_000, "cached_input": 75_000, "output": 7_500_000}},
            QWEN: {
                "prices": {"input": 0, "cached_input": 0, "output": 0},
                "limits": [{"unit": "tokens", "window": "minute", "maximum": 8_000}],
            },
            OSS: {"prices": {"input": 0, "cached_input": 0, "output": 0}},
        },
        "tasks": {
            "repondre_directe": {
                **tache("D1", exactitude=False, capacites=["tools"]),
                "variants": {
                    "sans_outil": {
                        "max_input_tokens": 5_000,
                        "max_output_tokens": 600,
                        "required_capabilities": [],
                    }
                },
            },
            "lire_ticket": tache("D2", exactitude=True, capacites=["vision", "json"]),
            "estimer": tache("D1", exactitude=True, capacites=["json"]),
        },
        "chains": {
            "repondre_directe": [
                {"link": GRATUIT, "admission": ADMIS},
                {"link": PETIT, "admission": ADMIS},
                {"link": FORT},
                {"link": QWEN, "variant": "sans_outil", "group": "groq_petits_textes", "admission": REDUIT},
                {"link": OSS, "variant": "sans_outil", "group": "groq_petits_textes", "admission": REDUIT},
            ],
            "lire_ticket": [{"link": FORT, "admission": ADMIS}, {"link": PETIT}],
            "estimer": [{"link": FORT}],
        },
        "nodes": {"cuisiner_ticket": "lire_ticket"},
        "presets": {"econome": {"tasks": {"repondre_directe": {"first": OSS}}}},
        "caps": {"household_day_microusd": 1_000_000, "household_month_microusd": 15_000_000},
    }


def refus(donnees: dict[str, Any]) -> str:
    with pytest.raises(ValidationError) as erreur:
        LlmConfig.model_validate(donnees)
    return str(erreur.value)


def test_une_configuration_coherente_se_charge() -> None:
    configuration = LlmConfig.model_validate(valide())

    assert configuration.config_version == "1.0.0"


def test_la_chaine_admise_ecarte_sans_erreur_les_maillons_non_admis() -> None:
    configuration = LlmConfig.model_validate(valide())

    assert [entree.link for entree in configuration.admitted_chain("repondre_directe")] == [
        GRATUIT,
        PETIT,
        QWEN,
        OSS,
    ]
    assert configuration.admitted_chain("estimer") == ()


@pytest.mark.parametrize(
    "chemin",
    [
        ("tasks", "estimer", "temperature"),
        ("links", PETIT, "top_p"),
        ("chains", "lire_ticket", 0, "top_k"),
        ("providers", "groq", "region"),
        ("models", "gemini-4-hydrogen", "temperature"),
    ],
)
def test_une_cle_inconnue_est_refusee_a_tout_niveau(chemin: tuple[str | int, ...]) -> None:
    donnees = valide()
    cible: Any = donnees
    for etape in chemin[:-1]:
        cible = cible[etape]
    cible[chemin[-1]] = 0.2

    assert "Extra inputs are not permitted" in refus(donnees)


@pytest.mark.parametrize(
    "alias", ["gemini-flash-latest", "gemini-pro-latest", "gemini-3.5-flash-lite-latest"]
)
def test_un_alias_mobile_est_refuse(alias: str) -> None:
    donnees = valide()
    donnees["models"][alias] = {"capabilities": ["json"], "status": "ga"}

    assert f"{alias} : alias mobile" in refus(donnees)


def test_un_modele_covered_d_anthropic_est_refuse() -> None:
    donnees = valide()
    donnees["models"]["claude-fable-5"] = {"capabilities": ["json"], "status": "ga"}

    assert "claude-fable-5 : modèle « Covered »" in refus(donnees)


def test_une_admission_sans_empreinte_de_rapport_est_refusee() -> None:
    donnees = valide()
    donnees["chains"]["estimer"][0]["admission"] = {**ADMIS, "report": "rapport-du-20-novembre"}

    assert "String should match pattern" in refus(donnees)


def test_une_admission_dont_le_rapport_n_existe_pas_est_relevee(tmp_path: Path) -> None:
    configuration = LlmConfig.model_validate(valide())
    assert missing_reports(configuration, tmp_path / "absent") == [RAPPORT]
    (tmp_path / "autre.md").write_text("un autre rapport")

    assert missing_reports(configuration, tmp_path) == [RAPPORT]

    (tmp_path / "rapport.md").write_bytes(b"rapport d'evaluation")
    assert missing_reports(configuration, tmp_path) == []


def test_une_tete_en_apercu_sans_repli_admis_juste_apres_est_refusee() -> None:
    donnees = valide()
    donnees["chains"]["extraire_filtres"] = [{"link": QWEN, "admission": ADMIS}, {"link": OSS}]
    donnees["tasks"]["extraire_filtres"] = tache("D1", exactitude=False, capacites=["json"], reflexion=None)

    assert "extraire_filtres : la tête qwen/qwen3.8-27b est en aperçu" in refus(donnees)


def test_une_tete_en_apercu_suivie_d_un_maillon_admis_hors_apercu_est_acceptee() -> None:
    donnees = valide()
    donnees["tasks"]["extraire_filtres"] = tache("D1", exactitude=False, capacites=["json"])
    donnees["chains"]["extraire_filtres"] = [
        {"link": QWEN, "admission": ADMIS},
        {"link": FORT},
        {"link": OSS, "admission": ADMIS},
    ]

    LlmConfig.model_validate(donnees)


def test_une_chaine_de_vision_sans_vision_est_refusee() -> None:
    donnees = valide()
    donnees["chains"]["lire_ticket"].append({"link": OSS})

    assert "lire_ticket : groq/openai/gpt-oss-120b n'a pas la capacité vision" in refus(donnees)


def test_la_capacite_requise_est_celle_de_la_variante() -> None:
    donnees = valide()
    donnees["tasks"]["repondre_directe"]["variants"]["sans_outil"]["required_capabilities"] = ["vision"]

    assert "repondre_directe : groq/qwen/qwen3.8-27b n'a pas la capacité vision" in refus(donnees)


def test_d4_n_est_jamais_admise_sans_ligne_datee() -> None:
    donnees = valide()
    donnees["providers"]["gemini_payant"]["data_classes"].append("D4")
    donnees["providers"]["gemini_payant"]["dated_classes"] = {}

    assert "gemini_payant : D4 n'est admise que sur la ligne datée ia_aipd_banque_le" in refus(donnees)


@pytest.mark.parametrize(
    ("palier", "ligne"),
    [("groq", "ia_aipd_banque_le"), ("gemini_payant", "ia_groq_zdr_confirme_le")],
)
def test_d4_n_est_admise_que_par_gemini_payant_sur_l_analyse_d_impact(palier: str, ligne: str) -> None:
    donnees = valide()
    donnees["providers"]["gemini_payant"]["dated_classes"] = {}
    donnees["providers"][palier]["dated_classes"]["D4"] = ligne

    assert f"{palier} : D4 n'est admise que sur la ligne datée ia_aipd_banque_le" in refus(donnees)


def test_d5_est_refusee_a_un_palier_qui_entraine_sur_les_donnees() -> None:
    donnees = valide()
    donnees["providers"]["gemini_gratuit"]["data_classes"].append("D5")

    assert "gemini_gratuit : D5 refusée, ce palier entraîne sur les données" in refus(donnees)


@pytest.mark.parametrize("classe", ["D2", "D3"])
def test_le_palier_gratuit_de_gemini_n_admet_que_du_texte(classe: str) -> None:
    donnees = valide()
    donnees["providers"]["gemini_gratuit"]["data_classes"].append(classe)

    assert f"gemini_gratuit : {classe} refusée, ce palier n'admet que D0 et D1" in refus(donnees)


@pytest.mark.parametrize("capacite", ["vision", "audio"])
def test_le_palier_gratuit_ne_recoit_ni_image_ni_son_meme_d_une_tache_classee_texte(capacite: str) -> None:
    donnees = valide()
    donnees["tasks"]["decrire"] = tache("D1", exactitude=False, capacites=[capacite])
    donnees["chains"]["decrire"] = [{"link": GRATUIT}]

    assert f"decrire : {GRATUIT} : le palier gratuit ne reçoit ni image ni son" in refus(donnees)


def test_le_palier_gratuit_ne_prete_pas_sa_voix() -> None:
    donnees = valide()
    donnees["models"]["gemini-3.8-flash-lite-tts"] = {"capabilities": ["voice"], "status": "ga"}
    voix_gratuite = "gemini_gratuit/gemini-3.8-flash-lite-tts"
    donnees["links"][voix_gratuite] = {"prices": {"input": 0, "cached_input": 0, "output": 0}}
    donnees["tasks"]["parler"] = tache("D1", exactitude=False, capacites=["voice"], reflexion=None)
    donnees["chains"]["parler"] = [{"link": voix_gratuite}]

    assert f"parler : {voix_gratuite} : le palier gratuit ne reçoit ni image ni son" in refus(donnees)


def test_une_variante_sans_image_ne_rouvre_pas_le_palier_gratuit_a_une_tache_d_image() -> None:
    donnees = valide()
    donnees["tasks"]["decrire"] = {
        **tache("D1", exactitude=False, capacites=["vision"]),
        "variants": {
            "court": {"max_input_tokens": 500, "max_output_tokens": 100, "required_capabilities": []}
        },
    }
    donnees["chains"]["decrire"] = [{"link": GRATUIT, "variant": "court"}]

    assert f"decrire : {GRATUIT} : le palier gratuit ne reçoit ni image ni son" in refus(donnees)


VOIX = "gemini_payant/gemini-3.8-flash-lite-tts"


def qui_parle(maillon: dict[str, Any]) -> dict[str, Any]:
    donnees = valide()
    donnees["models"]["gemini-3.8-flash-lite-tts"] = {"capabilities": ["voice"], "status": "ga"}
    donnees["links"][VOIX] = {"prices": PRIX}
    donnees["tasks"]["parler"] = tache("D1", exactitude=False, capacites=["voice"], reflexion=None)
    donnees["chains"]["parler"] = [{"link": VOIX, **maillon}]
    return donnees


def test_un_maillon_qui_parle_prend_une_voix_preconstruite() -> None:
    configuration = LlmConfig.model_validate(qui_parle({"voice": "Sulafat", "admission": ADMIS}))

    assert configuration.chains["parler"][0].voice == "Sulafat"


@pytest.mark.parametrize("voix", ["voice_3f2a9c0d", "voicekey_3f2a9c0d", "sulafat", ""])
def test_une_voix_clonee_ou_hors_catalogue_est_refusee(voix: str) -> None:
    assert "chains.parler.0.voice\n  Input should be 'Zephyr'" in refus(qui_parle({"voice": voix}))


def test_un_maillon_qui_parle_et_admis_ecrit_sa_voix() -> None:
    assert f"parler : {VOIX} exige une voix écrite" in refus(qui_parle({"admission": ADMIS}))


def test_un_maillon_qui_ne_parle_pas_n_a_pas_de_voix() -> None:
    donnees = valide()
    donnees["chains"]["estimer"][0]["voice"] = "Sulafat"

    assert f"estimer : {FORT} ne parle pas, la voix est de trop" in refus(donnees)


def test_une_classe_a_la_fois_admise_et_datee_est_refusee() -> None:
    donnees = valide()
    donnees["providers"]["groq"]["data_classes"].append("D5")

    assert "groq : D5 à la fois admise et sur ligne datée" in refus(donnees)


def test_un_maillon_dont_le_palier_n_admet_pas_la_classe_de_la_tache_est_refuse() -> None:
    donnees = valide()
    donnees["chains"]["lire_ticket"].append({"link": GRATUIT})

    assert f"lire_ticket : {GRATUIT} n'admet pas D2" in refus(donnees)


def test_une_ligne_datee_compte_comme_une_classe_admise() -> None:
    donnees = valide()
    donnees["tasks"]["classer_operations"] = tache("D4", exactitude=True, capacites=["json"])
    donnees["chains"]["classer_operations"] = [{"link": FORT}]

    LlmConfig.model_validate(donnees)


def test_un_palier_actif_n_attend_aucune_ligne_datee() -> None:
    donnees = valide()
    donnees["providers"]["gemini_gratuit"]["activated_by"] = "ia_gemini_gratuit_accepte_le"

    assert "gemini_gratuit : déjà actif, il n'attend aucune ligne datée" in refus(donnees)


def test_un_palier_inactif_peut_attendre_sa_ligne_datee() -> None:
    donnees = valide()
    donnees["providers"]["gemini_gratuit"] |= {
        "active": False,
        "activated_by": "ia_gemini_gratuit_accepte_le",
    }

    LlmConfig.model_validate(donnees)


def test_une_tache_d_exactitude_n_admet_aucun_maillon_reduit() -> None:
    donnees = valide()
    donnees["chains"]["lire_ticket"][1]["admission"] = REDUIT

    assert f"lire_ticket : tâche d'exactitude, {PETIT} est admis en reduit" in refus(donnees)


def test_l_exactitude_est_obligatoire() -> None:
    donnees = valide()
    del donnees["tasks"]["estimer"]["exactness"]

    assert "tasks.estimer.exactness\n  Field required" in refus(donnees)


def test_minimal_est_refuse_sur_gemini_4() -> None:
    donnees = valide()
    donnees["models"]["gemini-4-hydrogen"]["thinking_levels"].append("minimal")

    assert "gemini-4-hydrogen : la réflexion minimal n'existe pas sur Gemini 4" in refus(donnees)


def test_un_maillon_a_reflexion_sans_niveau_ecrit_est_refuse() -> None:
    donnees = valide()
    donnees["tasks"]["estimer"]["thinking"] = None

    assert f"estimer : {FORT} exige un niveau de réflexion écrit" in refus(donnees)


def test_le_niveau_de_reflexion_du_maillon_l_emporte_et_doit_exister_sur_son_modele() -> None:
    donnees = valide()
    donnees["chains"]["estimer"][0]["thinking"] = "minimal"

    assert f"estimer : {FORT} n'a pas la réflexion minimal" in refus(donnees)


@pytest.mark.parametrize(
    ("section", "cle", "valeur", "message"),
    [
        (
            "nodes",
            "cuisiner_lire",
            "lire_recette_texte",
            "nœud cuisiner_lire : tâche inconnue lire_recette_texte",
        ),
        ("chains", "inventer", [], "chaîne inventer : tâche inconnue"),
        ("links", "groq/llama-4", {"prices": PRIX}, "groq/llama-4 : modèle inconnu"),
        (
            "links",
            "mistral/gemini-4-hydrogen",
            {"prices": PRIX},
            "mistral/gemini-4-hydrogen : palier inconnu",
        ),
    ],
)
def test_une_reference_inconnue_est_refusee(section: str, cle: str, valeur: object, message: str) -> None:
    donnees = valide()
    donnees[section][cle] = valeur

    assert message in refus(donnees)


def test_un_maillon_hors_catalogue_est_refuse_dans_une_chaine() -> None:
    donnees = valide()
    donnees["chains"]["estimer"].append({"link": "groq/openai/gpt-oss-20b"})

    assert "estimer : maillon inconnu groq/openai/gpt-oss-20b" in refus(donnees)


def test_une_variante_inconnue_est_refusee() -> None:
    donnees = valide()
    donnees["chains"]["estimer"][0]["variant"] = "court"

    assert f"estimer : {FORT} demande la variante inconnue court" in refus(donnees)


def test_un_groupe_d_equivalence_est_d_un_seul_tenant() -> None:
    donnees = valide()
    chaine = donnees["chains"]["repondre_directe"]
    chaine[3], chaine[2] = chaine[2], chaine[3]

    assert "repondre_directe : le groupe groq_petits_textes est coupé" in refus(donnees)


def test_un_prereglage_ne_choisit_qu_un_maillon_de_la_chaine() -> None:
    donnees = valide()
    donnees["presets"]["econome"]["tasks"]["repondre_directe"]["first"] = "groq/openai/gpt-oss-20b"

    assert "préréglage econome : repondre_directe n'a pas groq/openai/gpt-oss-20b dans sa chaîne" in refus(
        donnees
    )


def test_un_groupe_d_equivalence_ne_mele_pas_deux_niveaux_admis() -> None:
    donnees = valide()
    donnees["chains"]["repondre_directe"][3]["admission"] = ADMIS

    assert "repondre_directe : le groupe groq_petits_textes mêle deux niveaux" in refus(donnees)


def test_un_prereglage_ne_demande_qu_une_reflexion_que_son_maillon_connait() -> None:
    donnees = valide()
    donnees["presets"]["qualite"] = {"tasks": {"estimer": {"first": FORT, "thinking": "minimal"}}}

    assert f"préréglage qualite : {FORT} n'a pas la réflexion minimal" in refus(donnees)


def test_un_prereglage_ne_vise_qu_une_tache_connue() -> None:
    donnees = valide()
    donnees["presets"]["qualite"] = {"tasks": {"inventer": {"first": FORT}}}

    assert "préréglage qualite : tâche inconnue inventer" in refus(donnees)


@pytest.mark.parametrize("delai", [25, 60])
def test_le_delai_d_une_tache_tient_sous_les_25_secondes_de_la_requete(delai: int) -> None:
    donnees = valide()
    donnees["tasks"]["estimer"]["timeout_seconds"] = delai

    assert "Input should be less than 25" in refus(donnees)


@pytest.mark.parametrize("version", ["1.0", "v1.0.0", "1.0.0-rc1", "01.0.0"])
def test_la_version_est_semver(version: str) -> None:
    donnees = valide()
    donnees["config_version"] = version

    assert "String should match pattern" in refus(donnees)


def test_toutes_les_erreurs_sont_dites_ensemble() -> None:
    donnees = valide()
    donnees["models"]["gemini-pro-latest"] = {"capabilities": ["json"], "status": "ga"}
    donnees["nodes"]["cuisiner_lire"] = "lire_recette_texte"

    message = refus(donnees)

    assert "gemini-pro-latest : alias mobile" in message
    assert "nœud cuisiner_lire : tâche inconnue" in message


@pytest.mark.parametrize(
    ("modele", "message"),
    [
        ({"candidate": False}, "openai/gpt-oss-120b : un modèle écarté dit pourquoi"),
        ({"excluded_because": "moins bon"}, "openai/gpt-oss-120b : une raison d'écart sans écart"),
    ],
)
def test_un_modele_ecarte_et_sa_raison_vont_ensemble(modele: dict[str, Any], message: str) -> None:
    donnees = valide()
    donnees["models"]["openai/gpt-oss-120b"] |= modele
    del donnees["links"][OSS]
    for chaine in donnees["chains"].values():
        chaine[:] = [entree for entree in chaine if entree["link"] != OSS]
    del donnees["presets"]["econome"]

    assert message in refus(donnees)


def test_un_modele_ecarte_n_a_aucun_maillon() -> None:
    donnees = valide()
    donnees["models"]["openai/gpt-oss-120b"] |= {
        "candidate": False,
        "excluded_because": "schéma strict non tenu",
    }

    assert f"{OSS} : le modèle openai/gpt-oss-120b est écarté" in refus(donnees)


def test_un_maillon_en_lot_a_ses_prix_en_lot() -> None:
    donnees = valide()
    donnees["chains"]["estimer"][0]["batch"] = True

    assert f"estimer : {FORT} n'a pas de prix en lot" in refus(donnees)

    donnees["links"][FORT]["prices"] |= {"batch_input": 750_000, "batch_output": 3_750_000}
    LlmConfig.model_validate(donnees)


@pytest.mark.parametrize(
    "lien",
    [
        {"prices": {"input": 0, "cached_input": 0, "output": 0, "audio_minute": 5_000}},
        {"prices": {"input": 0, "cached_input": 0, "output": 0}, "neurons": {"audio_minute": 46.63}},
    ],
)
def test_un_maillon_paye_a_la_minute_exige_une_duree_maximale(lien: dict[str, Any]) -> None:
    donnees = valide()
    donnees["models"]["whisper-large-v3"] = {"capabilities": ["audio"], "status": "ga"}
    donnees["links"]["groq/whisper-large-v3"] = lien
    donnees["tasks"]["transcrire"] = tache("D3", exactitude=True, capacites=["audio"], reflexion=None)
    donnees["chains"]["transcrire"] = [{"link": "groq/whisper-large-v3"}]

    assert (
        "transcrire : groq/whisper-large-v3 se compte à la minute, la tâche n'a pas de durée maximale"
        in refus(donnees)
    )

    donnees["tasks"]["transcrire"]["max_audio_seconds"] = 60
    LlmConfig.model_validate(donnees)


def test_une_tache_qui_ecoute_un_son_dit_sa_duree_maximale() -> None:
    donnees = valide()
    donnees["tasks"]["transcrire"] = tache("D3", exactitude=True, capacites=["audio"], reflexion=None)

    assert "transcrire : une tâche qui écoute un son dit sa durée maximale" in refus(donnees)

    donnees["tasks"]["transcrire"]["max_audio_seconds"] = 60
    LlmConfig.model_validate(donnees)


def test_un_palier_qui_compte_des_neurones_les_compte_sur_chaque_maillon() -> None:
    donnees = valide()
    donnees["providers"]["groq"]["limits"] = [{"unit": "neurons", "window": "day", "maximum": 10_000}]
    donnees["links"][OSS]["neurons"] = {"input": 40_909, "output": 290_909}

    assert f"{QWEN} : son palier compte des neurones, le maillon n'en a pas les taux" in refus(donnees)
    assert OSS not in refus(donnees)


def test_un_maillon_dont_la_limite_de_jetons_est_sous_le_pire_cas_est_refuse() -> None:
    donnees = valide()
    donnees["tasks"]["repondre_directe"]["variants"]["sans_outil"]["max_input_tokens"] = 7_500

    assert (
        f"repondre_directe : {QWEN}, le pire cas de 8100 jetons dépasse sa limite de 8000 (minute)"
        in refus(donnees)
    )


def test_le_plafond_du_jour_ne_depasse_pas_celui_du_mois() -> None:
    donnees = valide()
    donnees["caps"]["household_day_microusd"] = 16_000_000

    assert "plafonds : celui du jour dépasse celui du mois" in refus(donnees)


def test_une_cle_en_double_dans_le_fichier_est_refusee(tmp_path: Path) -> None:
    fichier = tmp_path / "llm-config.yaml"
    fichier.write_text("config_version: 1.0.0\nconfig_version: 2.0.0\n")

    with pytest.raises(ValueError, match="clé en double : config_version"):
        load_llm_config(fichier)


def test_chaque_admission_du_fichier_livre_a_son_rapport() -> None:
    assert missing_reports(load_llm_config(), RAPPORTS) == []


def test_le_fichier_livre_se_charge() -> None:
    assert isinstance(load_llm_config(), LlmConfig)


def test_le_demarrage_echoue_sur_une_configuration_refusee(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fichier = tmp_path / "llm-config.yaml"
    donnees = valide()
    donnees["chains"]["lire_ticket"].append({"link": GRATUIT})
    fichier.write_text(json.dumps(donnees))
    monkeypatch.setattr(llm_config, "CONFIG_PATH", fichier)

    with pytest.raises(ValidationError, match="n'admet pas D2"):
        create_app(reglages("local"))


def test_le_demarrage_charge_la_configuration_meme_sans_aucune_cle() -> None:
    app = create_app(reglages("local"))

    assert isinstance(app.state.llm_config, LlmConfig)
