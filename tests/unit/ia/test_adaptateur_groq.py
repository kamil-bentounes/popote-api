"""L'adaptateur Groq sur un transport HTTP simulé : la requête réellement émise, les en-têtes de limite rendus
au routeur et les réponses du fournisseur traduites (plan 0.5 IA, I3c). Aucun appel réel."""

import asyncio
import copy
import json
from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Any

import httpx
import pytest
from _reseau_simule import ClosingTransport, Transport
from pydantic import BaseModel, SecretStr

from popote_api.ia.adaptateurs.base import (
    OUTPUT_CUT,
    AccessDeniedError,
    Call,
    DailyQuotaError,
    Image,
    InputTooLongError,
    InvalidOutputError,
    Message,
    ModelError,
    ModelRemovedError,
    RefusalError,
    Remaining,
    RequestError,
    Result,
    Role,
    Text,
    TextDelta,
    Tool,
    ToolCall,
    ToolResult,
    TranscriptionCall,
    TransientError,
    Usage,
)
from popote_api.ia.adaptateurs.groq import GroqClient, groq_client
from popote_api.ia.config import AiSettings
from popote_api.ia.llm_config import LimitUnit, LimitWindow, ThinkingLevel

QWEN = "groq/qwen/qwen3.8-27b"
WHISPER = "groq/whisper-large-v3-turbo"
TEMOIN = "temoin-du-fournisseur-7f3a"
CHAT = "https://api.groq.com/openai/v1/chat/completions"

LIMITES = {
    "x-ratelimit-limit-requests": "1000",
    "x-ratelimit-remaining-requests": "998",
    "x-ratelimit-reset-requests": "2m59.56s",
    "x-ratelimit-limit-tokens": "8000",
    "x-ratelimit-remaining-tokens": "7841",
    "x-ratelimit-reset-tokens": "7.66s",
}
RESTES = (
    Remaining(LimitUnit.REQUESTS, LimitWindow.DAY, 998, 179.56),
    Remaining(LimitUnit.TOKENS, LimitWindow.MINUTE, 7841, 7.66),
)
USAGE = {
    "prompt_tokens": 120,
    "completion_tokens": 39,
    "total_tokens": 159,
    "prompt_tokens_details": {"cached_tokens": 20},
    "completion_tokens_details": {"reasoning_tokens": 9},
}
USAGE_LU = Usage(input_tokens=100, cached_input_tokens=20, output_tokens=30, thinking_tokens=9)


def client(transport: Transport) -> GroqClient:
    return GroqClient(SecretStr("cle-groq"), transport=httpx.MockTransport(transport))


def appel(*messages: Message, link: str = QWEN, **options: Any) -> Call:
    return Call(
        link=link,
        system="Tu aides le foyer.",
        messages=messages or (Message(Role.USER, (Text("Que cuisiner ?"),)),),
        max_output_tokens=400,
        timeout_seconds=5,
        **options,
    )


def completion(
    contenu: str | None, *, appels: tuple[tuple[str, str], ...] = (), fin: str = "stop"
) -> dict[str, Any]:
    message: dict[str, Any] = {"role": "assistant", "content": contenu}
    if appels:
        message["tool_calls"] = [
            {"id": f"call_{rang}", "type": "function", "function": {"name": nom, "arguments": arguments}}
            for rang, (nom, arguments) in enumerate(appels)
        ]
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 1,
        "model": "qwen/qwen3.8-27b",
        "choices": [{"index": 0, "finish_reason": fin, "message": message}],
        "usage": USAGE,
    }


def reponse(corps: dict[str, Any], entetes: dict[str, str] = LIMITES) -> httpx.Response:
    return httpx.Response(200, json=corps, headers=entetes)


def morceau(delta: dict[str, Any], fin: str | None = None, **extra: Any) -> dict[str, Any]:
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": "qwen/qwen3.8-27b",
        "choices": [{"index": 0, "delta": delta, "finish_reason": fin}],
        **extra,
    }


FIN = morceau({}, "stop", x_groq={"id": "req_1", "usage": USAGE})


def sse(*evenements: dict[str, Any]) -> str:
    return "".join(f"data: {json.dumps(evenement)}\n\n" for evenement in evenements)


def flux(*morceaux: dict[str, Any], entetes: dict[str, str] = LIMITES) -> httpx.Response:
    return httpx.Response(
        200,
        text=sse(*morceaux) + "data: [DONE]\n\n",
        headers={"content-type": "text/event-stream", **entetes},
    )


def erreur(
    statut: int, code: str | None = None, *, message: str = "Échec", entetes: dict[str, str] | None = None
) -> httpx.Response:
    corps = {"error": {"message": f"{message} : {TEMOIN}", "type": "invalid_request_error", "code": code}}
    return httpx.Response(statut, json=corps, headers=entetes or {})


def limite_atteinte(fenetre: str, entetes: dict[str, str] | None = None) -> httpx.Response:
    message = (
        "Rate limit reached for model `qwen/qwen3.8-27b` in organization `org_1` service tier `on_demand` "
        f"on {fenetre}: Limit 1000, Used 1000, Requested 1. Please try again in 7m12.3s."
    )
    return erreur(429, "rate_limit_exceeded", message=message, entetes=entetes)


async def tout(groq: GroqClient, call: Call) -> list[TextDelta | Result]:
    return [evenement async for evenement in groq.stream(call)]


class Plat(BaseModel):
    nom: str
    portions: int
    note: str | None = None


class Menu(BaseModel):
    plats: list[Plat]


# --- la requête émise -------------------------------------------------------------------------------------


async def test_la_requete_emise_porte_les_outils_le_plafond_et_aucune_temperature() -> None:
    transport = Transport(flux(morceau({"content": "Des pâtes."}), FIN))
    outil = Tool(
        "lire_stock", "Lit le stock.", {"type": "object", "properties": {"rayon": {"type": "string"}}}
    )

    await tout(client(transport), appel(tools=(outil,)))

    requete = transport.requests[-1]
    assert str(requete.url) == CHAT
    assert requete.headers["authorization"] == "Bearer cle-groq"
    assert transport.body == {
        "model": "qwen/qwen3.8-27b",
        "messages": [
            {"role": "system", "content": "Tu aides le foyer."},
            {"role": "user", "content": "Que cuisiner ?"},
        ],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "lire_stock",
                    "description": "Lit le stock.",
                    "parameters": {"type": "object", "properties": {"rayon": {"type": "string"}}},
                },
            }
        ],
        "max_completion_tokens": 400,
        "include_reasoning": False,
        "stream": True,
    }


@pytest.mark.parametrize("niveau", [ThinkingLevel.LOW, ThinkingLevel.MEDIUM, ThinkingLevel.HIGH])
async def test_la_reflexion_part_en_effort(niveau: ThinkingLevel) -> None:
    transport = Transport(flux(FIN))

    await tout(client(transport), appel(thinking=niveau))

    assert transport.body["reasoning_effort"] == niveau.value


@pytest.mark.parametrize("niveau", [ThinkingLevel.MINIMAL, ThinkingLevel.XHIGH])
async def test_une_reflexion_que_groq_ne_connait_pas_ne_part_pas(niveau: ThinkingLevel) -> None:
    transport = Transport()

    with pytest.raises(ValueError, match="réflexion"):
        await tout(client(transport), appel(thinking=niveau))

    assert transport.requests == []


async def test_un_maillon_d_un_autre_fournisseur_ne_part_pas() -> None:
    transport = Transport()

    with pytest.raises(ValueError, match="groq"):
        await tout(client(transport), appel(link="cloudflare/@cf/qwen/qwen3.8-27b"))

    assert transport.requests == []


async def test_une_variable_d_environnement_ne_detourne_pas_la_charge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GROQ_BASE_URL", "https://ailleurs.example")
    transport = Transport(flux(FIN))

    await tout(client(transport), appel())

    assert str(transport.requests[-1].url) == CHAT


def test_des_en_tetes_imposes_par_l_hote_empechent_le_client(monkeypatch: pytest.MonkeyPatch) -> None:
    # Le SDK les pose après la clé : un `Authorization` enverrait la charge chez une autre organisation.
    monkeypatch.setenv("GROQ_CUSTOM_HEADERS", "Authorization: Bearer autre-organisation")

    with pytest.raises(RuntimeError, match="GROQ_CUSTOM_HEADERS"):
        GroqClient(SecretStr("cle-groq"))


def test_sans_cle_pas_de_client() -> None:
    assert groq_client(AiSettings()) is None
    assert isinstance(groq_client(AiSettings(groq_api_key=SecretStr("cle"))), GroqClient)


# --- la photo : jamais vers Groq --------------------------------------------------------------------------

PHOTO = Message(Role.USER, (Text("Qu'y a-t-il dans le frigo ?"), Image(b"\xff\xd8photo", "image/jpeg")))


async def test_une_photo_n_est_jamais_envoyee_a_groq() -> None:
    for appelle in (lambda g: tout(g, appel(PHOTO)), lambda g: g.structure(appel(PHOTO), Plat)):
        transport = Transport()

        with pytest.raises(ValueError, match="image"):
            await appelle(client(transport))

        assert transport.requests == []


# --- le tour d'outils -------------------------------------------------------------------------------------


async def test_un_tour_d_outils_rend_chaque_resultat_a_son_appel() -> None:
    transport = Transport(flux(FIN))
    tour = (
        Message(Role.USER, (Text("Que cuisiner ?"),)),
        Message(
            Role.MODEL,
            (Text("Je regarde."), ToolCall("lire_stock", {"rayon": "frais"}), ToolCall("lire_menu", {})),
        ),
        Message(
            Role.USER,
            (ToolResult("lire_menu", "vide"), ToolResult("lire_stock", "3 yaourts"), Text("Et alors ?")),
        ),
    )

    await tout(client(transport), appel(*tour))

    _, _, modele, menu, stock, question = transport.body["messages"]
    stock_id, menu_id = (appel_["id"] for appel_ in modele["tool_calls"])
    assert stock_id != menu_id
    assert modele == {
        "role": "assistant",
        "content": "Je regarde.",
        "tool_calls": [
            {
                "id": stock_id,
                "type": "function",
                "function": {"name": "lire_stock", "arguments": '{"rayon": "frais"}'},
            },
            {"id": menu_id, "type": "function", "function": {"name": "lire_menu", "arguments": "{}"}},
        ],
    }
    assert menu == {"role": "tool", "tool_call_id": menu_id, "content": "vide"}
    assert stock == {"role": "tool", "tool_call_id": stock_id, "content": "3 yaourts"}
    assert question == {"role": "user", "content": "Et alors ?"}


async def test_deux_appels_au_meme_outil_gardent_leur_ordre() -> None:
    transport = Transport(flux(FIN))
    tour = (
        Message(Role.MODEL, (ToolCall("lire_stock", {"rayon": "frais"}), ToolCall("lire_stock", {}))),
        Message(Role.USER, (ToolResult("lire_stock", "3 yaourts"), ToolResult("lire_stock", "tout"))),
    )

    await tout(client(transport), appel(*tour))

    _, modele, premier, second = transport.body["messages"]
    assert [premier["tool_call_id"], second["tool_call_id"]] == [c["id"] for c in modele["tool_calls"]]
    assert modele["content"] is None


async def test_un_resultat_d_outil_sans_son_appel_ne_part_pas() -> None:
    transport = Transport()
    orphelin = Message(Role.USER, (ToolResult("lire_stock", "3 yaourts"),))

    with pytest.raises(ValueError, match="lire_stock"):
        await tout(client(transport), appel(orphelin))

    assert transport.requests == []


# --- le flux ----------------------------------------------------------------------------------------------


async def test_le_texte_arrive_au_fil_de_l_eau_puis_le_resultat_son_usage_et_les_restes() -> None:
    transport = Transport(
        flux(
            morceau({"role": "assistant", "content": "Des "}),
            morceau({"reasoning": "je pense"}),
            morceau({"content": "pâtes."}),
            FIN,
        )
    )

    evenements = await tout(client(transport), appel())

    assert evenements == [
        TextDelta("Des "),
        TextDelta("pâtes."),
        Result(QWEN, (Text("Des pâtes."),), USAGE_LU, remaining=RESTES),
    ]


async def test_un_appel_d_outil_arrive_en_morceaux() -> None:
    transport = Transport(
        flux(
            morceau(
                {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "call_a",
                            "type": "function",
                            "function": {"name": "lire_stock", "arguments": '{"rayon":'},
                        }
                    ]
                }
            ),
            morceau({"tool_calls": [{"index": 0, "function": {"arguments": ' "frais"}'}}]}),
            morceau(
                {
                    "tool_calls": [
                        {"index": 1, "id": "call_b", "function": {"name": "lire_menu", "arguments": ""}}
                    ]
                }
            ),
            morceau({}, "tool_calls"),
        )
    )

    *_, resultat = await tout(client(transport), appel())

    assert isinstance(resultat, Result)
    assert resultat.blocks == (ToolCall("lire_stock", {"rayon": "frais"}), ToolCall("lire_menu", {}))


@pytest.mark.parametrize(
    "fonction",
    [
        {"arguments": "{}"},
        {"name": "lire_stock", "arguments": "{pas du json"},
        {"name": "x", "arguments": "[1]"},
    ],
)
async def test_un_appel_d_outil_mal_forme_est_une_sortie_invalide(fonction: dict[str, Any]) -> None:
    transport = Transport(flux(morceau({"tool_calls": [{"index": 0, "id": "c", "function": fonction}]}), FIN))

    with pytest.raises(InvalidOutputError):
        await tout(client(transport), appel())


async def test_un_filtre_de_contenu_est_un_refus() -> None:
    transport = Transport(flux(morceau({"content": "Je "}), morceau({}, "content_filter")))

    with pytest.raises(RefusalError):
        await tout(client(transport), appel())


async def test_un_texte_coupe_par_le_plafond_de_sortie_est_une_sortie_invalide() -> None:
    transport = Transport(flux(morceau({"content": "Je regarde le budget."}), morceau({}, "length")))

    with pytest.raises(InvalidOutputError) as coupure:
        await tout(client(transport), appel())

    assert coupure.value.feedback == OUTPUT_CUT


@pytest.mark.parametrize(
    ("evenement", "attendue"),
    [
        ({"error": {"message": TEMOIN, "type": "internal_server_error"}}, TransientError),
        (
            {"error": {"message": TEMOIN, "type": "invalid_request_error", "code": "tool_use_failed"}},
            InvalidOutputError,
        ),
        (morceau({}, x_groq={"id": "req_1", "error": TEMOIN}), TransientError),
    ],
)
async def test_une_erreur_au_milieu_du_flux_est_traduite(
    evenement: dict[str, Any], attendue: type[ModelError]
) -> None:
    transport = Transport(flux(morceau({"content": "Des "}), evenement))

    with pytest.raises(ModelError) as levee:
        await tout(client(transport), appel())

    assert type(levee.value) is attendue
    assert TEMOIN not in str(levee.value)


class FluxLent(httpx.AsyncByteStream):
    """Un morceau par seconde ; dit si la réponse a été fermée."""

    def __init__(self) -> None:
        self.ferme = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for texte in ("Des ", "pâtes."):
            yield sse(morceau({"content": texte})).encode()
            await asyncio.sleep(1)

    async def aclose(self) -> None:
        self.ferme = True


def lent(flux_lent: FluxLent) -> Transport:
    return Transport(httpx.Response(200, stream=flux_lent, headers={"content-type": "text/event-stream"}))


async def test_un_flux_plus_long_que_son_delai_est_transitoire_et_sa_reponse_fermee() -> None:
    flux_lent = FluxLent()

    evenements: list[TextDelta | Result] = []
    with pytest.raises(TransientError):
        async for evenement in client(lent(flux_lent)).stream(replace(appel(), timeout_seconds=0.2)):
            evenements.append(evenement)

    assert evenements == [TextDelta("Des ")]
    assert flux_lent.ferme


async def test_un_flux_abandonne_ferme_sa_reponse() -> None:
    flux_lent = FluxLent()
    evenements = client(lent(flux_lent)).stream(appel())

    assert await anext(evenements) == TextDelta("Des ")
    await evenements.aclose()  # type: ignore[attr-defined]

    assert flux_lent.ferme


# --- les restes lus dans les en-têtes ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("entetes", "restes"),
    [
        ({}, ()),
        (
            {"x-ratelimit-remaining-requests": "12", "x-ratelimit-reset-requests": "1h2m3.5s"},
            (Remaining(LimitUnit.REQUESTS, LimitWindow.DAY, 12, 3723.5),),
        ),
        (
            {"x-ratelimit-remaining-tokens": "40", "x-ratelimit-reset-tokens": "250ms"},
            (Remaining(LimitUnit.TOKENS, LimitWindow.MINUTE, 40, 0.25),),
        ),
        (
            {"x-ratelimit-remaining-tokens": "40", "x-ratelimit-reset-tokens": "plus-tard"},
            (Remaining(LimitUnit.TOKENS, LimitWindow.MINUTE, 40, None),),
        ),
        (
            {"x-ratelimit-remaining-tokens": "40", "x-ratelimit-reset-tokens": "7sec"},
            (Remaining(LimitUnit.TOKENS, LimitWindow.MINUTE, 40, None),),
        ),
        (
            {"x-ratelimit-remaining-requests": "3"},
            (Remaining(LimitUnit.REQUESTS, LimitWindow.DAY, 3, None),),
        ),
        ({"x-ratelimit-remaining-tokens": "beaucoup", "x-ratelimit-reset-tokens": "7s"}, ()),
        ({"x-ratelimit-remaining-tokens": "-3"}, ()),
    ],
)
async def test_un_en_tete_absent_ou_illisible_n_empeche_pas_la_reponse(
    entetes: dict[str, str], restes: tuple[Remaining, ...]
) -> None:
    transport = Transport(flux(FIN, entetes=entetes))

    *_, resultat = await tout(client(transport), appel())

    assert isinstance(resultat, Result)
    assert resultat.remaining == restes


# --- la sortie structurée ---------------------------------------------------------------------------------


async def test_une_sortie_structuree_part_en_json_strict_sans_flux_ni_outil() -> None:
    transport = Transport(reponse(completion('{"plats": [{"nom": "Gratin", "portions": 4, "note": null}]}')))

    structure = await client(transport).structure(appel(), Menu)

    assert structure.value == Menu(plats=[Plat(nom="Gratin", portions=4)])
    assert structure.result.usage == USAGE_LU
    assert structure.result.remaining == RESTES
    corps = transport.body
    assert "stream" not in corps
    assert "tools" not in corps
    format_ = corps["response_format"]
    assert format_["type"] == "json_schema"
    assert format_["json_schema"]["strict"] is True
    schema = format_["json_schema"]["schema"]
    assert schema["additionalProperties"] is False
    assert schema["required"] == ["plats"]
    plat = schema["$defs"]["Plat"]
    assert plat["additionalProperties"] is False
    assert plat["required"] == ["nom", "portions", "note"]


async def test_le_schema_strict_ne_touche_pas_le_schema_recu(monkeypatch: pytest.MonkeyPatch) -> None:
    # Pydantic rend un schéma neuf à chaque appel : on fige celui que l'adaptateur reçoit pour le relire.
    recu = Menu.model_json_schema()
    avant = copy.deepcopy(recu)
    monkeypatch.setattr(Menu, "model_json_schema", classmethod(lambda cls: recu))
    transport = Transport(reponse(completion('{"plats": []}')))

    await client(transport).structure(appel(), Menu)

    assert recu == avant


async def test_une_sortie_structuree_et_un_outil_ne_partent_jamais_ensemble() -> None:
    transport = Transport()
    outil = Tool("lire_stock", "Lit le stock.", {"type": "object"})

    with pytest.raises(ValueError, match="outil"):
        await client(transport).structure(appel(tools=(outil,)), Plat)

    assert transport.requests == []


@pytest.mark.parametrize("contenu", ['{"nom": "Gratin"}', '{"nom": "Gratin", "portions": 4', None])
async def test_une_sortie_hors_schema_est_refusee_sans_valeur_devinee(contenu: str | None) -> None:
    transport = Transport(reponse(completion(contenu)))

    with pytest.raises(InvalidOutputError):
        await client(transport).structure(appel(), Plat)


async def test_une_sortie_structuree_filtree_est_un_refus() -> None:
    transport = Transport(reponse(completion(None, fin="content_filter")))

    with pytest.raises(RefusalError):
        await client(transport).structure(appel(), Plat)


# --- les erreurs du fournisseur ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("reponse_http", "attendue"),
    [
        (erreur(401), AccessDeniedError),
        (erreur(403), AccessDeniedError),
        (erreur(400), RequestError),
        (erreur(404, "model_not_found"), ModelRemovedError),
        (erreur(400, "model_decommissioned"), ModelRemovedError),
        (erreur(413), RequestError),
        # Une requête plus grosse que la minute entière : un autre fournisseur la prendrait.
        (erreur(413, "rate_limit_exceeded", message="Request too large: tokens per minute"), TransientError),
        (erreur(422), RequestError),
        (erreur(400, "json_validate_failed"), InvalidOutputError),
        (erreur(400, "tool_use_failed"), InvalidOutputError),
        (limite_atteinte("tokens per minute (TPM)"), TransientError),
        (limite_atteinte("requests per minute (RPM)"), TransientError),
        (limite_atteinte("tokens per day (TPD)"), DailyQuotaError),
        (limite_atteinte("requests per day (RPD)"), DailyQuotaError),
        (erreur(429, entetes={"x-ratelimit-remaining-requests": "0"}), DailyQuotaError),
        (erreur(408), TransientError),
        (erreur(498), TransientError),
        (erreur(500), TransientError),
        (erreur(502), TransientError),
        (erreur(503), TransientError),
        (httpx.Response(500, text=f"<html>{TEMOIN}</html>"), TransientError),
    ],
)
async def test_les_erreurs_du_fournisseur_sont_traduites_sans_son_texte(
    reponse_http: httpx.Response, attendue: type[ModelError]
) -> None:
    for appelle in (lambda g: tout(g, appel()), lambda g: g.structure(appel(), Plat)):
        transport = Transport(reponse_http)

        with pytest.raises(ModelError) as levee:
            await appelle(client(transport))

        assert type(levee.value) is attendue
        assert TEMOIN not in str(levee.value)
        assert levee.value.__cause__ is not None


HTML = {"content-type": "text/html"}
SSE = {"content-type": "text/event-stream"}


@pytest.mark.parametrize(
    "reponse_http",
    [
        httpx.Response(200, text=f"<html>{TEMOIN}</html>", headers=HTML),
        httpx.Response(
            200, text='{"id": "chatcmpl-1", "choices": [', headers={"content-type": "application/json"}
        ),
    ],
)
async def test_une_reponse_illisible_est_transitoire(reponse_http: httpx.Response) -> None:
    for appelle in (lambda g: g.structure(appel(), Plat), lambda g: g.transcribe(dictee())):
        with pytest.raises(TransientError):
            await appelle(client(Transport(reponse_http)))


@pytest.mark.parametrize(
    "reponse_http",
    [
        httpx.Response(200, text=f"<html>{TEMOIN}</html>", headers=HTML),
        httpx.Response(200, text="data: {tronqu\n\n", headers=SSE),
        # Coupé avant sa fin : ni raison d'arrêt, ni usage, ni `[DONE]`.
        httpx.Response(200, text=sse(morceau({"content": "Un gratin"})), headers=SSE),
    ],
)
async def test_un_flux_illisible_ou_inacheve_est_transitoire(reponse_http: httpx.Response) -> None:
    with pytest.raises(TransientError):
        await tout(client(Transport(reponse_http)), appel())


@pytest.mark.parametrize(
    ("valeur", "attendue"), [("2", 2.0), ("0.5", 0.5), ("demain", None), ("-1", None), ("nan", None)]
)
async def test_un_429_dit_quand_reessayer(valeur: str, attendue: float | None) -> None:
    transport = Transport(limite_atteinte("tokens per minute (TPM)", {"retry-after": valeur}))

    with pytest.raises(TransientError) as levee:
        await tout(client(transport), appel())

    assert levee.value.retry_after == attendue


async def test_un_seul_essai_la_reprise_est_au_routeur() -> None:
    transport = Transport(erreur(503), reponse(completion('{"nom": "Gratin", "portions": 4}')))

    with pytest.raises(TransientError):
        await client(transport).structure(appel(), Plat)

    assert len(transport.requests) == 1


@pytest.mark.parametrize("panne", [httpx.ReadTimeout("lent"), httpx.ConnectError("coupé")])
async def test_une_panne_du_reseau_est_transitoire(panne: Exception) -> None:
    transport = Transport(panne)

    with pytest.raises(TransientError):
        await tout(client(transport), appel())

    assert len(transport.requests) == 1


async def test_fermer_le_client_ferme_ses_connexions() -> None:
    transport = ClosingTransport(Transport())
    groq = GroqClient(SecretStr("cle"), transport=transport)

    await groq.aclose()

    assert transport.closed


# --- la dictée --------------------------------------------------------------------------------------------


def dictee(son: bytes = b"RIFF-son") -> TranscriptionCall:
    return TranscriptionCall(WHISPER, son, "audio/wav", timeout_seconds=10)


async def test_la_dictee_envoie_le_son_en_francais_et_compte_ses_secondes() -> None:
    transport = Transport(reponse({"text": "deux poireaux", "duration": 12.5, "segments": []}))

    resultat = await client(transport).transcribe(dictee())

    assert resultat == Result(WHISPER, (Text("deux poireaux"),), Usage(audio_seconds=12.5), remaining=RESTES)
    requete = transport.requests[-1]
    assert str(requete.url) == "https://api.groq.com/openai/v1/audio/transcriptions"
    corps = requete.content
    assert b"RIFF-son" in corps
    for champ, valeur in (
        ("model", b"whisper-large-v3-turbo"),
        ("language", b"fr"),
        ("response_format", b"verbose_json"),
    ):
        assert f'name="{champ}"\r\n\r\n'.encode() + valeur in corps


@pytest.mark.parametrize("duree", [3.2, None, "longue"])
async def test_une_dictee_courte_ou_sans_duree_compte_les_dix_secondes_facturees(duree: object) -> None:
    transport = Transport(reponse({"text": "oui", "duration": duree}))

    resultat = await client(transport).transcribe(dictee())

    assert resultat.usage.audio_seconds == 10


async def test_un_son_de_plus_de_25_mo_ne_part_pas() -> None:
    transport = Transport()

    with pytest.raises(InputTooLongError):
        await client(transport).transcribe(dictee(b"0" * (25 * 1024 * 1024 + 1)))

    assert transport.requests == []


async def test_une_erreur_de_dictee_est_traduite() -> None:
    transport = Transport(limite_atteinte("audio seconds per day (ASD)"))

    with pytest.raises(DailyQuotaError):
        await client(transport).transcribe(dictee())
