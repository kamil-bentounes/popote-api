"""Le coût d'un appel, son pire cas et le plafond d'entrée (plan 0.5 IA, I3a)."""

import pytest

from popote_api.ia.adaptateurs.base import (
    Call,
    Image,
    InputTooLongError,
    Message,
    Role,
    Text,
    Tool,
    ToolCall,
    ToolResult,
    Usage,
)
from popote_api.ia.llm_config import ChainEntry, LlmConfig, load_llm_config
from popote_api.ia.prix import (
    call_cost_microusd,
    ensure_input_within,
    estimate_input_tokens,
    neurons_used,
    worst_case_microusd,
)

PETIT = "gemini_payant/gemini-3.5-flash-lite"
FORT = "gemini_payant/gemini-4-hydrogen"
DICTEE = "gemini_payant/gemini-3.5-transcribe"


@pytest.fixture(scope="module")
def configuration() -> LlmConfig:
    return load_llm_config()


def entree(configuration: LlmConfig, tache: str, maillon: str) -> ChainEntry:
    return next(e for e in configuration.chains[tache] if e.link == maillon)


# --- le coût réel -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("usage", "cout"),
    [
        # C16 : 0,30 $ le million en entrée, 2,50 $ en sortie réflexion comprise, 0,03 $ lu du cache.
        (Usage(input_tokens=4_900, output_tokens=450, thinking_tokens=300), 3_345),
        (Usage(input_tokens=1_000_000), 300_000),
        (Usage(cached_input_tokens=1_000_000), 30_000),
        (Usage(output_tokens=600_000, thinking_tokens=400_000), 2_500_000),
        # Arrondi au micro-dollar supérieur : un coût n'est jamais compté sous le réel.
        (Usage(input_tokens=1), 1),
        (Usage(), 0),
    ],
)
def test_le_cout_suit_les_prix_du_petit(configuration: LlmConfig, usage: Usage, cout: int) -> None:
    assert call_cost_microusd(configuration.links[PETIT], usage) == cout


def test_un_appel_en_lot_se_paie_au_prix_du_lot(configuration: LlmConfig) -> None:
    usage = Usage(input_tokens=2_600, output_tokens=300, thinking_tokens=300)

    assert call_cost_microusd(configuration.links[FORT], usage, batch=True) == 4_200
    assert call_cost_microusd(configuration.links[FORT], usage) == 8_400


def test_la_dictee_se_paie_a_la_seconde_d_audio(configuration: LlmConfig) -> None:
    assert call_cost_microusd(configuration.links[DICTEE], Usage(audio_seconds=25)) == 2_084
    assert call_cost_microusd(configuration.links[DICTEE], Usage(audio_seconds=60)) == 5_000


def test_un_maillon_gratuit_ne_coute_rien(configuration: LlmConfig) -> None:
    usage = Usage(input_tokens=6_000, output_tokens=1_500)

    assert call_cost_microusd(configuration.links["groq/qwen/qwen3.8-27b"], usage) == 0


# --- les neurones de Cloudflare ---------------------------------------------------------------------------

QWEN_CLOUDFLARE = "cloudflare/@cf/qwen/qwen3.8-27b"
WHISPER_CLOUDFLARE = "cloudflare/@cf/openai/whisper-large-v3-turbo"


@pytest.mark.parametrize(
    ("usage", "neurones"),
    [
        # C19 : 40 909 neurones le million en entrée, 290 909 en sortie, réflexion comprise.
        (Usage(input_tokens=1_000_000), 40_909),
        (Usage(output_tokens=600_000, thinking_tokens=400_000), 290_909),
        # L'entrée lue du cache n'a pas de taux publié : elle compte plein.
        (Usage(cached_input_tokens=1_000_000), 40_909),
        # Un tour `repondre` mince, une passe : environ 265 neurones.
        (Usage(input_tokens=4_000, cached_input_tokens=1_000, output_tokens=150, thinking_tokens=60), 266),
        # Arrondi au neurone supérieur : le pool du jour n'est jamais compté sous le réel.
        (Usage(input_tokens=1), 1),
        (Usage(), 0),
    ],
)
def test_les_neurones_suivent_les_taux_de_qwen(configuration: LlmConfig, usage: Usage, neurones: int) -> None:
    assert neurons_used(configuration.links[QWEN_CLOUDFLARE], usage) == neurones


@pytest.mark.parametrize(("secondes", "neurones"), [(60, 47), (600, 467), (1, 1)])
def test_la_dictee_compte_46_63_neurones_la_minute(
    configuration: LlmConfig, secondes: float, neurones: int
) -> None:
    assert neurons_used(configuration.links[WHISPER_CLOUDFLARE], Usage(audio_seconds=secondes)) == neurones


def test_un_maillon_sans_taux_de_neurones_n_en_compte_pas(configuration: LlmConfig) -> None:
    with pytest.raises(ValueError, match="neurones"):
        neurons_used(configuration.links[PETIT], Usage(input_tokens=10))


# --- le pire cas ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("maillon", "reserve"), [(PETIT, 12_250), (FORT, 48_750)])
def test_la_reserve_de_repondre_est_celle_du_plan(
    configuration: LlmConfig, maillon: str, reserve: int
) -> None:
    assert worst_case_microusd(
        configuration, "repondre_directe", entree(configuration, "repondre_directe", maillon)
    ) == (reserve)


def test_le_pire_cas_d_une_variante_est_le_sien(configuration: LlmConfig) -> None:
    donnees = configuration.model_dump(mode="json")
    donnees["links"]["groq/qwen/qwen3.8-27b"]["prices"] = {
        "input": 1_000_000,
        "cached_input": 0,
        "output": 2_000_000,
    }
    payant = LlmConfig.model_validate(donnees)
    variante = entree(payant, "repondre_directe", "groq/qwen/qwen3.8-27b")

    # sans_outil : 5 000 jetons d'entrée et 600 de sortie, pas les 20 000 et 2 500 de la tâche.
    assert worst_case_microusd(payant, "repondre_directe", variante) == 5_000 + 1_200


def test_le_pire_cas_d_un_lot_est_au_prix_du_lot(configuration: LlmConfig) -> None:
    lot = entree(configuration, "classer_operations", FORT)

    assert lot.batch
    assert worst_case_microusd(configuration, "classer_operations", lot) == 4_000 * 0.75 + 1_000 * 3.75


def test_le_pire_cas_de_la_dictee_est_sa_duree_maximale(configuration: LlmConfig) -> None:
    assert (
        worst_case_microusd(configuration, "transcrire", entree(configuration, "transcrire", DICTEE)) == 5_000
    )


@pytest.mark.parametrize(
    ("tache", "maillon"),
    [(tache, e.link) for tache, chaine in load_llm_config().chains.items() for e in chaine],
)
def test_aucun_appel_dans_ses_plafonds_ne_coute_plus_que_sa_reserve(
    configuration: LlmConfig, tache: str, maillon: str
) -> None:
    donnees = configuration.tasks[tache]
    choisie = entree(configuration, tache, maillon)
    forme = donnees.variants[choisie.variant] if choisie.variant else donnees
    au_plafond = Usage(
        input_tokens=forme.max_input_tokens,
        output_tokens=forme.max_output_tokens // 2,
        thinking_tokens=forme.max_output_tokens - forme.max_output_tokens // 2,
        audio_seconds=donnees.max_audio_seconds or 0,
    )

    reserve = worst_case_microusd(configuration, tache, choisie)

    assert call_cost_microusd(configuration.links[maillon], au_plafond, batch=choisie.batch) <= reserve
    assert (
        call_cost_microusd(
            configuration.links[maillon],
            Usage(cached_input_tokens=forme.max_input_tokens),
            batch=choisie.batch,
        )
        <= reserve
    )


# --- le plafond d'entrée ----------------------------------------------------------------------------------


def appel(*messages: Message, outils: tuple[Tool, ...] = ()) -> Call:
    return Call(
        link=PETIT,
        system="Tu aides à cuisiner.",
        messages=messages,
        max_output_tokens=200,
        timeout_seconds=5,
        tools=outils,
    )


def test_l_estimation_compte_tout_ce_qui_part() -> None:
    nu = estimate_input_tokens(appel(Message(Role.USER, (Text("bonjour"),))))
    complet = estimate_input_tokens(
        appel(
            Message(Role.USER, (Text("bonjour"),)),
            Message(Role.MODEL, (ToolCall(name="stock", arguments={"rayon": "frais" * 30}),)),
            Message(Role.USER, (ToolResult(name="stock", content="lait, beurre" * 30),)),
            outils=(
                Tool(name="stock", description="Le stock du foyer." * 30, parameters={"type": "object"}),
            ),
        )
    )

    assert complet > nu + 3 * 40


def test_une_photo_compte_le_plafond_de_jetons_d_une_image() -> None:
    # Gemini prend jusqu'à 1120 jetons par image à sa résolution par défaut, quel que soit son poids.
    nu = estimate_input_tokens(appel(Message(Role.USER, (Text("bonjour"),))))
    photo = Image(b"\xff\xd8", "image/jpeg")

    avec_photos = estimate_input_tokens(appel(Message(Role.USER, (Text("bonjour"), photo, photo))))

    assert avec_photos >= nu + 2 * 1120


def test_l_estimation_ne_sous_compte_pas_le_francais() -> None:
    # Environ 4 caractères par jeton en français : l'estimation compte plus large.
    phrase = "Il reste trois carottes, une courgette et du riz basmati pour ce soir. " * 100

    assert estimate_input_tokens(appel(Message(Role.USER, (Text(phrase),)))) >= len(phrase) / 4


def test_un_appel_dans_son_plafond_part() -> None:
    demande = appel(Message(Role.USER, (Text("a" * 30),)))

    ensure_input_within(demande, estimate_input_tokens(demande))


def test_un_appel_au_dela_de_son_plafond_ne_part_pas() -> None:
    demande = appel(Message(Role.USER, (Text("a" * 30),)))

    with pytest.raises(InputTooLongError):
        ensure_input_within(demande, estimate_input_tokens(demande) - 1)
