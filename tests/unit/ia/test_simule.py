"""Le modèle simulé de la CI et la ligne de journal d'un appel (plan 0.5 IA, I3a)."""

import io
import json
import logging
from collections.abc import Iterator

import pytest

from popote_api import journal
from popote_api.ia.adaptateurs.base import (
    AccessDeniedError,
    Call,
    DailyQuotaError,
    Message,
    NoBalanceError,
    RefusalError,
    Reply,
    Result,
    Role,
    SimulatedModel,
    Slow,
    Text,
    TextDelta,
    ToolCall,
    TranscriptionCall,
    TransientError,
    Usage,
    log_call,
    reply,
)

PETIT = "gemini_payant/gemini-3.5-flash-lite"
GRATUIT = "gemini_gratuit/gemini-3.5-flash-lite"
TEMOIN = "Léa-7c1f"


def appel(maillon: str = PETIT, texte: str = "Que manger ce soir ?", delai: float = 5) -> Call:
    return Call(
        link=maillon,
        system="Tu aides à cuisiner.",
        messages=(Message(Role.USER, (Text(texte),)),),
        max_output_tokens=200,
        timeout_seconds=delai,
    )


async def tout_lire(modele: SimulatedModel, demande: Call) -> list[TextDelta | Result]:
    return [evenement async for evenement in modele.stream(demande)]


async def test_le_flux_rend_le_texte_puis_le_resultat_avec_le_maillon_servi_et_l_usage() -> None:
    usage = Usage(input_tokens=120, cached_input_tokens=30, output_tokens=40, thinking_tokens=10)
    modele = SimulatedModel({PETIT: [reply("Une omelette.", usage)]})

    *morceaux, fin = await tout_lire(modele, appel())

    assert "".join(m.text for m in morceaux if isinstance(m, TextDelta)) == "Une omelette."
    assert isinstance(fin, Result)
    assert (fin.link, fin.text, fin.usage) == (PETIT, "Une omelette.", usage)


async def test_la_charge_exacte_envoyee_est_gardee_par_maillon_dans_l_ordre() -> None:
    modele = SimulatedModel({PETIT: [reply("a")], GRATUIT: [reply("b"), reply("c")]})
    premiere, deuxieme, troisieme = appel(GRATUIT, "un"), appel(PETIT, "deux"), appel(GRATUIT, "trois")

    rendus = [(await tout_lire(modele, demande))[-1] for demande in (premiere, deuxieme, troisieme)]

    assert modele.sent == [premiere, deuxieme, troisieme]
    assert [r.text for r in rendus if isinstance(r, Result)] == ["b", "a", "c"]


async def test_un_appel_d_outil_rend_un_bloc_neutre() -> None:
    demande = ToolCall(name="liste_courses", arguments={"semaine": 47})
    modele = SimulatedModel({PETIT: [Reply((demande,))]})

    fin = (await tout_lire(modele, appel()))[-1]

    assert isinstance(fin, Result)
    assert fin.blocks == (demande,)
    assert fin.text == ""


@pytest.mark.parametrize(
    "erreur",
    [
        TransientError(retry_after=20),
        DailyQuotaError(),
        NoBalanceError(),
        AccessDeniedError(),
        RefusalError(),
    ],
    ids=lambda erreur: erreur.code,
)
async def test_une_erreur_ecrite_est_levee_par_le_maillon(erreur: Exception) -> None:
    modele = SimulatedModel({PETIT: [erreur]})

    with pytest.raises(type(erreur)) as levee:
        await tout_lire(modele, appel())

    assert levee.value is erreur
    assert modele.sent == [appel()]


async def test_un_modele_trop_lent_depasse_le_delai_de_l_appel_et_c_est_transitoire() -> None:
    modele = SimulatedModel({PETIT: [Slow(1, reply("trop tard"))]})

    with pytest.raises(TransientError) as levee:
        await tout_lire(modele, appel(delai=0.01))

    assert isinstance(levee.value.__cause__, TimeoutError)


async def test_un_modele_lent_dans_son_delai_repond() -> None:
    modele = SimulatedModel({PETIT: [Slow(0.01, reply("à temps"))]})

    fin = (await tout_lire(modele, appel(delai=1)))[-1]

    assert isinstance(fin, Result) and fin.text == "à temps"


async def test_un_maillon_sans_reponse_ecrite_est_une_faute_du_test() -> None:
    modele = SimulatedModel({PETIT: [reply("une seule")]})
    await tout_lire(modele, appel())

    with pytest.raises(LookupError, match=PETIT):
        await tout_lire(modele, appel())
    with pytest.raises(LookupError, match=GRATUIT):
        await tout_lire(modele, appel(GRATUIT))


async def test_la_transcription_rend_le_texte_et_les_secondes_d_audio() -> None:
    maillon = "groq/whisper-large-v3"
    usage = Usage(audio_seconds=12.5)
    modele = SimulatedModel({maillon: [reply("Deux poireaux.", usage)]})
    demande = TranscriptionCall(link=maillon, audio=b"RIFF", mime_type="audio/wav", timeout_seconds=5)

    resultat = await modele.transcribe(demande)

    assert (resultat.text, resultat.usage) == ("Deux poireaux.", usage)
    assert modele.sent == [demande]


# --- le journal d'un appel --------------------------------------------------------------------------------


@pytest.fixture
def sortie() -> Iterator[io.StringIO]:
    flux = io.StringIO()
    gestionnaire = logging.StreamHandler(flux)
    gestionnaire.setFormatter(journal.Formateur())
    gestionnaire.addFilter(journal.Reduction())
    racine = logging.getLogger()
    racine.addHandler(gestionnaire)
    niveau = racine.level
    racine.setLevel(logging.INFO)
    yield flux
    racine.removeHandler(gestionnaire)
    racine.setLevel(niveau)


async def test_un_appel_servi_se_journalise_par_ses_champs_ia_sans_son_contenu(sortie: io.StringIO) -> None:
    usage = Usage(input_tokens=4_900, cached_input_tokens=100, output_tokens=450, thinking_tokens=300)
    modele = SimulatedModel({PETIT: [reply(f"Bonne idée, {TEMOIN}.", usage)]})
    fin = (await tout_lire(modele, appel(texte=f"Je suis {TEMOIN}")))[-1]
    assert isinstance(fin, Result)

    log_call(
        task="repondre_directe", requested_link=GRATUIT, result=fin, cost_microusd=3_345, duration_ms=812.4
    )

    ligne = json.loads(sortie.getvalue())
    assert TEMOIN not in sortie.getvalue()
    assert {nom: valeur for nom, valeur in ligne.items() if nom.startswith("ia_")} == {
        "ia_task": "repondre_directe",
        "ia_requested_link": GRATUIT,
        "ia_served_link": PETIT,
        "ia_outcome": "ok",
        "ia_input_tokens": 4_900,
        "ia_cached_input_tokens": 100,
        "ia_output_tokens": 450,
        "ia_thinking_tokens": 300,
        "ia_cost_microusd": 3_345,
        "ia_duration_ms": 812.4,
    }


async def test_un_appel_en_echec_se_journalise_par_son_code_sans_le_texte_du_fournisseur(
    sortie: io.StringIO,
) -> None:
    try:
        raise RuntimeError(f"quota dépassé pour {TEMOIN}")
    except RuntimeError as cause:
        erreur = DailyQuotaError()
        erreur.__cause__ = cause

    log_call(task="aiguillage", requested_link=GRATUIT, error=erreur, duration_ms=40.0)

    ligne = json.loads(sortie.getvalue())
    assert TEMOIN not in sortie.getvalue()
    assert ligne["ia_outcome"] == "quota_jour"
    assert "ia_served_link" not in ligne
    assert [entree["type"] for entree in ligne["exception"]] == [
        "popote_api.ia.adaptateurs.base.DailyQuotaError",
        "builtins.RuntimeError",
    ]


# --- les signatures du tour -------------------------------------------------------------------------------


def test_un_resultat_se_rejoue_comme_message_du_modele_avec_ses_signatures() -> None:
    blocs = (Text("Je regarde."), ToolCall("lire_stock", {}))
    resultat = Result(PETIT, blocs, Usage(), signatures=(None, b"signature"))

    assert resultat.as_message() == Message(Role.MODEL, blocs, (None, b"signature"))


def test_une_signature_va_avec_un_bloc() -> None:
    with pytest.raises(ValueError, match="signature"):
        Message(Role.MODEL, (Text("Oui."),), (b"une", b"de trop"))
    with pytest.raises(ValueError, match="signature"):
        Result(PETIT, (Text("Oui."),), Usage(), signatures=(b"une", b"de trop"))


def test_une_signature_ne_s_ecrit_pas_dans_une_trace() -> None:
    assert "secret-du-fournisseur" not in repr(
        Message(Role.MODEL, (Text("Oui."),), (b"secret-du-fournisseur",))
    )
