"""L'adaptateur Cloudflare Workers AI sur un transport HTTP simulé : la requête réellement émise, la photo
revérifiée contre le catalogue, les réponses du fournisseur traduites (plan 0.5 IA, I3c). Aucun appel réel."""

import asyncio
import base64
from typing import Any

import httpx
import pytest
from _reseau_simule import ClosingTransport, Transport
from pydantic import BaseModel, SecretStr

from popote_api.ia.adaptateurs.base import (
    AccessDeniedError,
    Call,
    DailyQuotaError,
    Image,
    InvalidOutputError,
    Message,
    ModelError,
    ModelRemovedError,
    RefusalError,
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
from popote_api.ia.adaptateurs.cloudflare import CloudflareClient, cloudflare_client
from popote_api.ia.config import AiSettings
from popote_api.ia.llm_config import Capability, LlmConfig, ThinkingLevel, load_llm_config

COMPTE = "0123456789abcdef0123456789abcdef"
QWEN = "cloudflare/@cf/qwen/qwen3.8-27b"
WHISPER = "cloudflare/@cf/openai/whisper-large-v3-turbo"
RUN = f"https://api.cloudflare.com/client/v4/accounts/{COMPTE}/ai/run/"
TEMOIN = "temoin-du-fournisseur-5c1e"

USAGE = {
    "prompt_tokens": 120,
    "completion_tokens": 39,
    "total_tokens": 159,
    "prompt_tokens_details": {"cached_tokens": 20},
    "completion_tokens_details": {"reasoning_tokens": 9},
}
USAGE_LU = Usage(input_tokens=100, cached_input_tokens=20, output_tokens=30, thinking_tokens=9)


@pytest.fixture(scope="module")
def configuration() -> LlmConfig:
    return load_llm_config()


def client(transport: Transport, configuration: LlmConfig | None = None) -> CloudflareClient:
    return CloudflareClient(
        COMPTE,
        SecretStr("jeton-workers-ai"),
        configuration or load_llm_config(),
        transport=httpx.MockTransport(transport),
    )


def appel(
    *messages: Message, link: str = QWEN, thinking: ThinkingLevel | None = ThinkingLevel.LOW, **options: Any
) -> Call:
    return Call(
        link=link,
        system="Tu aides le foyer.",
        messages=messages or (Message(Role.USER, (Text("Que cuisiner ?"),)),),
        max_output_tokens=400,
        timeout_seconds=5,
        thinking=thinking,
        **options,
    )


def completion(
    contenu: str | None, *, appels: tuple[tuple[str, str], ...] = (), fin: str | None = "stop"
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
        "model": "@cf/qwen/qwen3.8-27b",
        "choices": [{"index": 0, "finish_reason": fin, "message": message}],
        "usage": USAGE,
    }


def reponse(resultat: object) -> httpx.Response:
    return httpx.Response(200, json={"result": resultat, "success": True, "errors": [], "messages": []})


def erreur(
    statut: int, code: int = 1000, message: str = "Échec", entetes: dict[str, str] | None = None
) -> httpx.Response:
    corps = {
        "result": None,
        "success": False,
        "errors": [{"code": code, "message": f"{message} : {TEMOIN}"}],
        "messages": [],
    }
    return httpx.Response(statut, json=corps, headers=entetes or {})


async def tout(cloudflare: CloudflareClient, call: Call) -> list[TextDelta | Result]:
    return [evenement async for evenement in cloudflare.stream(call)]


class Plat(BaseModel):
    nom: str
    portions: int
    note: str | None = None


# --- la requête émise -------------------------------------------------------------------------------------


async def test_la_requete_emise_garde_les_barres_du_modele_et_porte_les_outils_et_le_plafond() -> None:
    transport = Transport(reponse(completion("Des pâtes.")))
    outil = Tool(
        "lire_stock", "Lit le stock.", {"type": "object", "properties": {"rayon": {"type": "string"}}}
    )

    await tout(client(transport), appel(tools=(outil,)))

    requete = transport.requests[-1]
    # Le SDK 5.9.0 encode les `/` du modèle dans `ai.run`, et Cloudflare ne trouve plus la route.
    assert requete.url.raw_path.decode() == f"/client/v4/accounts/{COMPTE}/ai/run/@cf/qwen/qwen3.8-27b"
    assert str(requete.url) == RUN + "@cf/qwen/qwen3.8-27b"
    assert requete.headers["authorization"] == "Bearer jeton-workers-ai"
    assert "x-auth-key" not in requete.headers
    assert "x-auth-email" not in requete.headers
    assert transport.body == {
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
        "max_tokens": 400,
        "reasoning_effort": "low",
    }


async def test_un_tour_d_outils_rend_chaque_resultat_a_son_appel() -> None:
    transport = Transport(reponse(completion("Voilà.")))
    tour = (
        Message(Role.USER, (Text("Que cuisiner ?"),)),
        Message(Role.MODEL, (Text("Je regarde."), ToolCall("lire_stock", {"rayon": "frais"}))),
        Message(Role.USER, (ToolResult("lire_stock", "3 yaourts"),)),
    )

    await tout(client(transport), appel(*tour))

    _, _, modele, stock = transport.body["messages"]
    assert modele == {
        "role": "assistant",
        "content": "Je regarde.",
        "tool_calls": [
            {
                "id": modele["tool_calls"][0]["id"],
                "type": "function",
                "function": {"name": "lire_stock", "arguments": '{"rayon": "frais"}'},
            }
        ],
    }
    assert stock == {"role": "tool", "tool_call_id": modele["tool_calls"][0]["id"], "content": "3 yaourts"}


@pytest.mark.parametrize("niveau", [ThinkingLevel.LOW, ThinkingLevel.MEDIUM, ThinkingLevel.XHIGH])
async def test_le_niveau_de_reflexion_part_tel_qu_il_est_ecrit(niveau: ThinkingLevel) -> None:
    transport = Transport(reponse(completion("Des pâtes.")))

    await tout(client(transport), appel(thinking=niveau))

    assert transport.body["reasoning_effort"] == niveau.value


# Sans niveau, Qwen réfléchit en `xhigh` : la réflexion mangerait le plafond et les neurones du jour.
@pytest.mark.parametrize("niveau", [None, ThinkingLevel.MINIMAL, ThinkingLevel.HIGH])
async def test_un_niveau_absent_ou_inconnu_du_modele_ne_part_pas(niveau: ThinkingLevel | None) -> None:
    transport = Transport()

    with pytest.raises(ValueError, match="réflexion"):
        await tout(client(transport), appel(thinking=niveau))

    assert transport.requests == []


@pytest.mark.parametrize("maillon", ["groq/qwen/qwen3.8-27b", "cloudflare/@cf/meta/llama-inconnu"])
async def test_un_maillon_hors_du_catalogue_cloudflare_ne_part_pas(maillon: str) -> None:
    transport = Transport()

    with pytest.raises(ValueError, match="cloudflare"):
        await tout(client(transport), appel(link=maillon))

    assert transport.requests == []


async def test_ni_l_adresse_ni_le_jeton_de_l_hote_ne_detournent_la_charge(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CLOUDFLARE_BASE_URL", "https://ailleurs.example")
    # Le jeton de déploiement de l'hôte n'est jamais lu : seul celui de Workers AI part.
    monkeypatch.setenv("CLOUDFLARE_API_TOKEN", "jeton-de-deploiement")
    transport = Transport(reponse(completion("Des pâtes.")))

    await tout(client(transport), appel())

    assert str(transport.requests[-1].url) == RUN + "@cf/qwen/qwen3.8-27b"
    assert transport.requests[-1].headers["authorization"] == "Bearer jeton-workers-ai"


@pytest.mark.parametrize(
    ("variable", "valeur"),
    [
        # Le SDK les envoie avant notre jeton, ou à côté : la charge partirait sur un autre compte.
        ("CLOUDFLARE_API_KEY", "cle-globale"),
        ("CLOUDFLARE_EMAIL", "hote@example.org"),
        ("CLOUDFLARE_API_USER_SERVICE_KEY", "cle-de-service"),
        ("CLOUDFLARE_CUSTOM_HEADERS", "Authorization: Bearer autre-compte"),
    ],
)
def test_une_autorisation_imposee_par_l_hote_empeche_le_client(
    monkeypatch: pytest.MonkeyPatch, configuration: LlmConfig, variable: str, valeur: str
) -> None:
    monkeypatch.setenv(variable, valeur)

    with pytest.raises(RuntimeError, match=variable):
        CloudflareClient(COMPTE, SecretStr("jeton"), configuration)


def test_sans_compte_ni_jeton_pas_de_client(configuration: LlmConfig) -> None:
    assert cloudflare_client(AiSettings(), configuration) is None
    reglages = AiSettings(cloudflare_account_id=COMPTE, cloudflare_ai_token=SecretStr("jeton"))
    assert isinstance(cloudflare_client(reglages, configuration), CloudflareClient)


# --- la photo : seulement vers un modèle qui voit ---------------------------------------------------------

JPEG = b"\xff\xd8photo"
PHOTO = Message(Role.USER, (Text("Qu'y a-t-il dans le frigo ?"), Image(JPEG, "image/jpeg")))


async def test_une_photo_part_en_donnee_jointe_a_cote_de_son_texte() -> None:
    transport = Transport(reponse(completion("Des œufs.")))

    await tout(client(transport), appel(PHOTO))

    assert transport.body["messages"][1] == {
        "role": "user",
        "content": [
            {"type": "text", "text": "Qu'y a-t-il dans le frigo ?"},
            {
                "type": "image_url",
                "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(JPEG).decode()},
            },
        ],
    }


async def test_une_photo_ne_part_jamais_vers_un_modele_sans_vision(configuration: LlmConfig) -> None:
    # Le routeur filtre déjà sur la capacité ; l'adaptateur la revérifie contre le catalogue.
    qwen = configuration.models["@cf/qwen/qwen3.8-27b"]
    aveugle = configuration.model_copy(
        update={
            "models": {
                **configuration.models,
                "@cf/qwen/qwen3.8-27b": qwen.model_copy(
                    update={"capabilities": qwen.capabilities - {Capability.VISION}}
                ),
            }
        }
    )
    for appelle in (lambda c: tout(c, appel(PHOTO)), lambda c: c.structure(appel(PHOTO), Plat)):
        transport = Transport()

        with pytest.raises(ValueError, match="image"):
            await appelle(client(transport, aveugle))

        assert transport.requests == []


async def test_une_photo_dans_un_message_du_modele_ne_part_pas() -> None:
    transport = Transport()
    tour = Message(Role.MODEL, (Image(JPEG, "image/jpeg"),))

    with pytest.raises(ValueError, match="Image"):
        await tout(client(transport), appel(tour))

    assert transport.requests == []


# --- la réponse -------------------------------------------------------------------------------------------


async def test_le_texte_arrive_d_un_bloc_puis_le_resultat_et_son_usage() -> None:
    transport = Transport(reponse(completion("Un gratin de courgettes.")))

    evenements = await tout(client(transport), appel())

    assert evenements == [
        TextDelta("Un gratin de courgettes."),
        Result(QWEN, (Text("Un gratin de courgettes."),), USAGE_LU),
    ]


async def test_les_appels_d_outil_du_modele_sont_rendus_sans_texte_vide() -> None:
    transport = Transport(
        reponse(
            completion(
                None, appels=(("lire_stock", '{"rayon": "frais"}'), ("lire_menu", "")), fin="tool_calls"
            )
        )
    )

    evenements = await tout(client(transport), appel())

    assert evenements == [
        Result(QWEN, (ToolCall("lire_stock", {"rayon": "frais"}), ToolCall("lire_menu", {})), USAGE_LU)
    ]


@pytest.mark.parametrize("arguments", ['{"rayon": ', "[1, 2]"])
async def test_un_appel_d_outil_mal_forme_est_une_sortie_invalide(arguments: str) -> None:
    transport = Transport(reponse(completion(None, appels=(("lire_stock", arguments),), fin="tool_calls")))

    with pytest.raises(InvalidOutputError):
        await tout(client(transport), appel())


async def test_une_reponse_filtree_est_un_refus() -> None:
    transport = Transport(reponse(completion(None, fin="content_filter")))

    with pytest.raises(RefusalError):
        await tout(client(transport), appel())


# --- la sortie structurée ---------------------------------------------------------------------------------


async def test_une_sortie_structuree_part_en_json_strict() -> None:
    transport = Transport(reponse(completion('{"nom": "Gratin", "portions": 4, "note": null}')))

    structure = await client(transport).structure(appel(), Plat)

    assert structure.value == Plat(nom="Gratin", portions=4)
    assert structure.result.usage == USAGE_LU
    assert transport.body["response_format"] == {
        "type": "json_schema",
        "json_schema": {
            "name": "reponse",
            "schema": {
                **Plat.model_json_schema(),
                "additionalProperties": False,
                "required": ["nom", "portions", "note"],
            },
            "strict": True,
        },
    }


@pytest.mark.parametrize("contenu", ['{"nom": "Gratin"}', '{"nom": "Gratin", "portions": 4', None])
async def test_une_sortie_hors_schema_est_refusee_sans_valeur_devinee(contenu: str | None) -> None:
    with pytest.raises(InvalidOutputError):
        await client(Transport(reponse(completion(contenu)))).structure(appel(), Plat)


# --- les erreurs ------------------------------------------------------------------------------------------

QUOTA_DU_JOUR = (
    "You have used up your daily free allocation of 10,000 neurons. Please upgrade to Cloudflare's "
    "Workers Paid plan if you would like to continue usage."
)


@pytest.mark.parametrize(
    ("reponse_http", "attendue"),
    [
        (erreur(429, 3036, QUOTA_DU_JOUR), DailyQuotaError),
        # Hors de la documentation, vu chez d'autres comptes après la remise à zéro.
        (erreur(429, 4006, QUOTA_DU_JOUR.lower()), DailyQuotaError),
        (erreur(400, 4006, "Account limited"), DailyQuotaError),
        (erreur(429, 3036, "Account limited"), DailyQuotaError),
        (erreur(429, 9999, "further operations will fail with an error"), DailyQuotaError),
        (erreur(429, 3040, "Capacity temporarily exceeded, please try again."), TransientError),
        (erreur(401, 10000, "Authentication error"), AccessDeniedError),
        (erreur(403, 5035, "This model requires a Workers Paid plan."), AccessDeniedError),
        (erreur(403, 3023, "Service unavailable for account"), AccessDeniedError),
        (erreur(408, 3007, "Request timeout"), TransientError),
        (erreur(408, 3008, "Request was aborted"), TransientError),
        (erreur(400, 5007, "No such model"), ModelRemovedError),
        (erreur(400, 7000, "No route for that URI"), RequestError),
        (erreur(404, 3042, "The model name is invalid"), ModelRemovedError),
        (erreur(410, 5028, "deprecated"), ModelRemovedError),
        (erreur(413, 3006, "Request is too large"), RequestError),
        (erreur(500), TransientError),
        (erreur(503), TransientError),
        (httpx.Response(502, text=f"<html>{TEMOIN}</html>"), TransientError),
    ],
)
async def test_les_erreurs_du_fournisseur_sont_traduites_sans_son_texte(
    reponse_http: httpx.Response, attendue: type[ModelError]
) -> None:
    for appelle in (
        lambda c: tout(c, appel()),
        lambda c: c.structure(appel(), Plat),
        lambda c: c.transcribe(dictee()),
    ):
        transport = Transport(reponse_http)

        with pytest.raises(ModelError) as levee:
            await appelle(client(transport))

        assert type(levee.value) is attendue
        assert TEMOIN not in str(levee.value)
        assert levee.value.__cause__ is not None


@pytest.mark.parametrize(("valeur", "attendue"), [("2", 2.0), ("0.5", 0.5), ("demain", None), ("-1", None)])
async def test_un_429_dit_quand_reessayer(valeur: str, attendue: float | None) -> None:
    transport = Transport(erreur(429, 3040, "Capacity temporarily exceeded", {"retry-after": valeur}))

    with pytest.raises(TransientError) as levee:
        await tout(client(transport), appel())

    assert levee.value.retry_after == attendue


JSON = {"content-type": "application/json"}


@pytest.mark.parametrize(
    "reponse_http",
    [
        httpx.Response(200, text=f"<html>{TEMOIN}</html>", headers={"content-type": "text/html"}),
        httpx.Response(200, text='{"result": {"choices": [', headers=JSON),
        httpx.Response(200, json={"result": None, "success": False, "errors": [], "messages": []}),
        httpx.Response(200, json=[completion("Un gratin.")]),
        reponse({**completion("Un gratin."), "choices": []}),
        # Coupée : sans raison d'arrêt, ou au plafond de jetons, réflexion comprise.
        reponse(completion("Un gratin", fin=None)),
        reponse(completion("Un gratin", fin="length")),
        reponse(completion(None, fin="length")),
        # Sans usage, les neurones du jour ne se comptent plus.
        reponse({key: value for key, value in completion("Un gratin.").items() if key != "usage"}),
        # Un usage incohérent compterait des jetons négatifs : le coût et les neurones seraient sous-estimés.
        reponse({**completion("Un gratin."), "usage": {**USAGE, "prompt_tokens": 19}}),
        reponse({**completion("Un gratin."), "usage": {**USAGE, "completion_tokens": 8}}),
        # L'ancienne forme de Workers AI : ce modèle rend la forme de chat d'OpenAI.
        reponse({"response": "Un gratin.", "usage": USAGE}),
    ],
)
async def test_une_reponse_illisible_ou_inachevee_est_transitoire(reponse_http: httpx.Response) -> None:
    for appelle in (lambda c: tout(c, appel()), lambda c: c.structure(appel(), Plat)):
        with pytest.raises(TransientError):
            await appelle(client(Transport(reponse_http)))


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


async def test_une_reponse_plus_lente_que_son_delai_est_transitoire() -> None:
    async def lent(_: httpx.Request) -> httpx.Response:
        await asyncio.sleep(1)
        return reponse(completion("Trop tard."))

    cloudflare = CloudflareClient(
        COMPTE, SecretStr("jeton"), load_llm_config(), transport=httpx.MockTransport(lent)
    )

    with pytest.raises(TransientError):
        await tout(
            cloudflare,
            Call(QWEN, "", (), max_output_tokens=10, timeout_seconds=0.1, thinking=ThinkingLevel.LOW),
        )


async def test_fermer_le_client_ferme_ses_connexions(configuration: LlmConfig) -> None:
    transport = ClosingTransport(Transport())
    cloudflare = CloudflareClient(COMPTE, SecretStr("jeton"), configuration, transport=transport)

    await cloudflare.aclose()

    assert transport.closed


# --- la dictée --------------------------------------------------------------------------------------------

SON = b"RIFF-son"


def dictee(link: str = WHISPER) -> TranscriptionCall:
    return TranscriptionCall(link, SON, "audio/wav", timeout_seconds=10)


def transcription() -> dict[str, Any]:
    return {
        "text": "deux poireaux",
        "transcription_info": {"language": "fr", "duration": 12.5, "duration_after_vad": 11.0},
        "word_count": 2,
    }


async def test_la_dictee_envoie_le_son_en_base64_en_francais_et_compte_ses_secondes() -> None:
    transport = Transport(reponse(transcription()))

    resultat = await client(transport).transcribe(dictee())

    assert str(transport.requests[-1].url) == RUN + "@cf/openai/whisper-large-v3-turbo"
    assert transport.body == {"audio": base64.b64encode(SON).decode(), "language": "fr"}
    assert resultat == Result(WHISPER, (Text("deux poireaux"),), Usage(audio_seconds=12.5))


@pytest.mark.parametrize(
    "resultat",
    [
        '{"text": "deux poireaux"}',
        '{"text": "deux poireaux", "transcription_info": {"duration": null}}',
        '{"text": "deux poireaux", "transcription_info": {"duration": "longue"}}',
        '{"text": "deux poireaux", "transcription_info": {"duration": -1}}',
        '{"text": "deux poireaux", "transcription_info": {"duration": Infinity}}',
        '{"transcription_info": {"duration": 12.5}}',
    ],
)
async def test_une_dictee_sans_texte_ni_duree_lisible_est_transitoire(resultat: str) -> None:
    # Sans durée, les neurones du jour ne se comptent plus : la réponse ne sert pas.
    reponse_http = httpx.Response(200, text=f'{{"result": {resultat}, "success": true}}', headers=JSON)

    with pytest.raises(TransientError):
        await client(Transport(reponse_http)).transcribe(dictee())


async def test_une_dictee_vers_un_autre_fournisseur_ne_part_pas() -> None:
    transport = Transport()

    with pytest.raises(ValueError, match="cloudflare"):
        await client(transport).transcribe(dictee("groq/whisper-large-v3-turbo"))

    assert transport.requests == []
