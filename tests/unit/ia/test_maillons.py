"""L'empreinte du miroir des chaînes (plan 0.5 IA, I4c) : elle change dès que ce que la base décide change."""

from popote_api.ia.llm_config import Limit, LimitUnit, LimitWindow, load_llm_config
from popote_api.ia.maillons import fingerprint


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
