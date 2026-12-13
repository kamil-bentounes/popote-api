"""La mesure de latence de la voix (plan socle 0.6, J4) : ses garde-fous, ses centiles et son plafond.

Aucun appel ne part : les maillons sont des faux qui avancent une horloge écrite d'avance.
"""

import sys
from collections import Counter
from collections.abc import AsyncGenerator, AsyncIterator
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import httpx
import pytest
from pydantic import BaseModel

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "ops"))

import ia_mesure_latence as mesure

from popote_api.ia.adaptateurs.base import (
    AudioChunk,
    Call,
    Result,
    Structured,
    Text,
    TextDelta,
    TranscriptionCall,
    TransientError,
    Usage,
)
from popote_api.ia.config import ProviderTier
from popote_api.ia.llm_config import ChainEntry, LlmConfig, load_llm_config, tier_of
from popote_api.ia.prix import call_cost_microusd, worst_case_microusd

CONFIG = load_llm_config()
DEPENSE = Usage(input_tokens=40, output_tokens=60, audio_seconds=3)
CLIP = b"RIFF un clip de test"


class Horloge:
    def __init__(self) -> None:
        self.secondes = 100.0

    def __call__(self) -> float:
        return self.secondes

    def avance(self, ms: float) -> None:
        self.secondes += ms / 1000


@dataclass
class Maillon:
    """Rend son premier événement après `premier_ms`, puis la fin `reste_ms` plus tard."""

    horloge: Horloge
    premier_ms: list[float]
    reste_ms: float = 500
    echecs: int = 0
    appels: list[Call | TranscriptionCall] = field(default_factory=list)
    tours: Counter[str] = field(default_factory=Counter)

    def _avance(self, link: str) -> float:
        """Chaque maillon reprend `premier_ms` à son début, tour après tour."""
        if self.echecs:
            self.echecs -= 1
            raise TransientError()
        self.tours[link] += 1
        return self.premier_ms[(self.tours[link] - 1) % len(self.premier_ms)]

    async def stream(self, call: Call) -> AsyncIterator[TextDelta | Result]:
        self.appels.append(call)
        self.horloge.avance(self._avance(call.link))
        yield TextDelta("Une")
        self.horloge.avance(self.reste_ms)
        yield TextDelta(" omelette.")
        yield Result(call.link, (Text("Une omelette."),), DEPENSE)

    async def structure[T: BaseModel](self, call: Call, schema: type[T]) -> Structured[T]:
        raise AssertionError("la mesure ne structure rien")

    async def transcribe(self, call: TranscriptionCall) -> Result:
        self.appels.append(call)
        self.horloge.avance(self._avance(call.link))
        return Result(call.link, (Text("une omelette"),), DEPENSE)

    async def speak(self, call: Call) -> AsyncGenerator[AudioChunk | Result]:
        self.appels.append(call)
        self.horloge.avance(self._avance(call.link))
        yield AudioChunk(b"\x00\x01")
        self.horloge.avance(self.reste_ms)
        yield AudioChunk(b"\x02\x03")
        yield Result(call.link, (), DEPENSE)


def maillons(horloge: Horloge, premier_ms: list[float] | None = None) -> dict[ProviderTier, Maillon]:
    return {
        tier: Maillon(horloge, list(premier_ms or [200]))
        for tier in (
            ProviderTier.GEMINI_FREE,
            ProviderTier.GEMINI_PAID,
            ProviderTier.GROQ,
            ProviderTier.CLOUDFLARE,
        )
    }


def chaines(config: LlmConfig) -> list[tuple[str, str]]:
    return [(task, entry.link) for task in mesure.TASKS for entry in config.chains[task]]


async def mesure_tout(
    horloge: Horloge, clients: dict[ProviderTier, Maillon], *, budget_microusd: int = 400_000, tours: int = 3
) -> mesure.Report:
    return await mesure.measure(
        CONFIG,
        dict(clients),
        clip=CLIP,
        clip_type="audio/wav",
        budget_microusd=budget_microusd,
        turns=tours,
        clock=horloge,
    )


def interdit(*_: object, **__: object) -> None:
    raise AssertionError("le garde-fou aurait dû refuser avant de lire les clés")


@pytest.mark.parametrize("reel", [None, "", "0", "oui", "1 "])
def test_sans_l_accord_d_une_passe_reelle_rien_ne_demarre(
    reel: str | None, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    if reel is None:
        monkeypatch.delenv(mesure.REAL_RUN, raising=False)
    else:
        monkeypatch.setenv(mesure.REAL_RUN, reel)
    monkeypatch.setattr(mesure, "build_clients", interdit)

    assert mesure.main(["--budget-usd", "0.40", "--clip", str(tmp_path / "clip.wav")]) == 2
    assert mesure.REAL_RUN in capsys.readouterr().err


@pytest.mark.parametrize(
    "budget",
    [
        [],
        ["--budget-usd", "0"],
        ["--budget-usd", "-1"],
        ["--budget-usd", "0.41"],
        ["--budget-usd", "nan"],
        ["--budget-usd", "inf"],
    ],
)
def test_sans_budget_borne_rien_ne_demarre(
    budget: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(mesure.REAL_RUN, "1")
    monkeypatch.setattr(mesure, "build_clients", interdit)

    with pytest.raises(SystemExit) as sortie:
        mesure.main([*budget, "--clip", str(tmp_path / "clip.wav")])

    assert sortie.value.code == 2


async def test_chaque_maillon_a_ses_tours_et_son_premier_evenement() -> None:
    horloge = Horloge()
    clients = maillons(horloge, [300, 100, 200])

    rapport = await mesure_tout(horloge, clients)

    assert [(ligne.task, ligne.link) for ligne in rapport.lines] == chaines(CONFIG)
    for ligne in rapport.lines:
        # Le premier événement, pas la fin : la suite du flux (500 ms) n'y entre pas.
        assert ligne.durations_ms == [300, 100, 200]
        assert ligne.errors == 0
    assert not rapport.capped


async def test_chaque_maillon_est_appele_comme_le_routeur_l_appellerait() -> None:
    horloge = Horloge()
    clients = maillons(horloge)

    await mesure_tout(horloge, clients, tours=1)

    appels = {appel.link: appel for client in clients.values() for appel in client.appels}
    transcription = appels["groq/whisper-large-v3"]
    assert isinstance(transcription, TranscriptionCall)
    assert (transcription.audio, transcription.mime_type) == (CLIP, "audio/wav")
    assert transcription.timeout_seconds == CONFIG.tasks["transcrire"].timeout_seconds
    voix = appels["gemini_payant/gemini-3.8-flash-tts"]
    assert isinstance(voix, Call)
    assert voix.voice is not None
    reponse = appels["gemini_payant/gemini-4-hydrogen"]
    assert isinstance(reponse, Call)
    assert reponse.max_output_tokens == CONFIG.tasks["repondre_directe"].max_output_tokens
    for appel in appels.values():
        assert type(clients[ProviderTier(tier_of(appel.link))]) is Maillon


def test_p50_et_p95_sont_ceux_du_rang_le_plus_proche() -> None:
    durees = [float(n) for n in range(100, 0, -1)]

    assert (mesure.percentile(durees, 50), mesure.percentile(durees, 95)) == (50, 95)
    assert (mesure.percentile([7.0], 50), mesure.percentile([7.0], 95)) == (7, 7)


async def test_le_rapport_ecrit_p50_et_p95_de_chaque_maillon_et_le_reveil() -> None:
    horloge = Horloge()
    rapport = await mesure_tout(horloge, maillons(horloge, [float(n) for n in range(1, 21)]), tours=20)

    texte = mesure.markdown(rapport, wake_ms=4321.6, day=date(2026, 12, 13))

    assert texte.startswith("# Latence de la voix, 13/12/2026\n")
    assert "| transcrire | groq/whisper-large-v3 | 20 | 10 | 19 | 0 |" in texte
    assert "| parler | gemini_payant/gemini-3.8-flash-lite-tts | 20 | 10 | 19 | 0 |" in texte
    assert "Réveil du conteneur : 4 322 ms" in texte


def payant(horloge: Horloge) -> dict[ProviderTier, Maillon]:
    """Le seul palier payant : chaque appel mesuré coûte."""
    return {ProviderTier.GEMINI_PAID: Maillon(horloge, [200])}


def entree(task: str, link: str) -> ChainEntry:
    return next(entry for entry in CONFIG.chains[task] if entry.link == link)


TRANSCRIPTION_PAYANTE = "gemini_payant/gemini-3.5-transcribe"


async def test_un_appel_en_echec_compte_son_pire_cas_et_n_est_pas_une_duree() -> None:
    horloge = Horloge()
    clients = payant(horloge)
    clients[ProviderTier.GEMINI_PAID].echecs = 1

    rapport = await mesure_tout(horloge, clients, tours=2)

    mesurees = [ligne for ligne in rapport.lines if not ligne.missing_client]
    assert (mesurees[0].link, mesurees[0].durations_ms, mesurees[0].errors) == (
        TRANSCRIPTION_PAYANTE,
        [200],
        1,
    )
    assert rapport.spent_microusd == worst_case_microusd(
        CONFIG, "transcrire", entree("transcrire", TRANSCRIPTION_PAYANTE)
    ) + sum(
        len(ligne.durations_ms) * call_cost_microusd(CONFIG.links[ligne.link], DEPENSE) for ligne in mesurees
    )


async def test_la_mesure_s_arrete_avant_de_depasser_son_budget() -> None:
    horloge = Horloge()
    clients = payant(horloge)
    cout = call_cost_microusd(CONFIG.links[TRANSCRIPTION_PAYANTE], DEPENSE)
    reserve = worst_case_microusd(CONFIG, "transcrire", entree("transcrire", TRANSCRIPTION_PAYANTE))
    assert 0 < cout < reserve
    # De quoi payer deux appels, puis réserver le pire cas du troisième : pas plus.
    budget = 2 * cout + reserve - 1

    rapport = await mesure_tout(horloge, clients, budget_microusd=budget, tours=30)

    assert rapport.capped
    assert len(clients[ProviderTier.GEMINI_PAID].appels) == 2
    assert rapport.spent_microusd == 2 * cout <= budget
    assert mesure.markdown(rapport, wake_ms=None, day=date(2026, 12, 13)).count("Plafond atteint") == 1


async def test_un_palier_sans_cle_est_dit_et_n_est_pas_appele() -> None:
    horloge = Horloge()
    clients = maillons(horloge)
    del clients[ProviderTier.CLOUDFLARE]

    rapport = await mesure_tout(horloge, clients, tours=1)

    sans_cle = [ligne.link for ligne in rapport.lines if ligne.missing_client]
    assert sans_cle == [
        entry.link
        for task in mesure.TASKS
        for entry in CONFIG.chains[task]
        if tier_of(entry.link) == ProviderTier.CLOUDFLARE
    ]
    texte = mesure.markdown(rapport, wake_ms=None, day=date(2026, 12, 13))
    assert "| transcrire | cloudflare/@cf/openai/whisper-large-v3-turbo | sans clé | | | |" in texte
    assert "Réveil du conteneur : non mesuré" in texte


async def test_le_reveil_est_la_duree_de_la_premiere_requete() -> None:
    horloge = Horloge()

    def repond(requete: httpx.Request) -> httpx.Response:
        assert requete.url == "https://essai.example/api/readyz"
        horloge.avance(3456)
        return httpx.Response(200)

    duree = await mesure.wake_ms(
        "https://essai.example/api/readyz", clock=horloge, transport=httpx.MockTransport(repond)
    )

    assert duree == 3456


async def test_un_reveil_qui_ne_repond_pas_200_n_est_pas_une_mesure() -> None:
    with pytest.raises(mesure.WakeFailed):
        await mesure.wake_ms(
            "https://essai.example/api/readyz",
            clock=Horloge(),
            transport=httpx.MockTransport(lambda _: httpx.Response(503)),
        )


def test_la_passe_ecrit_son_rapport_du_jour(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    horloge = Horloge()
    clip = tmp_path / "phrase.wav"
    clip.write_bytes(CLIP)
    monkeypatch.setenv(mesure.REAL_RUN, "1")
    monkeypatch.setattr(mesure, "build_clients", lambda *_: maillons(horloge))
    monkeypatch.setattr(mesure, "today", lambda: date(2026, 12, 13))

    code = mesure.main(
        [
            "--budget-usd",
            "0.40",
            "--clip",
            str(clip),
            "--turns",
            "2",
            "--report-dir",
            str(tmp_path / "rapports"),
        ]
    )

    assert code == 0
    texte = (tmp_path / "rapports" / "latence-2026-12-13.md").read_text(encoding="utf-8")
    # L'horloge de la passe est la vraie : seuls les tours et les colonnes se vérifient ici.
    assert "| Tâche | Maillon | Tours | p50 (ms) | p95 (ms) | Erreurs |" in texte
    assert "| repondre_directe | gemini_payant/gemini-4-hydrogen | 2 |" in texte


def test_un_reveil_manque_arrete_la_passe_avant_tout_appel_payant(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    clip = tmp_path / "phrase.wav"
    clip.write_bytes(CLIP)
    monkeypatch.setenv(mesure.REAL_RUN, "1")
    monkeypatch.setattr(mesure, "build_clients", interdit)

    async def ne_repond_pas(*_: object, **__: object) -> float:
        raise mesure.WakeFailed("la première requête a rendu 503")

    monkeypatch.setattr(mesure, "wake_ms", ne_repond_pas)

    code = mesure.main(
        [
            "--budget-usd",
            "0.40",
            "--clip",
            str(clip),
            "--wake-url",
            "https://essai.example/api/readyz",
            "--report-dir",
            str(tmp_path / "rapports"),
        ]
    )

    assert code == 2
    assert not (tmp_path / "rapports").exists()
