"""Le routeur : sélection, répartition, disjoncteur, une seule couche de reprise (plan 0.5 IA, I17b).

Une ligne du § 6 du routeur par erreur rejouée par le modèle simulé ; la base est un magasin en mémoire qui
garde chaque réservation, règlement, marque et trace. La concurrence et l'absence de transaction pendant
l'appel sont dans `tests/integration/ia/test_routeur_base.py`.
"""

import asyncio
import io
import json
import logging
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
import yaml
from pydantic import BaseModel

from popote_api import journal
from popote_api.ia import maillons, quota
from popote_api.ia.adaptateurs.base import (
    AccessDeniedError,
    AudioChunk,
    Call,
    DailyQuotaError,
    Image,
    InputTooLongError,
    InvalidOutputError,
    Message,
    ModelError,
    ModelRemovedError,
    NoBalanceError,
    RefusalError,
    Remaining,
    Reply,
    RequestError,
    Result,
    Role,
    SimulatedModel,
    Slow,
    SpeechCutError,
    Step,
    Structured,
    Text,
    TextDelta,
    Tool,
    ToolCall,
    TranscriptionCall,
    TransientError,
    Usage,
    reply,
)
from popote_api.ia.alertes import Alert, AlertType
from popote_api.ia.cache import CachedReading, CacheInput, CacheToken, result_fingerprint, result_key
from popote_api.ia.charge import PayloadRefusedError
from popote_api.ia.config import ProviderTier
from popote_api.ia.llm_config import (
    CONFIG_PATH,
    DatedSetting,
    LimitUnit,
    LimitWindow,
    LlmConfig,
    PresetName,
    tier_of,
)
from popote_api.ia.maillons import LinkState, LinkStatus, RecalibrationSource, RouteState
from popote_api.ia.prix import call_cost_microusd, worst_case_microusd
from popote_api.ia.reglage import HouseholdSetting
from popote_api.ia.routeur import (
    Declined,
    Request,
    Restart,
    Router,
    Served,
    Unavailable,
    UnavailableReason,
)
from popote_api.ia.trace import CallTrace, Mode

GRATUIT = "gemini_gratuit/gemini-3.5-flash-lite"
GRATUIT_31 = "gemini_gratuit/gemini-3.1-flash-lite"
PETIT = "gemini_payant/gemini-3.5-flash-lite"
FORT = "gemini_payant/gemini-4-hydrogen"
QWEN = "groq/qwen/qwen3.8-27b"
OSS = "groq/openai/gpt-oss-120b"
CF = "cloudflare/@cf/qwen/qwen3.8-27b"
MAINTENANT = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
FIN_DU_JOUR = datetime(2026, 11, 21, 8, 0, tzinfo=UTC)
TOUR = UUID("00000000-0000-4000-8000-000000000001")
TEMOIN = "Léa"
RAPPORT = "0" * 64
PLAT = '{"nom": "pâtes", "portions": 4}'


class Plat(BaseModel):
    nom: str
    portions: int


def configuration(
    reduits: Mapping[str, set[str]] | None = None, retouche: dict[str, Any] | None = None
) -> LlmConfig:
    """Le catalogue livré, chaque maillon admis (`equivalent`, sauf ceux de `reduits`), retouché au besoin.

    Un maillon admis qui parle a sa voix écrite, comme l'exige le catalogue."""
    donnees = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    reduits = reduits or {}
    parlent = {nom for nom, tache in donnees["tasks"].items() if "voice" in tache["required_capabilities"]}
    donnees["chains"] = {
        tache: [
            {
                **maillon,
                **({"voice": "Sulafat"} if tache in parlent else {}),
                "admission": {
                    "report": RAPPORT,
                    "level": "reduit" if maillon["link"] in reduits.get(tache, set()) else "equivalent",
                    "date": "2026-11-20",
                },
            }
            for maillon in chaine
        ]
        for tache, chaine in donnees["chains"].items()
    }
    for chemin, valeur in (retouche or {}).items():
        *parents, cle = chemin.split(".")
        noeud = donnees
        for parent in parents:
            noeud = noeud[parent]
        noeud[cle] = valeur
    return LlmConfig.model_validate(donnees)


CATALOGUE = configuration()
# `repondre_outils` : seul le payant est équivalent, le gratuit et Cloudflare répondent en mode réduit.
QUALITE_D_ABORD = configuration({"repondre_outils": {GRATUIT, CF}})


def statut(etat: LinkState, *, jusqu_a: datetime | None = None, depuis: datetime | None = None) -> LinkStatus:
    motif = None if etat == LinkState.OK else TransientError.code
    return LinkStatus(etat, jusqu_a, depuis, motif, None, FIN_DU_JOUR)


REPOS = statut(LinkState.REST, jusqu_a=MAINTENANT + timedelta(minutes=5), depuis=MAINTENANT)


@dataclass
class Magasin:
    """La base vue du routeur : ce qu'elle rend se règle par test, ce qu'elle reçoit se garde."""

    etats: dict[str, LinkStatus] = field(default_factory=dict)
    marges: dict[str, Decimal] = field(default_factory=dict)
    coupes: set[str] = field(default_factory=set)
    posees: set[str] = field(default_factory=lambda: {DatedSetting.FREE_GEMINI_ACCEPTED.value})
    pleins: dict[str, maillons.Refused] = field(default_factory=dict)
    refus_payant: quota.Refused | None = None
    refus_de_tout: quota.Refused | None = None
    lectures: int = 0
    reserves_de_maillon: list[str] = field(default_factory=list)
    maillons_ouverts: dict[UUID, str] = field(default_factory=dict)
    maillons_regles: list[tuple[str, dict[LimitUnit, int]]] = field(default_factory=list)
    depenses_demandees: list[int] = field(default_factory=list)
    depenses_ouvertes: dict[UUID, int] = field(default_factory=dict)
    depenses_reglees: list[tuple[int, int]] = field(default_factory=list)
    marques: list[tuple[str, LinkState, datetime | None, str | None]] = field(default_factory=list)
    retablis: list[str] = field(default_factory=list)
    recalages: list[tuple[str, LimitUnit, LimitWindow, int, datetime | None, RecalibrationSource]] = field(
        default_factory=list
    )
    soldes_nuls: int = 0
    traces: list[CallTrace] = field(default_factory=list)
    alertes: list[Alert] = field(default_factory=list)
    surveillances: list[tuple[str, str]] = field(default_factory=list)
    lectures_gardees: dict[tuple[UUID, str], CachedReading] = field(default_factory=dict)
    remplacees: list[str | None] = field(default_factory=list)
    validations: list[tuple[UUID, UUID, CacheToken]] = field(default_factory=list)
    reglage: HouseholdSetting = field(default_factory=HouseholdSetting)
    reglages_lus: list[tuple[UUID, UUID]] = field(default_factory=list)

    async def route_state(self, links: Sequence[str], dated_lines: Sequence[str]) -> RouteState:
        self.lectures += 1
        assert set(DatedSetting) <= set(dated_lines)
        return RouteState(
            now=MAINTENANT,
            links={
                link: self.etats.get(
                    link, LinkStatus(LinkState.OK, None, None, None, self.marges.get(link), FIN_DU_JOUR)
                )
                for link in links
            },
            cut=frozenset(self.coupes),
            posed=frozenset(self.posees) & frozenset(dated_lines),
        )

    async def reserve_link(
        self, link: str, units: Mapping[LimitUnit, int]
    ) -> maillons.Granted | maillons.Refused:
        self.reserves_de_maillon.append(link)
        if link in self.pleins:
            return self.pleins[link]
        reservation = uuid4()
        self.maillons_ouverts[reservation] = link
        return maillons.Granted(reservation)

    async def settle_link(self, link: str, reservation_id: UUID, actual: Mapping[LimitUnit, int]) -> None:
        assert self.maillons_ouverts.pop(reservation_id) == link
        self.maillons_regles.append((link, dict(actual)))

    async def recalibrate(
        self,
        link: str,
        unit: LimitUnit,
        window: LimitWindow,
        remaining: int,
        resets_at: datetime | None,
        source: RecalibrationSource,
    ) -> None:
        self.recalages.append((link, unit, window, remaining, resets_at, source))

    async def mark(self, link: str, state: LinkState, until: datetime | None, reason: str | None) -> None:
        self.marques.append((link, state, until, reason))

    async def restore(self, link: str) -> None:
        self.retablis.append(link)

    async def reserve_spend(
        self, household_id: UUID, person_id: UUID, microusd: int
    ) -> quota.Granted | quota.Refused:
        self.depenses_demandees.append(microusd)
        if self.refus_de_tout is not None:
            return self.refus_de_tout
        if microusd == 0:
            return quota.Granted(None)
        if self.refus_payant is not None:
            return self.refus_payant
        reservation = uuid4()
        self.depenses_ouvertes[reservation] = microusd
        return quota.Granted(reservation)

    async def settle_spend(self, reservation_id: UUID, cost_microusd: int) -> None:
        self.depenses_reglees.append((self.depenses_ouvertes.pop(reservation_id), cost_microusd))

    async def zero_balance(self) -> None:
        self.soldes_nuls += 1

    async def record(self, call: CallTrace) -> None:
        self.traces.append(call)

    async def alert(self, alert: Alert) -> None:
        self.alertes.append(alert)

    async def watch(self, task: str, link: str) -> None:
        self.surveillances.append((task, link))

    async def read_cached(self, household_id: UUID, person_id: UUID, key: str) -> CachedReading | None:
        return self.lectures_gardees.get((household_id, key))

    async def keep_cached(
        self,
        household_id: UUID,
        person_id: UUID,
        key: str,
        task: str,
        reading: CachedReading,
        replacing: str | None,
    ) -> None:
        self.lectures_gardees[household_id, key] = reading
        self.remplacees.append(replacing)

    async def validate_cached(self, household_id: UUID, person_id: UUID, token: CacheToken) -> bool:
        self.validations.append((household_id, person_id, token))
        kept = self.lectures_gardees.get((household_id, token.key))
        return kept is not None and kept.fingerprint == token.fingerprint

    async def household_setting(self, household_id: UUID, person_id: UUID) -> HouseholdSetting:
        self.reglages_lus.append((household_id, person_id))
        return self.reglage

    def tout_est_regle(self) -> bool:
        return not self.maillons_ouverts and not self.depenses_ouvertes

    @property
    def trace(self) -> CallTrace:
        (seule,) = self.traces
        return seule


def demande(
    tache: str = "aider",
    *,
    texte: str = "Que faire avec des poireaux ?",
    photo: bool = False,
    outils: tuple[Tool, ...] = (),
    sante: bool = False,
    garde: str | None = None,
    tour: UUID = TOUR,
    systeme: str = "Tu aides à cuisiner.",
) -> Request:
    blocs: tuple[Text | Image, ...] = (Text(texte),)
    if photo:
        blocs += (Image(b"\xff\xd8photo", "image/jpeg"),)
    return Request(
        graph="assistant",
        node=tache,
        task=tache,
        household_id=uuid4(),
        person_id=uuid4(),
        turn_id=tour,
        system=systeme,
        messages=(Message(Role.USER, blocs),),
        tools=outils,
        member_names=(TEMOIN, "Sam"),
        carries_health_data=sante,
        keep_link=garde,
    )


def routeur(
    modele: Any, magasin: Magasin, config: LlmConfig = CATALOGUE, *, echeance: float | None = None
) -> Router:
    cles = dict.fromkeys(ProviderTier, modele)
    if echeance is None:
        return Router(config, cles, magasin)
    return Router(config, cles, magasin, deadline_seconds=echeance)


def simule(**scripts: list[Step]) -> SimulatedModel:
    return SimulatedModel({LIENS[nom]: etapes for nom, etapes in scripts.items()})


LIENS = {
    "gratuit": GRATUIT,
    "gratuit_31": GRATUIT_31,
    "petit": PETIT,
    "fort": FORT,
    "qwen": QWEN,
    "oss": OSS,
    "cf": CF,
}


def appeles(modele: SimulatedModel) -> list[str]:
    return [appel.link for appel in modele.sent]


def servi(issue: object) -> Served[Any]:
    assert isinstance(issue, Served), issue
    return issue


@pytest.fixture
def sortie() -> Iterator[io.StringIO]:
    flux = io.StringIO()
    gestionnaire = logging.StreamHandler(flux)
    gestionnaire.setFormatter(journal.Formateur())
    gestionnaire.addFilter(journal.Reduction())
    racine = logging.getLogger()
    racine.addHandler(gestionnaire)
    yield flux
    racine.removeHandler(gestionnaire)


def alertes(sortie: io.StringIO) -> list[dict[str, Any]]:
    lignes = [json.loads(ligne) for ligne in sortie.getvalue().splitlines()]
    return [ligne for ligne in lignes if "ia_alert" in ligne]


# --- le chemin sans encombre ---------------------------------------------------------------------------


async def test_un_appel_servi_par_la_tete_regle_le_reel_et_ecrit_une_trace() -> None:
    usage = Usage(input_tokens=1_000, output_tokens=200, thinking_tokens=50)
    modele = simule(petit=[Reply((Text(PLAT),), usage)])
    magasin = Magasin(posees=set())

    issue = servi(await routeur(modele, magasin).structure(demande(), Plat))

    assert issue.value.value == Plat(nom="pâtes", portions=4)
    assert (issue.link, issue.mode, issue.attempts) == (PETIT, Mode.NORMAL, 1)
    cout = call_cost_microusd(CATALOGUE.links[PETIT], usage)
    pire = worst_case_microusd(CATALOGUE, "aider", CATALOGUE.chains["aider"][1])
    assert magasin.maillons_regles == [
        (
            PETIT,
            {
                LimitUnit.REQUESTS: 1,
                LimitUnit.TOKENS: 1_250,
                LimitUnit.AUDIO_SECONDS: 0,
                LimitUnit.NEURONS: 0,
            },
        )
    ]
    assert magasin.depenses_reglees == [(pire, cout)]
    assert magasin.tout_est_regle()
    trace = magasin.trace
    assert (trace.requested_link, trace.served_link, trace.provider, trace.mode) == (
        PETIT,
        PETIT,
        "gemini",
        Mode.NORMAL,
    )
    assert (trace.attempts, trace.fallback_reason, trace.outcome) == (1, None, "ok")
    assert (trace.reserved_microusd, trace.cost_microusd, trace.usage) == (pire, cout, usage)
    assert trace.target_cost_microusd == CATALOGUE.tasks["aider"].target_cost_microusd


async def test_le_maillon_recoit_la_reflexion_et_la_sortie_de_sa_tache() -> None:
    modele = simule(gratuit=[reply(PLAT)])

    await routeur(modele, Magasin()).structure(demande(), Plat)

    (appel,) = modele.sent
    assert isinstance(appel, Call)
    tache = CATALOGUE.tasks["aider"]
    assert (appel.thinking, appel.max_output_tokens, appel.timeout_seconds) == (
        tache.thinking,
        tache.max_output_tokens,
        tache.timeout_seconds,
    )


async def test_le_reste_dit_par_le_fournisseur_recale_le_compteur() -> None:
    reste = Remaining(LimitUnit.TOKENS, LimitWindow.MINUTE, 5_000, 12.0)
    modele = simule(qwen=[Reply((Text("Résumé."),), remaining=(reste,))])
    magasin = Magasin(marges={OSS: Decimal("0.1")})

    servi(await routeur(modele, magasin).complete(demande("resumer")))

    ((maillon, unite, fenetre, valeur, remise, source),) = magasin.recalages
    assert (maillon, unite, fenetre, valeur, source) == (
        QWEN,
        LimitUnit.TOKENS,
        LimitWindow.MINUTE,
        5_000,
        RecalibrationSource.HEADER,
    )
    assert remise is not None
    assert timedelta(seconds=12) <= remise - MAINTENANT < timedelta(seconds=13)


async def test_un_maillon_dont_le_repos_est_echu_se_retablit_apres_un_succes() -> None:
    echu = statut(
        LinkState.REST, jusqu_a=MAINTENANT - timedelta(seconds=1), depuis=MAINTENANT - timedelta(seconds=61)
    )
    modele = simule(gratuit=[reply(PLAT)])
    magasin = Magasin(etats={GRATUIT: echu})

    servi(await routeur(modele, magasin).structure(demande(), Plat))

    assert magasin.retablis == [GRATUIT]


# --- § 6 : une ligne par erreur ------------------------------------------------------------------------


async def test_le_motif_d_un_appel_relance_par_son_noeud_passe_avant_celui_d_un_repli() -> None:
    modele = simule(gratuit=[TransientError()], petit=[reply(PLAT)])
    magasin = Magasin()

    servi(await routeur(modele, magasin).structure(replace(demande(), reason="escalade"), Plat))

    assert magasin.trace.fallback_reason == "escalade"


async def test_un_429_de_minute_met_le_maillon_au_repos_60_s_et_passe_au_suivant() -> None:
    modele = simule(gratuit=[TransientError()], petit=[reply(PLAT)])
    magasin = Magasin()

    issue = servi(await routeur(modele, magasin).structure(demande(), Plat))

    assert (issue.link, issue.attempts) == (PETIT, 2)
    ((maillon, etat, jusqu_a, motif),) = magasin.marques
    assert (maillon, etat, motif) == (GRATUIT, LinkState.REST, "transitoire")
    assert jusqu_a is not None
    assert timedelta(seconds=60) <= jusqu_a - MAINTENANT < timedelta(seconds=61)
    assert (magasin.trace.requested_link, magasin.trace.fallback_reason) == (GRATUIT, "transitoire")
    assert magasin.tout_est_regle()


async def test_le_delai_dit_par_le_fournisseur_fixe_le_repos() -> None:
    modele = simule(gratuit=[TransientError(retry_after=30)], petit=[reply(PLAT)])
    magasin = Magasin()

    await routeur(modele, magasin).structure(demande(), Plat)

    ((_, _, jusqu_a, _),) = magasin.marques
    assert jusqu_a is not None
    assert timedelta(seconds=30) <= jusqu_a - MAINTENANT < timedelta(seconds=31)


@pytest.mark.parametrize(
    ("depuis", "jusqu_a", "repos"),
    [
        # Un repos de 60 s échu : le suivant le double.
        (timedelta(seconds=-70), timedelta(seconds=-10), timedelta(seconds=120)),
        # Le disjoncteur s'arrête à 10 minutes.
        (timedelta(seconds=-400), timedelta(seconds=-10), timedelta(minutes=10)),
        # Un repos échu depuis plus de 10 minutes ne compte plus : la série repart de 60 s.
        (timedelta(minutes=-12), timedelta(minutes=-11), timedelta(seconds=60)),
    ],
    ids=["double", "borne", "serie_finie"],
)
async def test_le_disjoncteur_double_le_repos_jusqu_a_10_minutes(
    depuis: timedelta, jusqu_a: timedelta, repos: timedelta
) -> None:
    echu = statut(LinkState.REST, jusqu_a=MAINTENANT + jusqu_a, depuis=MAINTENANT + depuis)
    modele = simule(gratuit=[TransientError()], petit=[reply(PLAT)])
    magasin = Magasin(etats={GRATUIT: echu})

    await routeur(modele, magasin).structure(demande(), Plat)

    ((_, _, fin, _),) = magasin.marques
    assert fin is not None
    assert repos <= fin - MAINTENANT < repos + timedelta(seconds=1)


async def test_un_maillon_au_repos_est_saute_sans_appel_ni_essai() -> None:
    modele = simule(petit=[reply(PLAT)])
    magasin = Magasin(etats={GRATUIT: REPOS})

    issue = servi(await routeur(modele, magasin).structure(demande(), Plat))

    assert appeles(modele) == [PETIT]
    assert GRATUIT not in magasin.reserves_de_maillon
    assert issue.attempts == 1
    assert magasin.trace.fallback_reason == "repos"


async def test_un_quota_du_jour_epuise_le_maillon_jusqu_a_la_remise_a_zero_et_recale_le_compteur() -> None:
    modele = simule(gratuit=[DailyQuotaError()], petit=[reply(PLAT)])
    magasin = Magasin()

    issue = servi(await routeur(modele, magasin).structure(demande(), Plat))

    assert issue.link == PETIT
    assert issue.mode == Mode.NORMAL
    assert magasin.marques == [(GRATUIT, LinkState.EXHAUSTED, FIN_DU_JOUR, "quota_jour")]
    assert magasin.recalages == [
        (GRATUIT, LimitUnit.REQUESTS, LimitWindow.DAY, 0, FIN_DU_JOUR, RecalibrationSource.TOO_MANY_REQUESTS)
    ]


async def test_un_402_ferme_le_payant_et_repond_en_gratuit_en_mode_reduit() -> None:
    modele = simule(fort=[NoBalanceError()], gratuit=[reply("Voilà.")])
    magasin = Magasin()

    issue = servi(await routeur(modele, magasin, QUALITE_D_ABORD).complete(demande("repondre_outils")))

    assert (issue.link, issue.mode) == (GRATUIT, Mode.REDUCED)
    assert appeles(modele) == [FORT, GRATUIT]
    assert PETIT not in magasin.reserves_de_maillon
    assert magasin.soldes_nuls == 1
    # L'alerte `solde_nul` est celle du solde mis à zéro : la surveillance de l'appel l'ouvre. La dérive se
    # juge sur le maillon demandé, pas sur celui qui a servi.
    assert magasin.surveillances == [("repondre_outils", FORT)]
    assert magasin.tout_est_regle()


async def test_une_cle_gratuite_refusee_retire_le_palier_et_le_payant_repond_dans_le_meme_appel() -> None:
    modele = simule(gratuit=[AccessDeniedError()], petit=[reply(PLAT)])
    magasin = Magasin()

    issue = servi(await routeur(modele, magasin).structure(demande(), Plat))

    assert issue.link == PETIT
    assert sorted(magasin.marques) == [
        (GRATUIT_31, LinkState.RETIRED, None, "acces_refuse"),
        (GRATUIT, LinkState.RETIRED, None, "acces_refuse"),
    ]
    assert magasin.alertes == [Alert(AlertType.FREE_ACCESS_DENIED, "gemini_gratuit")]


async def test_une_cle_payante_refusee_est_une_alerte_et_ferme_le_palier_pour_l_appel() -> None:
    modele = simule(fort=[AccessDeniedError()], gratuit=[reply("Voilà.")])
    magasin = Magasin()

    issue = servi(await routeur(modele, magasin, QUALITE_D_ABORD).complete(demande("repondre_outils")))

    assert (issue.link, issue.mode) == (GRATUIT, Mode.REDUCED)
    assert PETIT not in magasin.reserves_de_maillon
    assert {maillon for maillon, *_ in magasin.marques} == {
        lien for lien in CATALOGUE.links if lien.startswith("gemini_payant/")
    }
    assert magasin.alertes == [Alert(AlertType.PAID_ACCESS_DENIED, "gemini_payant")]


async def test_un_modele_retire_chez_le_fournisseur_retire_son_seul_maillon_et_l_appel_continue() -> None:
    modele = simule(gratuit=[ModelRemovedError()], petit=[reply(PLAT)])
    magasin = Magasin()

    issue = servi(await routeur(modele, magasin).structure(demande(), Plat))

    assert issue.link == PETIT
    assert magasin.marques == [(GRATUIT, LinkState.RETIRED, None, "modele_retire")]
    assert magasin.alertes == [Alert(AlertType.LINK_RETIRED, GRATUIT)]
    assert magasin.trace.fallback_reason == "modele_retire"
    assert magasin.tout_est_regle()


async def test_chaque_appel_au_modele_est_surveille_apres_sa_trace() -> None:
    modele = simule(gratuit=[reply(PLAT)])
    magasin = Magasin()

    await routeur(modele, magasin).structure(demande(), Plat)

    assert magasin.surveillances == [("aider", GRATUIT)]


async def test_un_appel_qui_n_a_appele_aucun_modele_n_est_pas_surveille() -> None:
    magasin = Magasin(coupes={"gemini_gratuit", "gemini_payant", "groq", "cloudflare"})

    await routeur(simule(), magasin).structure(demande(), Plat)

    assert magasin.trace.attempts == 0
    assert magasin.surveillances == []


async def test_un_maillon_retire_n_est_jamais_appele() -> None:
    modele = simule(petit=[reply(PLAT)])
    magasin = Magasin(etats={GRATUIT: statut(LinkState.RETIRED)})

    servi(await routeur(modele, magasin).structure(demande(), Plat))

    assert GRATUIT not in magasin.reserves_de_maillon
    assert magasin.trace.fallback_reason == "retire"


async def test_un_json_invalide_est_repris_une_fois_sur_le_meme_maillon_sans_la_valeur() -> None:
    modele = simule(gratuit=[reply(f'{{"nom": "pâtes", "portions": "{TEMOIN}x"}}'), reply(PLAT)])
    magasin = Magasin()

    issue = servi(await routeur(modele, magasin).structure(demande(), Plat))

    assert (issue.link, issue.attempts) == (GRATUIT, 2)
    premier, second = modele.sent
    assert isinstance(premier, Call) and isinstance(second, Call)
    assert second.messages[: len(premier.messages)] == premier.messages
    correction = second.messages[-1]
    assert correction.role == Role.USER
    assert "portions" in str(correction)
    assert TEMOIN not in str(correction)
    assert magasin.reserves_de_maillon == [GRATUIT, GRATUIT]
    assert magasin.tout_est_regle()


async def test_un_json_invalide_deux_fois_passe_au_maillon_suivant_pour_cet_appel_seulement() -> None:
    modele = simule(gratuit=[reply('{"nom": "pâtes"}'), reply('{"nom": "pâtes"}')], petit=[reply(PLAT)])
    magasin = Magasin()

    issue = servi(await routeur(modele, magasin).structure(demande(), Plat))

    assert (issue.link, issue.attempts) == (PETIT, 3)
    assert magasin.marques == []
    assert magasin.trace.fallback_reason == "sortie_invalide"


async def test_un_payant_tombe_en_cours_d_appel_compte_son_pire_cas() -> None:
    modele = simule(petit=[TransientError()], fort=[reply(PLAT)])
    magasin = Magasin(posees=set())

    await routeur(modele, magasin).structure(demande(), Plat)

    pire = worst_case_microusd(CATALOGUE, "aider", CATALOGUE.chains["aider"][1])
    assert magasin.depenses_reglees[0] == (pire, pire)
    assert magasin.trace.cost_microusd == pire + magasin.depenses_reglees[1][1]


async def test_le_gratuit_ne_passe_le_controle_de_depense_qu_une_fois_par_appel() -> None:
    modele = simule(qwen=[TransientError()], oss=[reply("Résumé.")])
    magasin = Magasin(marges={QWEN: Decimal("0.9"), OSS: Decimal("0.1")})

    servi(await routeur(modele, magasin).complete(demande("resumer")))

    assert appeles(modele) == [QWEN, OSS]
    assert magasin.depenses_demandees == [0]


async def test_une_erreur_transitoire_n_est_pas_reprise_sur_le_meme_maillon() -> None:
    modele = simule(gratuit=[TransientError(), reply(PLAT)], petit=[reply(PLAT)])

    await routeur(modele, Magasin()).structure(demande(), Plat)

    assert appeles(modele) == [GRATUIT, PETIT]


async def test_un_refus_du_modele_n_est_rejoue_par_aucun_autre() -> None:
    modele = simule(gratuit=[RefusalError()], petit=[reply(PLAT)])
    magasin = Magasin()

    issue = await routeur(modele, magasin).structure(demande(), Plat)

    assert issue == Declined("aider")
    assert appeles(modele) == [GRATUIT]
    assert (magasin.trace.outcome, magasin.trace.served_link, magasin.trace.attempts) == ("refus", None, 1)
    assert magasin.tout_est_regle()


async def test_une_requete_invalide_n_est_pas_rejouee() -> None:
    modele = simule(gratuit=[RequestError()], petit=[reply(PLAT)])
    magasin = Magasin()

    with pytest.raises(RequestError):
        await routeur(modele, magasin).structure(demande(), Plat)

    assert appeles(modele) == [GRATUIT]
    assert magasin.trace.outcome == "requete"
    assert magasin.tout_est_regle()


async def test_une_charge_qui_porte_un_prenom_ne_part_vers_aucun_maillon(sortie: io.StringIO) -> None:
    modele = simule(gratuit=[reply(PLAT)], petit=[reply(PLAT)])
    magasin = Magasin()

    with pytest.raises(PayloadRefusedError):
        await routeur(modele, magasin).structure(demande(texte=f"Un plat pour {TEMOIN}"), Plat)

    assert modele.sent == []
    assert magasin.maillons_regles == [(GRATUIT, dict.fromkeys(LimitUnit, 0))]
    assert magasin.trace.outcome == "charge_refusee"
    assert [alerte["ia_alert"] for alerte in alertes(sortie)] == ["charge_refusee"]
    assert TEMOIN not in sortie.getvalue()


async def test_un_appel_trop_lent_est_une_panne_transitoire() -> None:
    modele = Muet()
    magasin = Magasin()
    config = configuration(retouche={"tasks.aider.timeout_seconds": 0.05})

    issue = await routeur(modele, magasin, config).complete(demande())

    assert issue == Unavailable("aider", UnavailableReason.OUTAGE, None)
    assert [etat for _, etat, _, _ in magasin.marques] == [LinkState.REST] * 3


@dataclass
class Muet:
    """Un client qui ne rend jamais la main, même passé le délai de l'appel."""

    async def stream(self, call: Call) -> AsyncIterator[TextDelta | Result]:
        await asyncio.sleep(3_600)
        yield Result(call.link, (), Usage())

    async def structure[T: BaseModel](self, call: Call, schema: type[T]) -> Structured[T]:
        raise AssertionError

    async def transcribe(self, call: TranscriptionCall) -> Result:
        raise AssertionError


# --- l'échéance et les trois essais -------------------------------------------------------------------


async def test_un_essai_dont_le_delai_ne_tient_plus_dans_l_echeance_ne_demarre_pas() -> None:
    config = configuration(retouche={"tasks.aider.timeout_seconds": 0.2})
    modele = simule(gratuit=[Slow(0.15, TransientError())], petit=[reply(PLAT)])

    issue = await routeur(modele, Magasin(), config, echeance=0.3).structure(demande(), Plat)

    assert issue == Unavailable("aider", UnavailableReason.OUTAGE, None)
    assert appeles(modele) == [GRATUIT]


async def test_la_reprise_d_une_sortie_invalide_ne_demarre_pas_hors_de_l_echeance() -> None:
    config = configuration(retouche={"tasks.aider.timeout_seconds": 0.2})
    modele = simule(gratuit=[Slow(0.15, reply("pas du json")), reply(PLAT)], petit=[reply(PLAT)])
    magasin = Magasin()

    issue = await routeur(modele, magasin, config, echeance=0.3).structure(demande(), Plat)

    assert issue == Unavailable("aider", UnavailableReason.OUTAGE, None)
    assert appeles(modele) == [GRATUIT]
    assert magasin.tout_est_regle()


async def test_une_reservation_de_depense_qui_echoue_rend_celle_du_maillon() -> None:
    class Panne(Exception):
        pass

    class MagasinEnPanne(Magasin):
        async def reserve_spend(
            self, household_id: UUID, person_id: UUID, microusd: int
        ) -> quota.Granted | quota.Refused:
            raise Panne()

    magasin = MagasinEnPanne()

    with pytest.raises(Panne):
        await routeur(simule(gratuit=[reply(PLAT)]), magasin).structure(demande(), Plat)

    assert magasin.tout_est_regle()
    assert magasin.maillons_regles == [(GRATUIT, dict.fromkeys(LimitUnit, 0))]


async def test_un_appel_interrompu_regle_ses_reservations_au_pire_cas_puis_laisse_passer_l_erreur() -> None:
    magasin = Magasin(posees=set())
    # Sans réponse écrite, le modèle simulé lève une erreur qui n'est pas celle d'un modèle.
    modele = simule(petit=[])

    with pytest.raises(LookupError):
        await routeur(modele, magasin).complete(demande("aider"))

    assert magasin.tout_est_regle()
    (pire_cas,) = magasin.depenses_demandees
    assert magasin.depenses_reglees == [(pire_cas, pire_cas)]
    ((lien, compte),) = magasin.maillons_regles
    assert (lien, compte[LimitUnit.REQUESTS]) == (PETIT, 1)


async def test_un_appel_annule_par_le_delai_de_la_requete_regle_ses_reservations() -> None:
    magasin = Magasin(posees=set())
    modele = simule(petit=[Slow(10, reply("trop tard"))])

    # Le délai de 25 s de la requête annule l'appel en cours.
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.05):
            await routeur(modele, magasin).complete(demande("aider"))

    assert appeles(modele) == [PETIT]
    assert magasin.tout_est_regle()
    assert len(magasin.depenses_reglees) == 1


async def test_un_appel_essaie_trois_maillons_au_plus() -> None:
    modele = simule(
        qwen=[TransientError()], oss=[TransientError()], gratuit=[TransientError()], petit=[reply("ok")]
    )
    magasin = Magasin()

    issue = await routeur(modele, magasin).complete(demande("resumer"))

    assert issue == Unavailable("resumer", UnavailableReason.OUTAGE, None)
    assert len(modele.sent) == 3
    assert (magasin.trace.attempts, magasin.trace.mode, magasin.trace.outcome) == (
        3,
        Mode.REST,
        "indisponible",
    )


async def test_deux_pannes_du_meme_fournisseur_envoient_le_troisieme_essai_ailleurs() -> None:
    modele = simule(
        fort=[TransientError()], petit=[TransientError()], gratuit=[reply("Voilà.")], cf=[reply("Voilà.")]
    )
    magasin = Magasin(posees={DatedSetting.FREE_GEMINI_ACCEPTED.value})

    issue = servi(await routeur(modele, magasin, QUALITE_D_ABORD).complete(demande("repondre_outils")))

    # Le gratuit de Gemini vient avant Cloudflare dans la chaîne, mais Gemini vient de tomber deux fois.
    assert appeles(modele) == [FORT, PETIT, CF]
    assert issue.link == CF


# --- § 5 : sélection ----------------------------------------------------------------------------------


async def test_le_gratuit_equivalent_passe_devant_le_payant() -> None:
    modele = simule(gratuit=[reply("Voilà.")])

    issue = servi(await routeur(modele, Magasin()).complete(demande("repondre_outils")))

    assert CATALOGUE.chains["repondre_outils"][0].link == FORT
    assert issue.link == GRATUIT


async def test_la_qualite_d_abord_quand_seul_le_payant_est_equivalent() -> None:
    modele = simule(fort=[reply("Voilà.")])

    issue = servi(await routeur(modele, Magasin(), QUALITE_D_ABORD).complete(demande("repondre_outils")))

    assert (issue.link, issue.mode) == (FORT, Mode.NORMAL)


# --- § 11 : le réglage du foyer ------------------------------------------------------------------------


async def test_econome_met_le_payant_en_dernier_meme_derriere_le_mode_reduit() -> None:
    modele = simule(gratuit=[TransientError()], cf=[TransientError()], fort=[reply("Voilà.")])
    magasin = Magasin(reglage=HouseholdSetting(PresetName.THRIFTY))

    issue = servi(await routeur(modele, magasin, QUALITE_D_ABORD).complete(demande("repondre_outils")))

    assert appeles(modele) == [GRATUIT, CF, FORT]
    assert issue.link == FORT


async def test_le_premier_choisi_par_le_foyer_passe_en_tete_et_le_repli_ne_change_pas() -> None:
    modele = simule(fort=[TransientError()], gratuit=[TransientError()], petit=[reply("Voilà.")])
    magasin = Magasin(reglage=HouseholdSetting(firsts={"aider": FORT}))
    requete = demande("aider")

    issue = servi(await routeur(modele, magasin).complete(requete))

    assert appeles(modele) == [FORT, GRATUIT, PETIT]
    assert issue.link == PETIT
    assert magasin.trace.requested_link == FORT
    assert magasin.reglages_lus == [(requete.household_id, requete.person_id)]


async def test_le_premier_du_prereglage_porte_sa_reflexion() -> None:
    modele = simule(fort=[reply("Voilà.")])

    await routeur(modele, Magasin(reglage=HouseholdSetting(PresetName.QUALITY))).complete(
        demande("repondre_directe")
    )

    assert [(appel.link, appel.thinking) for appel in modele.sent] == [(FORT, "medium")]


async def test_un_premier_qui_ne_peut_pas_servir_l_appel_ne_change_rien() -> None:
    # Groq n'est pas dans la chaîne d'`aider` ; Cloudflare n'a pas la vision qu'une photo demande.
    choix = {"aider": QWEN, "repondre_outils": CF}
    modele = simule(gratuit=[reply("Voilà.")], fort=[reply("Voilà.")])
    magasin = Magasin(reglage=HouseholdSetting(firsts=choix))

    await routeur(modele, magasin).complete(demande("aider"))
    await routeur(modele, magasin).complete(demande("repondre_outils", photo=True))

    assert appeles(modele) == [GRATUIT, FORT]


async def test_le_plafond_payant_atteint_laisse_le_gratuit_seul_en_mode_reduit() -> None:
    retour = MAINTENANT + timedelta(hours=18)
    modele = simule(gratuit=[reply("Voilà.")])
    magasin = Magasin(refus_payant=quota.Refused(quota.RefusalCause.DAY, retour))

    issue = servi(await routeur(modele, magasin, QUALITE_D_ABORD).complete(demande("repondre_outils")))

    assert (issue.link, issue.mode) == (GRATUIT, Mode.REDUCED)
    assert appeles(modele) == [GRATUIT]
    # La réservation du maillon refusé par la dépense est rendue ; le second payant n'est même pas réservé.
    assert magasin.reserves_de_maillon == [FORT, GRATUIT]
    assert magasin.maillons_regles[0] == (FORT, dict.fromkeys(LimitUnit, 0))
    assert (magasin.trace.mode, magasin.trace.fallback_reason) == (Mode.REDUCED, "plafond_day")
    assert magasin.tout_est_regle()


async def test_une_chaine_epuisee_rend_indisponible_avec_l_heure_de_retour_la_plus_proche() -> None:
    plus_tot = MAINTENANT + timedelta(hours=2)
    magasin = Magasin(
        etats={
            GRATUIT: statut(LinkState.EXHAUSTED, jusqu_a=FIN_DU_JOUR),
            PETIT: REPOS,
        },
        pleins={FORT: maillons.Refused(maillons.RefusalCause.FULL, plus_tot)},
    )
    modele = simule()

    issue = await routeur(modele, magasin).structure(demande(), Plat)

    assert issue == Unavailable("aider", UnavailableReason.LIMIT, plus_tot)
    assert modele.sent == []
    trace = magasin.trace
    assert (trace.attempts, trace.mode, trace.outcome, trace.served_link) == (
        0,
        Mode.REST,
        "indisponible",
        None,
    )


async def test_le_kill_switch_ne_laisse_partir_aucun_appel() -> None:
    modele = simule(gratuit=[reply(PLAT)])
    magasin = Magasin(refus_de_tout=quota.Refused(quota.RefusalCause.OFF, None))

    issue = await routeur(modele, magasin).structure(demande(), Plat)

    assert issue == Unavailable("aider", UnavailableReason.CUT, None)
    assert modele.sent == []
    assert magasin.tout_est_regle()


async def test_le_garde_fou_par_personne_arrete_l_appel_avec_son_heure() -> None:
    retour = MAINTENANT + timedelta(hours=1)
    modele = simule(gratuit=[reply(PLAT)])
    magasin = Magasin(refus_de_tout=quota.Refused(quota.RefusalCause.PERSON, retour))

    issue = await routeur(modele, magasin).structure(demande(), Plat)

    assert issue == Unavailable("aider", UnavailableReason.LIMIT, retour)
    assert magasin.reserves_de_maillon == [GRATUIT]


@pytest.mark.parametrize("coupe", ["gemini_gratuit", GRATUIT])
async def test_un_palier_ou_un_maillon_coupe_n_est_jamais_appele(coupe: str) -> None:
    modele = simule(gratuit=[reply(PLAT)], petit=[reply(PLAT)])
    magasin = Magasin(coupes={coupe})

    issue = servi(await routeur(modele, magasin).structure(demande(), Plat))

    assert issue.link == PETIT
    assert GRATUIT not in magasin.reserves_de_maillon
    assert magasin.trace.fallback_reason == "coupe"


async def test_le_gratuit_de_gemini_attend_sa_ligne_datee() -> None:
    modele = simule(gratuit=[reply(PLAT)], petit=[reply(PLAT)])
    magasin = Magasin(posees=set())

    issue = servi(await routeur(modele, magasin).structure(demande(), Plat))

    assert issue.link == PETIT
    assert GRATUIT not in magasin.reserves_de_maillon


async def test_une_contrainte_de_sante_n_est_jamais_envoyee_au_gratuit_de_gemini() -> None:
    modele = simule(gratuit=[reply(PLAT)], petit=[reply(PLAT)])
    magasin = Magasin()

    issue = servi(await routeur(modele, magasin).structure(demande(sante=True), Plat))

    assert issue.link == PETIT
    assert GRATUIT not in magasin.reserves_de_maillon


async def test_une_contrainte_de_sante_sans_maillon_d5_libre_n_atteint_pas_le_gratuit() -> None:
    modele = simule(gratuit=[reply(PLAT)])
    magasin = Magasin(etats={PETIT: REPOS, FORT: REPOS})

    issue = await routeur(modele, magasin).structure(demande(sante=True), Plat)

    assert isinstance(issue, Unavailable)
    assert modele.sent == []


async def test_une_photo_ne_va_jamais_au_gratuit_ni_a_un_maillon_sans_vision() -> None:
    modele = simule(
        gratuit=[reply("Voilà.")], qwen=[reply("Voilà.")], oss=[reply("Voilà.")], petit=[reply("Voilà.")]
    )
    magasin = Magasin(etats={PETIT: REPOS, FORT: REPOS})

    issue = await routeur(modele, magasin).complete(demande("repondre_directe", photo=True))

    assert isinstance(issue, Unavailable)
    assert modele.sent == []
    assert magasin.reserves_de_maillon == []


LIBELLE_BANCAIRE = "CB TEMOIN MARCHE"
ANALYSE_DATEE = {DatedSetting.FREE_GEMINI_ACCEPTED.value, DatedSetting.BANK_IMPACT_ASSESSMENT.value}


def tous_les_maillons_repondent() -> SimulatedModel:
    return simule(**{nom: [reply(PLAT)] for nom in LIENS})


async def test_un_libelle_bancaire_attend_l_analyse_d_impact_datee() -> None:
    modele = tous_les_maillons_repondent()

    issue = await routeur(modele, Magasin()).structure(demande("classer_operations"), Plat)

    assert isinstance(issue, Unavailable)
    assert modele.sent == []


async def test_un_libelle_bancaire_part_au_payant_de_google_hors_lot_sans_rien_laisser_dans_la_trace(
    sortie: io.StringIO,
) -> None:
    modele = tous_les_maillons_repondent()
    magasin = Magasin(posees=ANALYSE_DATEE)

    issue = servi(
        await routeur(modele, magasin).structure(demande("classer_operations", texte=LIBELLE_BANCAIRE), Plat)
    )

    # Le premier maillon de la chaîne s'appelle en lot : l'appel en ligne passe au suivant.
    assert issue.link == PETIT
    assert appeles(modele) == [PETIT]
    ecrit = repr(magasin.traces) + sortie.getvalue()
    assert "TEMOIN" not in ecrit
    assert "pâtes" not in ecrit


async def test_un_libelle_bancaire_ne_part_ni_a_groq_ni_a_cloudflare_meme_seuls_libres() -> None:
    modele = tous_les_maillons_repondent()
    magasin = Magasin(posees=ANALYSE_DATEE, coupes={"gemini_payant"})

    issue = await routeur(modele, magasin).structure(demande("classer_operations"), Plat)

    assert isinstance(issue, Unavailable)
    assert modele.sent == []


async def test_le_filtre_de_capacite_tient_meme_si_la_classe_est_ouverte_par_erreur() -> None:
    config = configuration(retouche={"providers.groq.data_classes": ["D0", "D1", "D2"]})
    modele = simule(qwen=[reply("Voilà.")], oss=[reply("Voilà.")])
    magasin = Magasin(etats={PETIT: REPOS, FORT: REPOS})

    await routeur(modele, magasin, config).complete(demande("repondre_directe", photo=True))

    assert modele.sent == []


async def test_aucun_maillon_capable_rend_impossible_sans_toucher_la_base() -> None:
    modele = simule()
    magasin = Magasin()
    clients = {ProviderTier.GROQ: modele}

    issue = await Router(CATALOGUE, clients, magasin).complete(demande("lire_recette_photo", photo=True))

    assert issue == Unavailable("lire_recette_photo", UnavailableReason.IMPOSSIBLE, None)
    assert (magasin.lectures, magasin.traces) == (0, [])


async def test_une_tache_d_exactitude_ne_prend_pas_une_variante_privee_d_une_de_ses_capacites() -> None:
    config = configuration(retouche={"tasks.lire_recette_texte.variants.court.required_capabilities": []})
    modele = simule(qwen=[reply(PLAT)], oss=[reply(PLAT)])
    magasin = Magasin(etats={PETIT: REPOS, FORT: REPOS, CF: REPOS})

    issue = await routeur(modele, magasin, config).structure(demande("lire_recette_texte"), Plat)

    assert isinstance(issue, Unavailable)
    assert modele.sent == []


async def test_une_entree_au_dela_du_plafond_de_la_tache_ne_part_pas() -> None:
    magasin = Magasin()

    with pytest.raises(InputTooLongError):
        await routeur(simule(), magasin).complete(demande(texte="poireau " * 20_000))

    assert magasin.lectures == 0


# --- Groq : la minute, la répartition, la variante -----------------------------------------------------


async def test_groq_est_saute_sans_appel_quand_le_pire_cas_ne_tient_pas_dans_la_minute() -> None:
    modele = simule(qwen=[reply("Résumé.")], oss=[reply("Résumé.")])
    magasin = Magasin(
        marges={QWEN: Decimal("0.9"), OSS: Decimal("0.1")},
        pleins={QWEN: maillons.Refused(maillons.RefusalCause.FULL, MAINTENANT + timedelta(seconds=30))},
    )

    issue = servi(await routeur(modele, magasin).complete(demande("resumer")))

    assert appeles(modele) == [OSS]
    assert (issue.link, issue.attempts) == (OSS, 1)
    assert magasin.trace.fallback_reason == "plein"
    # Un gratuit ne passe qu'une fois le kill switch et le garde-fou par personne.
    assert magasin.depenses_demandees == [0]


async def test_la_charge_va_au_maillon_dont_la_limite_la_plus_proche_est_la_plus_large() -> None:
    modele = simule(qwen=[reply("Résumé.")], oss=[reply("Résumé.")])
    magasin = Magasin(marges={QWEN: Decimal("0.2"), OSS: Decimal("0.9")})

    issue = servi(await routeur(modele, magasin).complete(demande("resumer")))

    assert issue.link == OSS


async def test_a_egalite_la_rotation_suit_le_tour_et_se_rejoue_a_l_identique() -> None:
    async def servi_pour(tour: UUID) -> str:
        modele = simule(qwen=[reply("Résumé.")], oss=[reply("Résumé.")])
        return servi(await routeur(modele, Magasin()).complete(demande("resumer", tour=tour))).link

    tours = [UUID(int=numero) for numero in range(1, 21)]
    servis = [await servi_pour(tour) for tour in tours]

    assert set(servis) == {QWEN, OSS}
    assert [await servi_pour(tour) for tour in tours] == servis


async def test_la_variante_sans_outil_repond_en_mode_reduit_sans_envoyer_d_outil() -> None:
    outil = Tool("lire_stock", "Lit le stock.", {"type": "object"})
    modele = simule(qwen=[reply("Voilà.")], oss=[reply("Voilà.")])
    magasin = Magasin(etats={lien: REPOS for lien in (GRATUIT, GRATUIT_31, PETIT, FORT, CF)})

    issue = servi(await routeur(modele, magasin).complete(demande("repondre_directe", outils=(outil,))))

    assert issue.mode == Mode.REDUCED
    (appel,) = modele.sent
    assert isinstance(appel, Call)
    assert (appel.tools, appel.max_output_tokens) == ((), 600)


async def test_une_entree_trop_longue_pour_la_variante_la_saute_sans_appel() -> None:
    modele = simule(qwen=[reply("Voilà.")], oss=[reply("Voilà.")])
    magasin = Magasin(etats={lien: REPOS for lien in (GRATUIT, GRATUIT_31, PETIT, FORT, CF)})

    issue = await routeur(modele, magasin).complete(demande("repondre_directe", texte="poireau " * 4_000))

    assert isinstance(issue, Unavailable)
    assert modele.sent == []


# --- le tour d'outils garde son maillon ---------------------------------------------------------------


async def test_un_tour_d_outils_garde_son_maillon() -> None:
    modele = simule(gratuit=[reply(PLAT)], petit=[reply(PLAT)])

    issue = servi(await routeur(modele, Magasin()).structure(demande(garde=PETIT), Plat))

    assert issue.link == PETIT
    assert appeles(modele) == [PETIT]


async def test_un_echec_en_cours_de_tour_relance_le_noeud_sans_changer_de_maillon() -> None:
    modele = simule(gratuit=[reply(PLAT)], petit=[TransientError()])
    magasin = Magasin()

    issue = await routeur(modele, magasin).structure(demande(garde=PETIT), Plat)

    assert issue == Restart("aider")
    assert appeles(modele) == [PETIT]
    assert magasin.trace.outcome == "relance"


async def test_un_maillon_garde_indisponible_relance_le_noeud() -> None:
    modele = simule(gratuit=[reply(PLAT)])

    issue = await routeur(modele, Magasin(etats={PETIT: REPOS})).structure(demande(garde=PETIT), Plat)

    assert issue == Restart("aider")
    assert modele.sent == []


# --- le texte -----------------------------------------------------------------------------------------


async def test_une_reponse_vide_est_reprise_comme_une_sortie_invalide() -> None:
    modele = simule(gratuit=[reply("  "), reply("Des poireaux vinaigrette.")])

    issue = servi(await routeur(modele, Magasin()).complete(demande()))

    assert isinstance(issue.value, Result)
    assert (issue.value.text, issue.attempts) == ("Des poireaux vinaigrette.", 2)


async def test_un_appel_d_outil_sans_texte_est_une_reponse() -> None:
    appel_d_outil = ToolCall("lire_stock", {})
    modele = simule(gratuit=[Reply((appel_d_outil,))])

    issue = servi(await routeur(modele, Magasin()).complete(demande()))

    assert issue.value.blocks == (appel_d_outil,)


# ── Le cache de résultats (I17c) ─────────────────────────────────────────────

DU_LIEN = CacheInput(prompt_version="v1", table_version="t1", normalized_input="https://exemple.fr/r\nabc")


class PlatMinute(BaseModel):
    nom: str
    portions: int
    minutes: int = 0


def lecteur() -> SimulatedModel:
    """Chaque maillon de `lire_recette_texte` répond deux fois : seul compte le nombre d'appels."""
    return SimulatedModel(
        {entree.link: [reply(PLAT), reply(PLAT)] for entree in CATALOGUE.chains["lire_recette_texte"]}
    )


async def test_la_meme_lecture_deux_fois_n_appelle_le_modele_qu_une_fois() -> None:
    magasin = Magasin()
    modele = lecteur()
    lecture = demande("lire_recette_texte")
    le_routeur = routeur(modele, magasin)

    premiere = servi(await le_routeur.structure(lecture, Plat, DU_LIEN))
    lectures_de_l_etat = magasin.lectures
    seconde = servi(await le_routeur.structure(lecture, Plat, DU_LIEN))

    assert len(modele.sent) == 1
    assert seconde.value.value == premiere.value.value == Plat(nom="pâtes", portions=4)
    assert (premiere.cached, seconde.cached) == (False, True)
    assert seconde.cache_token == premiere.cache_token
    assert premiere.cache_token == CacheToken(
        result_key("lire_recette_texte", Plat, DU_LIEN), result_fingerprint({"nom": "pâtes", "portions": 4})
    )
    assert (seconde.link, seconde.mode, seconde.attempts) == (premiere.link, premiere.mode, 0)
    # Servie par le cache : ni l'état des maillons, ni une réservation.
    assert magasin.lectures == lectures_de_l_etat
    assert len(magasin.reserves_de_maillon) == 1
    trace = magasin.traces[-1]
    assert (trace.cached, trace.attempts, trace.cost_microusd, trace.reserved_microusd, trace.outcome) == (
        True,
        0,
        0,
        0,
        "ok",
    )
    assert (trace.requested_link, trace.served_link, trace.provider) == (premiere.link, premiere.link, "groq")


@pytest.mark.parametrize(
    ("schema", "entree"),
    [
        (
            Plat,
            CacheInput(prompt_version="v2", table_version="t1", normalized_input=DU_LIEN.normalized_input),
        ),
        (
            Plat,
            CacheInput(prompt_version="v1", table_version="t2", normalized_input=DU_LIEN.normalized_input),
        ),
        (PlatMinute, DU_LIEN),
    ],
    ids=["prompt", "table", "schema"],
)
async def test_un_prompt_une_table_ou_un_schema_changes_rappellent_le_modele(
    schema: type[BaseModel], entree: CacheInput
) -> None:
    modele = lecteur()
    le_routeur = routeur(modele, Magasin())
    lecture = demande("lire_recette_texte")
    servi(await le_routeur.structure(lecture, Plat, DU_LIEN))

    assert not servi(await le_routeur.structure(lecture, schema, entree)).cached
    assert len(modele.sent) == 2


async def test_la_lecture_d_un_foyer_ne_sert_pas_un_autre() -> None:
    modele = lecteur()
    le_routeur = routeur(modele, Magasin())
    servi(await le_routeur.structure(demande("lire_recette_texte"), Plat, DU_LIEN))

    assert not servi(await le_routeur.structure(demande("lire_recette_texte"), Plat, DU_LIEN)).cached
    assert len(modele.sent) == 2


async def test_une_lecture_non_servie_n_est_pas_gardee() -> None:
    magasin = Magasin()
    modele = SimulatedModel(
        {entree.link: [RefusalError()] for entree in CATALOGUE.chains["lire_recette_texte"]}
    )

    issue = await routeur(modele, magasin).structure(demande("lire_recette_texte"), Plat, DU_LIEN)

    assert issue == Declined("lire_recette_texte")
    assert magasin.lectures_gardees == {}


async def test_une_lecture_gardee_qui_ne_suit_plus_son_schema_est_refaite() -> None:
    magasin = Magasin()
    lecture = demande("lire_recette_texte")
    cle = result_key("lire_recette_texte", Plat, DU_LIEN)
    perimee = CachedReading({"nom": "pâtes"}, result_fingerprint({"nom": "pâtes"}), QWEN, Mode.NORMAL)
    magasin.lectures_gardees[lecture.household_id, cle] = perimee
    modele = lecteur()

    issue = servi(await routeur(modele, magasin).structure(lecture, Plat, DU_LIEN))

    assert not issue.cached
    assert len(modele.sent) == 1
    assert magasin.lectures_gardees[lecture.household_id, cle].result == {"nom": "pâtes", "portions": 4}
    # Même validée, la lecture hors de son schéma est celle que la relecture remplace : elle seule.
    assert magasin.remplacees == [perimee.fingerprint]


async def test_une_tache_sans_cache_de_resultat_refuse_une_entree_de_cache() -> None:
    magasin = Magasin()
    modele = lecteur()

    with pytest.raises(ValueError, match="aider"):
        await routeur(modele, magasin).structure(demande("aider"), Plat, DU_LIEN)

    assert (magasin.lectures, modele.sent, magasin.traces) == (0, [], [])


async def test_sans_entree_de_cache_rien_n_est_lu_ni_garde() -> None:
    magasin = Magasin()

    issue = servi(await routeur(lecteur(), magasin).structure(demande("lire_recette_texte"), Plat))

    assert (issue.cached, issue.cache_token, magasin.lectures_gardees) == (False, None, {})


async def test_valider_une_lecture_designe_celle_qui_a_ete_rendue() -> None:
    magasin = Magasin()
    lecture = demande("lire_recette_texte")
    le_routeur = routeur(lecteur(), magasin)
    jeton = servi(await le_routeur.structure(lecture, Plat, DU_LIEN)).cache_token
    assert jeton is not None
    assert magasin.remplacees == [None]

    assert await le_routeur.validate_cached(lecture.household_id, lecture.person_id, jeton)
    assert magasin.validations == [(lecture.household_id, lecture.person_id, jeton)]


# --- la dictée ----------------------------------------------------------------------------------------------

WHISPER = "groq/whisper-large-v3"
SON = b"RIFF-son"


def dictee() -> Request:
    return Request(
        graph="dictee",
        node="transcrire",
        task="transcrire",
        household_id=uuid4(),
        person_id=uuid4(),
        turn_id=TOUR,
        system="",
        messages=(),
        member_names=(TEMOIN, "Sam"),
    )


def retention_nulle_confirmee() -> Magasin:
    return Magasin(posees={DatedSetting.FREE_GEMINI_ACCEPTED.value, DatedSetting.GROQ_ZERO_RETENTION.value})


async def test_la_dictee_part_avec_le_vocabulaire_du_foyer_et_rend_le_texte() -> None:
    modele = SimulatedModel({WHISPER: [Reply((Text("deux poireaux"),), Usage(audio_seconds=10))]})
    magasin = retention_nulle_confirmee()
    vocabulaire = ("poireau", "crème fraîche")

    issue = servi(await routeur(modele, magasin).transcribe(dictee(), SON, "audio/wav", vocabulaire))

    assert issue.value.text == "deux poireaux"
    delai = CATALOGUE.tasks["transcrire"].timeout_seconds
    assert modele.sent == [TranscriptionCall(WHISPER, SON, "audio/wav", delai, vocabulaire)]
    trace = magasin.trace
    assert (trace.task, trace.served_link, trace.outcome, trace.usage.audio_seconds) == (
        "transcrire",
        WHISPER,
        "ok",
        10,
    )


async def test_le_son_ne_part_ni_chez_groq_ni_chez_cloudflare_avant_leur_ligne_datee() -> None:
    chaine = [entree.link for entree in CATALOGUE.chains["transcrire"]]
    modele = SimulatedModel({lien: [TransientError()] for lien in chaine})

    await routeur(modele, Magasin()).transcribe(dictee(), SON, "audio/wav")

    assert appeles(modele)
    assert {tier_of(lien) for lien in appeles(modele)} == {ProviderTier.GEMINI_PAID}


async def test_le_son_ne_part_jamais_au_gratuit_de_gemini_meme_quand_toute_la_chaine_tombe() -> None:
    chaine = [entree.link for entree in CATALOGUE.chains["transcrire"]]
    gratuits = [lien for lien in CATALOGUE.links if tier_of(lien) == ProviderTier.GEMINI_FREE]
    modele = SimulatedModel(
        {
            **{lien: [TransientError()] for lien in chaine},
            **{lien: [reply("jamais")] for lien in gratuits},
        }
    )

    issue = await routeur(modele, Magasin()).transcribe(dictee(), SON, "audio/wav")

    assert issue == Unavailable("transcrire", UnavailableReason.OUTAGE, None)
    assert appeles(modele)
    assert not set(appeles(modele)) & set(gratuits)


async def test_un_vocabulaire_qui_porte_un_prenom_ne_part_vers_aucun_maillon() -> None:
    modele = SimulatedModel({WHISPER: [reply("jamais")]})

    with pytest.raises(PayloadRefusedError):
        await routeur(modele, Magasin()).transcribe(dictee(), SON, "audio/wav", ("gâteau de Léa",))

    assert modele.sent == []


# --- la voix ------------------------------------------------------------------------------------------------

VOIX_LEGERE = "gemini_payant/gemini-3.8-flash-lite-tts"
VOIX_FORTE = "gemini_payant/gemini-3.8-flash-tts"


def parole() -> Request:
    return Request(
        graph="voix",
        node="parler",
        task="parler",
        household_id=uuid4(),
        person_id=uuid4(),
        turn_id=TOUR,
        system="",
        messages=(),
        member_names=(TEMOIN, "Sam"),
    )


async def dit(
    modele: Any, texte: str = "Ce soir, des pâtes.", magasin: Magasin | None = None, **options: Any
) -> tuple[object, list[bytes]]:
    entendu: list[bytes] = []
    issue = await routeur(modele, magasin or Magasin(), **options).speak(
        parole(), texte, lambda morceau: entendu.append(morceau.pcm)
    )
    return issue, entendu


@dataclass
class Coupe:
    """Une voix qui rend un premier morceau de son, puis tombe ou se tait."""

    panne: ModelError | None
    sent: list[Call] = field(default_factory=list)

    async def speak(self, call: Call) -> AsyncIterator[AudioChunk | Result]:
        self.sent.append(call)
        yield AudioChunk(b"Ce soir")
        if self.panne is None:
            await asyncio.sleep(3_600)
        else:
            raise self.panne

    async def stream(self, call: Call) -> AsyncIterator[TextDelta | Result]:
        raise AssertionError
        yield

    async def structure[T: BaseModel](self, call: Call, schema: type[T]) -> Structured[T]:
        raise AssertionError

    async def transcribe(self, call: TranscriptionCall) -> Result:
        raise AssertionError


async def test_la_voix_rend_chaque_morceau_de_la_phrase_seule_avec_la_voix_de_sa_chaine() -> None:
    modele = SimulatedModel({VOIX_LEGERE: [reply("Ce soir, des pâtes.", Usage(output_tokens=40))]})
    magasin = Magasin()

    issue, entendu = await dit(modele, magasin=magasin)

    assert servi(issue).link == VOIX_LEGERE
    assert b"".join(entendu) == "Ce soir, des pâtes.".encode()
    assert len(entendu) > 1
    (appel,) = modele.sent
    assert appel == Call(
        link=VOIX_LEGERE,
        system="",
        messages=(Message(Role.USER, (Text("Ce soir, des pâtes."),)),),
        max_output_tokens=CATALOGUE.tasks["parler"].max_output_tokens,
        timeout_seconds=CATALOGUE.tasks["parler"].timeout_seconds,
        voice="Sulafat",
    )
    assert (magasin.trace.task, magasin.trace.outcome) == ("parler", "ok")
    assert magasin.tout_est_regle()


async def test_une_voix_qui_tombe_avant_son_premier_son_passe_au_maillon_suivant() -> None:
    modele = SimulatedModel({VOIX_LEGERE: [TransientError()], VOIX_FORTE: [reply("Des pâtes.")]})

    issue, entendu = await dit(modele, "Des pâtes.")

    assert servi(issue).link == VOIX_FORTE
    assert b"".join(entendu) == "Des pâtes.".encode()


async def test_une_reponse_sans_son_passe_au_maillon_suivant() -> None:
    modele = SimulatedModel({VOIX_LEGERE: [reply("")], VOIX_FORTE: [reply("Des pâtes.")]})

    issue, _ = await dit(modele, "Des pâtes.")

    assert servi(issue).link == VOIX_FORTE


async def test_une_sortie_invalide_ne_se_reprend_pas_avec_une_correction_que_la_voix_lirait() -> None:
    modele = SimulatedModel(
        {VOIX_LEGERE: [InvalidOutputError("pas de son"), reply("jamais")], VOIX_FORTE: [reply("Des pâtes.")]}
    )

    issue, _ = await dit(modele, "Des pâtes.")

    assert servi(issue).link == VOIX_FORTE
    assert appeles(modele) == [VOIX_LEGERE, VOIX_FORTE]


@pytest.mark.parametrize("panne", [TransientError(), RefusalError()])
async def test_une_voix_coupee_apres_son_premier_son_ne_se_reprend_nulle_part(panne: ModelError) -> None:
    modele = Coupe(panne)
    magasin = Magasin()

    with pytest.raises(SpeechCutError):
        await dit(modele, magasin=magasin)

    assert [appel.link for appel in modele.sent] == [VOIX_LEGERE]
    assert magasin.trace.outcome == SpeechCutError.code
    assert magasin.depenses_reglees == [
        (worst_case_microusd(CATALOGUE, "parler", CATALOGUE.chains["parler"][0]),) * 2
    ]
    assert magasin.tout_est_regle()


async def test_un_delai_depasse_apres_le_premier_son_est_une_coupure() -> None:
    modele = Coupe(None)
    config = configuration(retouche={"tasks.parler.timeout_seconds": 0.05})

    with pytest.raises(SpeechCutError):
        await dit(modele, config=config)

    assert [appel.link for appel in modele.sent] == [VOIX_LEGERE]


async def test_un_delai_depasse_avant_le_premier_son_passe_au_maillon_suivant() -> None:
    modele = SimulatedModel({VOIX_LEGERE: [Slow(1, reply("jamais"))], VOIX_FORTE: [reply("Des pâtes.")]})
    config = configuration(retouche={"tasks.parler.timeout_seconds": 0.05})

    issue, _ = await dit(modele, "Des pâtes.", config=config)

    assert servi(issue).link == VOIX_FORTE


async def test_une_phrase_qui_porte_un_prenom_ne_part_vers_aucune_voix() -> None:
    modele = SimulatedModel({VOIX_LEGERE: [reply("jamais")]})

    with pytest.raises(PayloadRefusedError):
        await dit(modele, f"Bon appétit {TEMOIN}.")

    assert modele.sent == []
