"""Le miroir des chaînes (plan 0.5 IA, I4c, I4b) : son empreinte change dès que ce que la base décide change,
et chaque maillon y porte ce qu'il faut à la base pour juger si Popote peut répondre."""

from datetime import date
from typing import Any

from popote_api.ia.llm_config import (
    Admission,
    AdmissionLevel,
    Limit,
    LimitUnit,
    LimitWindow,
    LlmConfig,
    load_llm_config,
)
from popote_api.ia.maillons import chain_rows, fingerprint


def test_la_meme_configuration_a_la_meme_empreinte() -> None:
    assert fingerprint(load_llm_config()) == fingerprint(load_llm_config())


def test_l_ordre_d_une_chaine_change_l_empreinte() -> None:
    config = load_llm_config()
    chains = {**config.chains, "resumer": tuple(reversed(config.chains["resumer"]))}

    assert fingerprint(config.model_copy(update={"chains": chains})) != fingerprint(config)


def test_une_limite_change_l_empreinte() -> None:
    config = load_llm_config()
    name = "groq/qwen/qwen3.8-27b"
    tighter = config.links[name].model_copy(
        update={"limits": (Limit(unit=LimitUnit.REQUESTS, window=LimitWindow.MINUTE, maximum=1),)}
    )

    assert fingerprint(config.model_copy(update={"links": {**config.links, name: tighter}})) != fingerprint(
        config
    )


def test_la_version_change_l_empreinte() -> None:
    config = load_llm_config()

    assert fingerprint(config.model_copy(update={"config_version": "99.0.0"})) != fingerprint(config)


def _row(config: LlmConfig, task: str, link: str) -> dict[str, Any]:
    return next(row for row in chain_rows(config) if (row["tache"], row["maillon"]) == (task, link))


def _unadmitted(config: LlmConfig, task: str) -> LlmConfig:
    chain = tuple(entry.model_copy(update={"admission": None}) for entry in config.chains[task])
    return config.model_copy(update={"chains": {**config.chains, task: chain}})


def _admitted(config: LlmConfig, task: str, rank: int, level: AdmissionLevel) -> LlmConfig:
    chain = list(config.chains[task])
    admission = Admission(report="0" * 64, level=level, date=date(2026, 11, 20))
    chain[rank] = chain[rank].model_copy(update={"admission": admission})
    return config.model_copy(update={"chains": {**config.chains, task: tuple(chain)}})


def test_un_maillon_porte_les_lignes_datees_qui_l_ouvrent_et_celles_qui_lui_ouvrent_la_sante() -> None:
    config = load_llm_config()
    lines = {
        (task, link): (row["lignes_requises"], row["lignes_sante"])
        for task, link in [
            ("repondre_directe", "gemini_gratuit/gemini-3.5-flash-lite"),
            ("repondre_directe", "groq/qwen/qwen3.8-27b"),
            ("repondre_directe", "gemini_payant/gemini-4-hydrogen"),
            ("lire_ticket", "cloudflare/@cf/qwen/qwen3.8-27b"),
            ("classer_operations", "gemini_payant/gemini-4-hydrogen"),
        ]
        for row in [_row(config, task, link)]
    }

    assert lines == {
        # Un palier inactif que sa ligne ouvre, et qui ne recevra jamais la santé.
        ("repondre_directe", "gemini_gratuit/gemini-3.5-flash-lite"): (
            ["ia_gemini_gratuit_accepte_le"],
            None,
        ),
        ("repondre_directe", "groq/qwen/qwen3.8-27b"): ([], ["ia_groq_zdr_confirme_le"]),
        ("repondre_directe", "gemini_payant/gemini-4-hydrogen"): ([], []),
        # La donnée de la tâche (D2, D4) que le palier ne reçoit qu'une fois sa ligne posée.
        ("lire_ticket", "cloudflare/@cf/qwen/qwen3.8-27b"): (
            ["ia_cloudflare_dpa_lu_le"],
            ["ia_cloudflare_dpa_lu_le"],
        ),
        ("classer_operations", "gemini_payant/gemini-4-hydrogen"): (["ia_aipd_banque_le"], []),
    }


def test_seul_un_maillon_admis_peut_servir_et_reduit_se_dit() -> None:
    config = _admitted(
        _admitted(
            _unadmitted(load_llm_config(), "repondre_directe"),
            "repondre_directe",
            0,
            AdmissionLevel.EQUIVALENT,
        ),
        "repondre_directe",
        3,
        AdmissionLevel.REDUCED,
    )

    rows = [row for row in chain_rows(config) if row["tache"] == "repondre_directe"]

    assert [(row["rang"], row["selectionnable"], row["reduit"]) for row in rows] == [
        (1, True, False),
        (2, False, False),
        (3, False, False),
        (4, True, True),
        # Une variante privée des outils de la tâche est réduite, admise ou non.
        (5, False, True),
        (6, False, True),
        (7, False, False),
    ]


def test_le_pire_cas_d_un_appel_se_publie_par_unite_a_la_forme_de_sa_variante() -> None:
    config = load_llm_config()

    assert _row(config, "repondre_directe", "groq/qwen/qwen3.8-27b")["pire_cas_unites"] == {
        "requests": 1,
        "tokens": 5600,
        "audio_seconds": 0,
        "neurons": 0,
    }
    assert (
        _row(config, "transcrire", "cloudflare/@cf/openai/whisper-large-v3-turbo")["pire_cas_unites"][
            "neurons"
        ]
        > 0
    )
