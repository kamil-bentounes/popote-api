"""La cadence d'une passe sur un maillon gratuit (plan des évaluations, § 1, I16) : au plus deux cinquièmes de
chaque limite du jour, la minute et l'heure entières, des fenêtres glissantes, l'usage rendu à la place de la
réserve, et le calendrier écrit avant de partir. Données inventées."""

import json
from dataclasses import dataclass, field
from typing import Final

import pytest
from pydantic import BaseModel

from popote_api.ia.adaptateurs.base import (
    Call,
    InputTooLongError,
    Message,
    Reply,
    Role,
    SimulatedModel,
    Text,
    TransientError,
    Usage,
)
from popote_api.ia.evals.cadence import Cadence
from popote_api.ia.llm_config import LimitUnit, load_llm_config

GROQ: Final = "groq/qwen/qwen3.8-27b"
CLOUDFLARE_TEXT: Final = "cloudflare/@cf/qwen/qwen3.8-27b"
CLOUDFLARE_AUDIO: Final = "cloudflare/@cf/openai/whisper-large-v3-turbo"
PAID: Final = "gemini_payant/gemini-3.5-flash-lite"
DAY: Final = 86_400
# 4 000 jetons : deux appels par minute (8 000), vingt par jour (deux cinquièmes de 200 000).
CALL: Final = {LimitUnit.REQUESTS: 1, LimitUnit.TOKENS: 4_000}
ROUTE: Final = json.dumps(
    {"route": "naviguer", "confidence": 0.9, "difficulty": "directe", "data_needed": []}
)


class _Route(BaseModel):
    route: str


@dataclass
class _Time:
    now: float = 0.0
    slept: list[float] = field(default_factory=list)

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def _cadence(time: _Time) -> Cadence:
    return Cadence(load_llm_config(), clock=time.clock, sleep=time.sleep)


async def test_la_minute_se_tient_entiere_et_glisse() -> None:
    time = _Time()
    cadence = _cadence(time)
    starts = []
    for _ in range(5):
        await cadence.reserve(GROQ, CALL)
        starts.append(time.now)

    assert starts == [0, 0, 60, 60, 120]


async def test_un_jour_ne_prend_que_deux_cinquiemes_de_chaque_limite_du_jour() -> None:
    time = _Time()
    cadence = _cadence(time)
    for _ in range(20):
        await cadence.reserve(GROQ, CALL)
    assert time.now == 9 * 60

    await cadence.reserve(GROQ, CALL)

    # Le premier appel sort de la fenêtre glissante du jour : le vingt et unième y tient.
    assert time.now == DAY


async def test_l_usage_rendu_remplace_la_reserve() -> None:
    time = _Time()
    cadence = _cadence(time)
    first = await cadence.reserve(GROQ, CALL)
    cadence.settle(first, {LimitUnit.REQUESTS: 1, LimitUnit.TOKENS: 1_000})

    await cadence.reserve(GROQ, CALL)
    assert time.now == 0
    await cadence.reserve(GROQ, CALL)
    assert time.now == 60


async def test_un_appel_qui_ne_tiendrait_jamais_dans_une_limite_ne_part_pas() -> None:
    time = _Time()
    cadence = _cadence(time)

    assert cadence.exceeded(GROQ, {LimitUnit.TOKENS: 8_001}) == "8001 jetons pour 8000 par minute"
    assert cadence.exceeded(GROQ, {LimitUnit.TOKENS: 8_000}) is None
    with pytest.raises(InputTooLongError):
        await cadence.reserve(GROQ, {LimitUnit.REQUESTS: 1, LimitUnit.TOKENS: 8_001})
    assert time.slept == []


async def test_le_pool_de_cloudflare_est_partage_par_ses_maillons() -> None:
    time = _Time()
    cadence = _cadence(time)
    await cadence.reserve(CLOUDFLARE_TEXT, {LimitUnit.NEURONS: 3_000})

    # Deux cinquièmes des 10 000 neurones du jour : 4 000, partagés par les deux maillons.
    await cadence.reserve(CLOUDFLARE_AUDIO, {LimitUnit.NEURONS: 1_000})
    assert time.now == 0
    await cadence.reserve(CLOUDFLARE_AUDIO, {LimitUnit.NEURONS: 1})
    assert time.now == DAY


async def test_un_maillon_paye_ne_se_cadence_pas() -> None:
    time = _Time()
    cadence = _cadence(time)

    assert not cadence.paces(PAID)
    for _ in range(3):
        await cadence.reserve(PAID, {LimitUnit.REQUESTS: 1, LimitUnit.TOKENS: 10**9})
    assert cadence.paces(GROQ)
    assert time.slept == []


def test_les_jours_d_une_passe_se_comptent_sur_sa_limite_du_jour_la_plus_courte() -> None:
    cadence = Cadence(load_llm_config())

    # 120 000 jetons à 80 000 par jour, 300 requêtes à 400 par jour : les jetons bornent.
    assert cadence.days(GROQ, {LimitUnit.REQUESTS: 300, LimitUnit.TOKENS: 120_000}) == 1.5
    assert cadence.days(PAID, {LimitUnit.REQUESTS: 300, LimitUnit.TOKENS: 120_000}) == 0


# Le client cadencé


def _call(link: str = GROQ) -> Call:
    return Call(
        link=link,
        system="consigne",
        messages=(Message(Role.USER, (Text("montre-moi le budget"),)),),
        max_output_tokens=200,
        timeout_seconds=5,
    )


async def test_une_minute_depassee_par_ailleurs_se_reessaie_apres_le_delai_demande() -> None:
    time = _Time()
    cadence = _cadence(time)
    model = SimulatedModel({GROQ: [TransientError(retry_after=7), TransientError(), Reply((Text("ok"),))]})

    paced = cadence.pacing(model, max_audio_seconds=0)
    events = [event async for event in paced.stream(_call())]

    assert events[-1].text == "ok"  # type: ignore[union-attr]
    # Sans délai dit, une minute entière.
    assert time.slept == [7, 60]
    assert len(model.sent) == 3


async def test_une_minute_depassee_trop_souvent_arrete_la_passe() -> None:
    time = _Time()
    cadence = _cadence(time)
    model = SimulatedModel({GROQ: [TransientError(retry_after=1) for _ in range(4)]})

    with pytest.raises(TransientError):
        await cadence.pacing(model, max_audio_seconds=0).structure(_call(), _Route)

    assert len(model.sent) == 4


@pytest.mark.parametrize("streamed", [False, True], ids=["structure", "flux"])
async def test_l_usage_rendu_par_le_fournisseur_est_compte(streamed: bool) -> None:
    time = _Time()
    cadence = _cadence(time)
    usage = Usage(input_tokens=5_000, output_tokens=1_000)
    model = SimulatedModel({GROQ: [Reply((Text(ROUTE),), usage)]})
    paced = cadence.pacing(model, max_audio_seconds=0)

    if streamed:
        [event async for event in paced.stream(_call())]
    else:
        await paced.structure(_call(), _Route)

    # 6 000 jetons rendus : un appel de 4 000 attend la minute suivante.
    await cadence.reserve(GROQ, CALL)
    assert time.now == 60
