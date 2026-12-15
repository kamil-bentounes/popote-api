"""L'adaptateur Gemini sur un transport HTTP simulé : la requête réellement émise et les réponses du
fournisseur traduites (plan 0.5 IA, I3e). Aucun appel réel."""

import asyncio
import base64
import contextlib
import json
from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Any

import httpx
import pytest
from _reseau_simule import ClosingTransport, Transport
from pydantic import BaseModel, Field, SecretStr

from popote_api.ia.adaptateurs.base import (
    OUTPUT_CUT,
    AccessDeniedError,
    AudioChunk,
    Call,
    DailyQuotaError,
    Image,
    InvalidOutputError,
    Message,
    ModelError,
    ModelRemovedError,
    NoBalanceError,
    RefusalError,
    RequestError,
    Result,
    Role,
    SpeechCutError,
    Text,
    TextDelta,
    Tool,
    ToolCall,
    ToolResult,
    TranscriptionCall,
    TransientError,
    Usage,
)
from popote_api.ia.adaptateurs.gemini import EmbeddingUse, GeminiClient, gemini_clients, request_config
from popote_api.ia.config import AiSettings, ProviderTier
from popote_api.ia.llm_config import ThinkingLevel

PAYANT = "gemini_payant/gemini-3.5-flash-lite"
GRATUIT = "gemini_gratuit/gemini-3.5-flash-lite"
TEMOIN = "temoin-du-fournisseur-7f3a"
SIGNATURE = b"signature-opaque"


def client(transport: Transport, tier: ProviderTier = ProviderTier.GEMINI_PAID) -> GeminiClient:
    return GeminiClient(
        tier,
        SecretStr(f"cle-{tier}"),
        transport=httpx.MockTransport(transport),
    )


def appel(*messages: Message, link: str = PAYANT, **options: Any) -> Call:
    return Call(
        link=link,
        system="Tu aides le foyer.",
        messages=messages or (Message(Role.USER, (Text("Que cuisiner ?"),)),),
        max_output_tokens=400,
        timeout_seconds=5,
        **options,
    )


def candidat(*parts: dict[str, Any], fin: str | None = "STOP") -> dict[str, Any]:
    candidate: dict[str, Any] = {"content": {"role": "model", "parts": list(parts)}}
    if fin:
        candidate["finishReason"] = fin
    return candidate


USAGE = {
    "promptTokenCount": 120,
    "cachedContentTokenCount": 20,
    "candidatesTokenCount": 30,
    "thoughtsTokenCount": 9,
}


def reponse(
    *parts: dict[str, Any], usage: dict[str, Any] = USAGE, fin: str | None = "STOP"
) -> httpx.Response:
    return httpx.Response(200, json={"candidates": [candidat(*parts, fin=fin)], "usageMetadata": usage})


def flux(*morceaux: dict[str, Any]) -> httpx.Response:
    corps = "".join(f"data: {json.dumps(morceau)}\r\n\r\n" for morceau in morceaux)
    return httpx.Response(200, text=corps, headers={"content-type": "text/event-stream"})


def erreur(code: int, statut: str, *details: dict[str, Any]) -> httpx.Response:
    message = f"Échec : {TEMOIN}"
    return httpx.Response(
        code, json={"error": {"code": code, "message": message, "status": statut, "details": list(details)}}
    )


def quota(identifiant: str, metrique: str) -> dict[str, Any]:
    return {
        "@type": "type.googleapis.com/google.rpc.QuotaFailure",
        "violations": [{"quotaMetric": metrique, "quotaId": identifiant}],
    }


CLE_INVALIDE = {"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "API_KEY_INVALID"}
RETRY_37 = {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "37s"}


async def tout(client: GeminiClient, call: Call) -> list[TextDelta | Result]:
    return [evenement async for evenement in client.stream(call)]


# --- la requête émise -------------------------------------------------------------------------------------


@pytest.mark.parametrize(("tache", "annonce"), [(5, "10"), (10, "10"), (20, "20")])
async def test_le_delai_annonce_ne_descend_jamais_sous_le_minimum_de_google(tache: int, annonce: str) -> None:
    transport = Transport(flux({"candidates": [candidat({"text": "Des pâtes."})], "usageMetadata": USAGE}))

    await tout(client(transport), replace(appel(), timeout_seconds=tache))

    assert transport.requests[0].headers["x-server-timeout"] == annonce


async def test_la_requete_emise_porte_la_reflexion_les_outils_et_aucune_temperature() -> None:
    transport = Transport(flux({"candidates": [candidat({"text": "Des pâtes."})], "usageMetadata": USAGE}))
    outil = Tool(
        "lire_stock", "Lit le stock.", {"type": "object", "properties": {"rayon": {"type": "string"}}}
    )

    await tout(client(transport), appel(thinking=ThinkingLevel.LOW, tools=(outil,)))

    requete = transport.requests[0]
    assert requete.url.path == "/v1beta/models/gemini-3.5-flash-lite:streamGenerateContent"
    assert requete.headers["x-goog-api-key"] == "cle-gemini_payant"
    corps = transport.body
    assert corps["systemInstruction"]["parts"] == [{"text": "Tu aides le foyer."}]
    assert corps["contents"] == [{"role": "user", "parts": [{"text": "Que cuisiner ?"}]}]
    assert corps["generationConfig"]["maxOutputTokens"] == 400
    assert corps["generationConfig"]["thinkingConfig"] == {"thinking_level": "LOW"}
    assert "temperature" not in json.dumps(corps)
    declaration = corps["tools"][0]["functionDeclarations"][0]
    assert (declaration["name"], declaration["description"]) == ("lire_stock", "Lit le stock.")
    assert declaration["parameters_json_schema"] == outil.parameters


async def test_une_reflexion_que_le_sdk_ne_connait_pas_encore_part_telle_quelle() -> None:
    transport = Transport(flux({"candidates": [candidat({"text": "Oui."})]}))

    await tout(client(transport), appel(thinking=ThinkingLevel.XHIGH))

    assert transport.body["generationConfig"]["thinkingConfig"] == {"thinking_level": "XHIGH"}


async def test_sans_niveau_de_reflexion_la_requete_n_en_dit_rien() -> None:
    transport = Transport(flux({"candidates": [candidat({"text": "Oui."})]}))

    await tout(client(transport), appel())

    assert "thinkingConfig" not in transport.body.get("generationConfig", {})


def test_la_boucle_d_outils_est_la_notre() -> None:
    config = request_config(appel())

    assert config.automatic_function_calling is not None
    assert config.automatic_function_calling.disable is True


async def test_chaque_palier_parle_avec_sa_cle() -> None:
    transport = Transport(flux({"candidates": [candidat({"text": "Oui."})]}))

    await tout(client(transport, ProviderTier.GEMINI_FREE), appel(link=GRATUIT))

    assert transport.requests[0].headers["x-goog-api-key"] == "cle-gemini_gratuit"


async def test_un_maillon_d_un_autre_palier_est_une_erreur_de_programmation() -> None:
    with pytest.raises(ValueError, match="palier"):
        await tout(client(Transport()), appel(link=GRATUIT))


def test_un_client_par_palier_qui_a_sa_cle() -> None:
    clients = gemini_clients(AiSettings(gemini_api_key_payant=SecretStr("payante"), _env_file=None))  # type: ignore[call-arg]

    assert list(clients) == [ProviderTier.GEMINI_PAID]


# --- le flux et l'usage -----------------------------------------------------------------------------------


async def test_le_texte_arrive_au_fil_de_l_eau_puis_le_resultat_et_son_usage() -> None:
    transport = Transport(
        flux(
            {"candidates": [candidat({"text": "Des "}, fin=None)]},
            {"candidates": [candidat({"text": "pâtes."})], "usageMetadata": USAGE},
        )
    )

    evenements = await tout(client(transport), appel())

    assert evenements[:2] == [TextDelta("Des "), TextDelta("pâtes.")]
    resultat = evenements[-1]
    assert isinstance(resultat, Result)
    assert (resultat.link, resultat.text) == (PAYANT, "Des pâtes.")
    assert resultat.usage == Usage(
        input_tokens=100, cached_input_tokens=20, output_tokens=30, thinking_tokens=9
    )


async def test_une_pensee_n_est_jamais_rendue() -> None:
    transport = Transport(
        flux({"candidates": [candidat({"text": "je réfléchis", "thought": True}, {"text": "Oui."})]})
    )

    evenements = await tout(client(transport), appel())

    assert evenements[0] == TextDelta("Oui.")
    assert isinstance(evenements[-1], Result) and evenements[-1].text == "Oui."


# --- le tour d'outils -------------------------------------------------------------------------------------


async def test_un_tour_d_outils_renvoie_les_parts_du_modele_telles_que_recues() -> None:
    signature = base64.b64encode(SIGNATURE).decode()
    transport = Transport(
        flux(
            {
                "candidates": [
                    candidat(
                        {
                            "functionCall": {"name": "lire_stock", "args": {"rayon": "frais"}},
                            "thoughtSignature": signature,
                        },
                        {"functionCall": {"name": "lire_menu", "args": {}}},
                    )
                ]
            }
        ),
        flux({"candidates": [candidat({"text": "Des œufs."})]}),
    )
    gemini = client(transport)
    question = Message(Role.USER, (Text("Que cuisiner ?"),))

    premier = (await tout(gemini, appel(question)))[-1]
    assert isinstance(premier, Result)
    assert premier.blocks == (ToolCall("lire_stock", {"rayon": "frais"}), ToolCall("lire_menu", {}))
    reponses = Message(Role.USER, (ToolResult("lire_stock", "3 œufs"), ToolResult("lire_menu", "rien")))
    await tout(gemini, appel(question, premier.as_message(), reponses))

    contenus = transport.body["contents"]
    assert contenus[1] == {
        "role": "model",
        "parts": [
            {
                "functionCall": {"name": "lire_stock", "args": {"rayon": "frais"}},
                "thoughtSignature": signature,
            },
            {"functionCall": {"name": "lire_menu", "args": {}}},
        ],
    }
    assert contenus[2] == {
        "role": "user",
        "parts": [
            {"functionResponse": {"name": "lire_stock", "response": {"result": "3 œufs"}}},
            {"functionResponse": {"name": "lire_menu", "response": {"result": "rien"}}},
        ],
    }


async def test_la_signature_d_un_texte_en_flux_revient_sur_le_texte() -> None:
    signature = base64.b64encode(SIGNATURE).decode()
    transport = Transport(
        flux(
            {"candidates": [candidat({"text": "Des "}, fin=None)]},
            {"candidates": [candidat({"text": "pâtes.", "thoughtSignature": signature})]},
        ),
        flux({"candidates": [candidat({"text": "Voilà."})]}),
    )
    gemini = client(transport)

    premier = (await tout(gemini, appel()))[-1]
    assert isinstance(premier, Result)
    await tout(gemini, appel(Message(Role.USER, (Text("Et ?"),)), premier.as_message()))

    assert transport.body["contents"][1]["parts"] == [{"text": "Des pâtes.", "thoughtSignature": signature}]


async def test_une_photo_part_en_donnees_en_ligne() -> None:
    transport = Transport(flux({"candidates": [candidat({"text": "Des œufs."})]}))
    photo = Message(Role.USER, (Text("Qu'y a-t-il ?"), Image(b"\xff\xd8photo", "image/jpeg")))

    await tout(client(transport), appel(photo))

    assert transport.body["contents"][0]["parts"] == [
        {"text": "Qu'y a-t-il ?"},
        # Le JSON des protos admet le base64 sûr pour les adresses, celui du SDK.
        {
            "inlineData": {
                "data": base64.urlsafe_b64encode(b"\xff\xd8photo").decode(),
                "mime_type": "image/jpeg",
            }
        },
    ]


async def test_un_appel_d_outil_sans_nom_est_une_sortie_invalide() -> None:
    transport = Transport(flux({"candidates": [candidat({"functionCall": {"args": {}}})]}))

    with pytest.raises(InvalidOutputError):
        await tout(client(transport), appel())


# --- la sortie structurée ---------------------------------------------------------------------------------


class Plat(BaseModel):
    nom: str
    minutes: int


async def test_une_sortie_structuree_suit_son_schema() -> None:
    transport = Transport(reponse({"text": '{"nom": "Gratin", "minutes": 40}'}))

    sortie = await client(transport).structure(appel(thinking=ThinkingLevel.MINIMAL), Plat)

    assert sortie.value == Plat(nom="Gratin", minutes=40)
    assert sortie.result.usage.output_tokens == 30
    config = transport.body["generationConfig"]
    assert transport.requests[0].url.path.endswith(":generateContent")
    assert config["responseMimeType"] == "application/json"
    assert config["responseJsonSchema"] == Plat.model_json_schema()
    assert config["thinkingConfig"] == {"thinking_level": "MINIMAL"}
    assert "temperature" not in json.dumps(transport.body)


async def test_une_sortie_hors_schema_est_refusee_sans_valeur_devinee() -> None:
    transport = Transport(reponse({"text": '{"nom": "Gratin", "minutes": "longtemps"}'}))

    with pytest.raises(InvalidOutputError) as refus:
        await client(transport).structure(appel(), Plat)

    assert "minutes" in refus.value.feedback and "longtemps" not in refus.value.feedback


async def test_une_sortie_coupee_par_le_plafond_est_hors_schema() -> None:
    transport = Transport(reponse({"text": '{"nom": "Gra'}, fin="MAX_TOKENS"))

    with pytest.raises(InvalidOutputError):
        await client(transport).structure(appel(), Plat)


class Article(BaseModel):
    nom: str = Field(max_length=40)
    rayons: list[str] = Field(max_length=2)


class Courses(BaseModel):
    articles: list[Article] = Field(max_length=200)
    maxItems: int = Field(ge=1)  # une propriété qui porte le nom du mot-clé


async def test_le_schema_envoye_n_a_aucune_borne_de_tableau_que_google_refuserait() -> None:
    """Google compile chaque borne de tableau en états, et refuse un schéma de lecture à 200 lignes
    (« too many states for serving ») : elle ne part pas, Pydantic la tient au retour."""
    transport = Transport(reponse({"text": '{"articles": [], "maxItems": 1}'}))

    await client(transport).structure(appel(), Courses)

    envoye = transport.body["generationConfig"]["responseJsonSchema"]
    article = envoye["$defs"]["Article"]["properties"]
    assert "maxItems" not in envoye["properties"]["articles"]
    assert "maxItems" not in article["rayons"]
    assert envoye["properties"]["maxItems"] == Courses.model_json_schema()["properties"]["maxItems"]
    assert article["nom"]["maxLength"] == 40


async def test_un_tableau_plus_long_que_sa_borne_reste_refuse_au_retour() -> None:
    article = {"nom": "Lait", "rayons": ["frais", "crèmerie", "bio"]}
    transport = Transport(reponse({"text": json.dumps({"articles": [article], "maxItems": 1})}))

    with pytest.raises(InvalidOutputError) as refus:
        await client(transport).structure(appel(), Courses)

    assert "rayons" in refus.value.feedback


# --- les refus du modèle ----------------------------------------------------------------------------------


@pytest.mark.parametrize("fin", ["SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII", "RECITATION"])
async def test_un_arret_de_securite_est_un_refus(fin: str) -> None:
    transport = Transport(flux({"candidates": [candidat({"text": "Je "}, fin=fin)]}))

    with pytest.raises(RefusalError):
        await tout(client(transport), appel())


async def test_une_question_bloquee_est_un_refus() -> None:
    transport = Transport(httpx.Response(200, json={"promptFeedback": {"blockReason": "SAFETY"}}))

    with pytest.raises(RefusalError):
        await client(transport).structure(appel(), Plat)


async def test_un_appel_d_outil_mal_forme_est_une_sortie_invalide() -> None:
    transport = Transport(flux({"candidates": [candidat(fin="MALFORMED_FUNCTION_CALL")]}))

    with pytest.raises(InvalidOutputError):
        await tout(client(transport), appel())


async def test_un_texte_coupe_par_le_plafond_de_sortie_est_une_sortie_invalide() -> None:
    """« Je regarde le budget. », puis le plafond avant l'appel d'outil : le routeur reprend la réponse au
    lieu de la servir comme si elle était finie."""
    transport = Transport(
        flux({"candidates": [candidat({"text": "Je regarde le budget."}, fin="MAX_TOKENS")]})
    )

    with pytest.raises(InvalidOutputError) as coupure:
        await tout(client(transport), appel())

    assert coupure.value.feedback == OUTPUT_CUT


# Le SDK relancerait seul, facturée à chaque fois, une réponse qui finit par `CONTINUATION`.
A_SUIVRE = {
    "candidates": [
        {
            **candidat({"text": '{"nom": "Gra'}, fin="CONTINUATION"),
            "continuationToken": base64.b64encode(b"suite").decode(),
        }
    ]
}


async def test_un_flux_a_suivre_n_est_jamais_relance() -> None:
    transport = Transport(flux(A_SUIVRE))

    await tout(client(transport), appel())

    assert len(transport.requests) == 1


async def test_une_reponse_a_suivre_n_est_jamais_relancee() -> None:
    dictee = TranscriptionCall("gemini_payant/gemini-3.5-transcribe", b"son", "audio/wav", timeout_seconds=5)
    for appelle in (lambda g: g.structure(appel(), Plat), lambda g: g.transcribe(dictee)):
        transport = Transport(httpx.Response(200, json=A_SUIVRE))

        with contextlib.suppress(InvalidOutputError):
            await appelle(client(transport))

        assert len(transport.requests) == 1


# --- les erreurs du fournisseur ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("reponse_http", "attendue"),
    [
        (erreur(401, "UNAUTHENTICATED"), AccessDeniedError),
        (erreur(403, "PERMISSION_DENIED"), AccessDeniedError),
        (erreur(400, "FAILED_PRECONDITION"), AccessDeniedError),
        (erreur(400, "INVALID_ARGUMENT", CLE_INVALIDE), AccessDeniedError),
        (erreur(402, "PAYMENT_REQUIRED"), NoBalanceError),
        (erreur(400, "INVALID_ARGUMENT"), RequestError),
        (erreur(404, "NOT_FOUND"), ModelRemovedError),
        (erreur(429, "RESOURCE_EXHAUSTED"), TransientError),
        (
            erreur(
                429, "RESOURCE_EXHAUSTED", quota("GenerateRequestsPerMinutePerProjectPerModel", "par_minute")
            ),
            TransientError,
        ),
        (
            erreur(
                429,
                "RESOURCE_EXHAUSTED",
                quota(
                    "GenerateRequestsPerDayPerProjectPerModel-FreeTier", "generate_requests_per_model_per_day"
                ),
            ),
            DailyQuotaError,
        ),
        (erreur(500, "INTERNAL"), TransientError),
        (erreur(503, "UNAVAILABLE"), TransientError),
        (erreur(504, "DEADLINE_EXCEEDED"), TransientError),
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


async def test_un_429_dit_quand_reessayer() -> None:
    transport = Transport(erreur(429, "RESOURCE_EXHAUSTED", RETRY_37))

    with pytest.raises(TransientError) as levee:
        await tout(client(transport), appel())

    assert levee.value.retry_after == 37


async def test_un_seul_essai_la_reprise_est_au_routeur() -> None:
    transport = Transport(erreur(503, "UNAVAILABLE"), reponse({"text": "trop tard"}))

    with pytest.raises(TransientError):
        await client(transport).structure(appel(), Plat)

    assert len(transport.requests) == 1


@pytest.mark.parametrize("panne", [httpx.ReadTimeout("lent"), httpx.ConnectError("coupé")])
async def test_une_panne_du_reseau_est_transitoire(panne: Exception) -> None:
    transport = Transport(panne)

    with pytest.raises(TransientError):
        await tout(client(transport), appel())

    assert len(transport.requests) == 1


class FluxLent(httpx.AsyncByteStream):
    """Un morceau par seconde ; dit si la réponse a été fermée."""

    def __init__(self) -> None:
        self.ferme = False
        self.morceaux = [candidat({"text": texte}, fin=None) for texte in ("Des ", "pâtes.")]

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for candidate in self.morceaux:
            yield f"data: {json.dumps({'candidates': [candidate]})}\r\n\r\n".encode()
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


@pytest.mark.parametrize(
    "corps",
    [
        {
            "error": {
                "code": 429,
                "details": [{"@type": 7}, {"@type": "type.googleapis.com/google.rpc.RetryInfo"}],
            }
        },
        {"error": {"code": 429, "details": [{**RETRY_37, "retryDelay": "infs"}]}},
        {"error": {"code": 429, "details": [{**RETRY_37, "retryDelay": "-3s"}]}},
    ],
)
async def test_une_erreur_mal_formee_reste_une_erreur_de_modele(corps: dict[str, Any]) -> None:
    transport = Transport(flux(corps))

    with pytest.raises(ModelError) as levee:
        await tout(client(transport), appel())

    assert getattr(levee.value, "retry_after", None) is None


async def test_fermer_le_client_ferme_ses_connexions() -> None:
    transport = ClosingTransport(Transport())
    gemini = GeminiClient(ProviderTier.GEMINI_PAID, SecretStr("cle"), transport=transport)

    await gemini.aclose()

    assert transport.closed


# --- la dictée --------------------------------------------------------------------------------------------


async def test_la_dictee_envoie_le_son_et_compte_ses_secondes() -> None:
    transport = Transport(
        reponse(
            {"text": "deux poireaux"},
            usage={
                "promptTokenCount": 330,
                "candidatesTokenCount": 4,
                "promptTokensDetails": [
                    {"modality": "AUDIO", "tokenCount": 320},
                    {"modality": "TEXT", "tokenCount": 10},
                ],
            },
        )
    )
    dictee = TranscriptionCall(
        "gemini_payant/gemini-3.5-transcribe", b"RIFF-son", "audio/wav", timeout_seconds=10
    )

    resultat = await client(transport).transcribe(dictee)

    assert resultat.text == "deux poireaux"
    assert resultat.usage.audio_seconds == 10
    parties = transport.body["contents"][0]["parts"]
    assert {
        "inlineData": {"data": base64.b64encode(b"RIFF-son").decode(), "mime_type": "audio/wav"}
    } in parties


# --- les empreintes ---------------------------------------------------------------------------------------

EMPREINTES = "gemini_payant/gemini-embedding-2"


def empreintes(nombre: int) -> httpx.Response:
    return httpx.Response(200, json={"embeddings": [{"values": [0.5, 0.25]}] * nombre})


async def test_les_empreintes_partent_par_lots_de_100_avec_leur_usage() -> None:
    transport = Transport(empreintes(100), empreintes(50))

    vecteurs = await client(transport).embed(
        EMPREINTES,
        [f"recette {n}" for n in range(150)],
        use=EmbeddingUse.DOCUMENT,
        dimensions=768,
        timeout_seconds=5,
    )

    assert vecteurs == [(0.5, 0.25)] * 150
    assert [requete.url.path for requete in transport.requests] == [
        "/v1beta/models/gemini-embedding-2:batchEmbedContents"
    ] * 2
    lots = [json.loads(requete.content)["requests"] for requete in transport.requests]
    assert [len(lot) for lot in lots] == [100, 50]
    assert lots[1][0]["content"]["parts"] == [{"text": "recette 100"}]
    assert {(r["taskType"], r["outputDimensionality"]) for lot in lots for r in lot} == {
        ("RETRIEVAL_DOCUMENT", 768)
    }


@pytest.mark.parametrize(
    "rendues",
    [[{"values": [0.5]}], [{"values": [0.5]}, {"values": []}], [{"values": [0.5]}, {}]],
    ids=["une-de-moins", "une-vide", "une-sans-valeurs"],
)
async def test_une_reponse_qui_perd_une_empreinte_est_une_sortie_invalide(
    rendues: list[dict[str, Any]],
) -> None:
    transport = Transport(httpx.Response(200, json={"embeddings": rendues}))

    with pytest.raises(InvalidOutputError):
        await client(transport).embed(
            EMPREINTES, ["un", "deux"], use=EmbeddingUse.QUERY, dimensions=768, timeout_seconds=5
        )

    assert transport.body["requests"][0]["taskType"] == "RETRIEVAL_QUERY"


async def test_une_erreur_des_empreintes_est_traduite() -> None:
    transport = Transport(httpx.ConnectError("coupé"))

    with pytest.raises(TransientError):
        await client(transport).embed(
            EMPREINTES, ["un"], use=EmbeddingUse.QUERY, dimensions=768, timeout_seconds=5
        )


async def test_la_dictee_donne_le_francais_et_le_vocabulaire_du_foyer() -> None:
    transport = Transport(reponse({"text": "deux poireaux"}))
    dictee = TranscriptionCall(
        "gemini_payant/gemini-3.5-transcribe",
        b"RIFF-son",
        "audio/wav",
        timeout_seconds=10,
        vocabulary=("poireau", "crème fraîche"),
    )

    await client(transport).transcribe(dictee)

    assert transport.body["generationConfig"]["audioTranscriptionConfig"] == {
        "language_codes": ["fr-FR"],
        "custom_vocabulary": ["poireau", "crème fraîche"],
    }


async def test_une_dictee_sans_vocabulaire_n_en_envoie_aucun() -> None:
    transport = Transport(reponse({"text": "deux poireaux"}))

    await client(transport).transcribe(
        TranscriptionCall("gemini_payant/gemini-3.5-transcribe", b"RIFF-son", "audio/wav", timeout_seconds=10)
    )

    assert transport.body["generationConfig"]["audioTranscriptionConfig"] == {"language_codes": ["fr-FR"]}


class FluxRefuse(httpx.AsyncByteStream):
    """Un refus, puis un flux qui ne finit pas : seule la fermeture par l'adaptateur l'arrête."""

    def __init__(self) -> None:
        self.ferme = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        yield f"data: {json.dumps({'candidates': [candidat(fin='SAFETY')]})}\r\n\r\n".encode()
        await asyncio.sleep(3_600)

    async def aclose(self) -> None:
        self.ferme = True


async def test_un_refus_en_plein_flux_ferme_sa_reponse_sans_attendre() -> None:
    flux_refuse = FluxRefuse()
    transport = Transport(
        httpx.Response(200, stream=flux_refuse, headers={"content-type": "text/event-stream"})
    )

    with pytest.raises(RefusalError):
        await tout(client(transport), appel())

    assert flux_refuse.ferme


# --- la voix ----------------------------------------------------------------------------------------------

VOIX = "gemini_payant/gemini-3.8-flash-lite-tts"
PCM = "audio/L16;codec=pcm;rate=24000"


def son(octets: bytes, mime_type: str = PCM) -> dict[str, Any]:
    return {"inlineData": {"mimeType": mime_type, "data": base64.b64encode(octets).decode()}}


def phrase(texte: str = "Ce soir, des pâtes.", voix: str | None = "Sulafat") -> Call:
    return Call(
        link=VOIX,
        system="",
        messages=(Message(Role.USER, (Text(texte),)),),
        max_output_tokens=1500,
        timeout_seconds=5,
        voice=voix,
    )


async def parle(client: GeminiClient, call: Call) -> list[AudioChunk | Result]:
    return [evenement async for evenement in client.speak(call)]


async def test_la_voix_demande_du_son_a_la_voix_ecrite_et_rend_chaque_morceau() -> None:
    transport = Transport(
        flux(
            {"candidates": [candidat(son(b"\x01\x02"), fin=None)]},
            {"candidates": [candidat(son(b"\x03\x04"))], "usageMetadata": {"candidatesTokenCount": 25}},
        )
    )

    evenements = await parle(client(transport), phrase())

    assert evenements[:2] == [AudioChunk(b"\x01\x02"), AudioChunk(b"\x03\x04")]
    resultat = evenements[-1]
    assert isinstance(resultat, Result)
    assert (resultat.link, resultat.blocks, resultat.usage.output_tokens) == (VOIX, (), 25)
    requete = transport.requests[0]
    assert requete.url.path == "/v1beta/models/gemini-3.8-flash-lite-tts:streamGenerateContent"
    corps = transport.body
    assert corps["contents"] == [{"role": "user", "parts": [{"text": "Ce soir, des pâtes."}]}]
    assert "systemInstruction" not in corps
    generation = corps["generationConfig"]
    assert generation["responseModalities"] == ["AUDIO"]
    assert generation["speechConfig"] == {
        "voice_config": {"prebuilt_voice_config": {"voice_name": "Sulafat"}}
    }
    assert generation["maxOutputTokens"] == 1500


async def test_le_premier_morceau_de_son_arrive_avant_la_fin_de_la_synthese() -> None:
    flux_lent = FluxLent()
    flux_lent.morceaux = [candidat(son(b"\x01\x02"), fin=None), candidat(son(b"\x03\x04"))]
    evenements = client(lent(flux_lent)).speak(phrase())

    async with asyncio.timeout(0.5):
        assert await anext(evenements) == AudioChunk(b"\x01\x02")
    await evenements.aclose()  # type: ignore[attr-defined]

    assert flux_lent.ferme


@pytest.mark.parametrize("mime_type", ["audio/mpeg", "audio/L16;codec=pcm;rate=16000", "audio/L16"])
async def test_un_son_qui_n_est_pas_du_pcm_a_24_khz_ne_part_pas(mime_type: str) -> None:
    transport = Transport(flux({"candidates": [candidat(son(b"\x01\x02", mime_type))]}))

    with pytest.raises(InvalidOutputError):
        await parle(client(transport), phrase())


async def test_le_type_du_son_se_lit_sans_egard_a_la_casse_ni_a_l_ordre_des_parametres() -> None:
    transport = Transport(
        flux({"candidates": [candidat(son(b"\x01\x02", "audio/l16; rate=24000; codec=pcm"))]})
    )

    assert (await parle(client(transport), phrase()))[0] == AudioChunk(b"\x01\x02")


async def test_un_son_coupe_par_le_plafond_de_sortie_est_une_voix_coupee() -> None:
    transport = Transport(flux({"candidates": [candidat(son(b"\x01\x02"), fin="MAX_TOKENS")]}))
    evenements: list[AudioChunk | Result] = []

    with pytest.raises(SpeechCutError):
        async for evenement in client(transport).speak(phrase()):
            evenements.append(evenement)

    assert evenements == [AudioChunk(b"\x01\x02")]


async def test_une_voix_refusee_est_un_refus() -> None:
    transport = Transport(flux({"candidates": [candidat(fin="SAFETY")]}))

    with pytest.raises(RefusalError):
        await parle(client(transport), phrase())


async def test_une_voix_sans_voix_ecrite_est_une_erreur_de_programmation() -> None:
    with pytest.raises(ValueError, match="sans voix"):
        await parle(client(Transport()), phrase(voix=None))
