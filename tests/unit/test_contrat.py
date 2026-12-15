from pathlib import Path
from typing import Any

import httpx
import pytest
from _commun import ECRITURE_LOCALE, reglages
from fastapi import FastAPI
from pydantic import BaseModel, Field, TypeAdapter

from popote_api.contrat import MODELE_DE_REFERENCE, contrat_publie, serialise
from popote_api.errors import MEDIA, ProblemDetails, reponses_erreur
from popote_api.limites import METHODES_AVEC_CORPS
from popote_api.main import create_app
from popote_api.security.debit import NON_LIMITEES

OPENAPI_JSON = Path(__file__).resolve().parents[2] / "openapi.json"


class Entree(BaseModel):
    nom: str = Field(min_length=3)


def _application_avec_une_route() -> FastAPI:
    app = create_app(reglages("local"))

    @app.post("/api/_test/ressource", responses=reponses_erreur(404, 422))
    async def cree(entree: Entree, page: int = 1) -> dict[str, str]:
        return {"nom": entree.nom}

    @app.get("/api/_test/oubli")  # ne déclare pas son 422 : FastAPI y mettrait son propre schéma
    async def oubli(page: int = 1) -> dict[str, int]:
        return {"page": page}

    return app


def test_openapi_json_est_celui_que_le_code_produit() -> None:
    """Un contrat oublié échoue ici comme dans la CI : `uv run python scripts/exporte_contrat.py`."""
    assert OPENAPI_JSON.read_text(encoding="utf-8") == contrat_publie()


def test_le_contrat_serialise_trie_ses_cles_et_finit_par_une_fin_de_ligne() -> None:
    texte = serialise({"b": 1, "a": {"d": "é", "c": 2}})
    assert texte == '{\n  "a": {\n    "c": 2,\n    "d": "é"\n  },\n  "b": 1\n}\n'


def test_le_contrat_de_l_essai_est_celui_de_local() -> None:
    """Le contrat ne dépend pas de l'environnement qui le produit."""
    assert serialise(create_app(reglages("essai")).openapi()) == OPENAPI_JSON.read_text(encoding="utf-8")


def _reponses_du_contrat(contrat: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    return [
        (f"{methode.upper()} {chemin}", statut, reponse)
        for chemin, operations in contrat["paths"].items()
        for methode, operation in operations.items()
        for statut, reponse in operation["responses"].items()
    ]


def test_toute_erreur_documentee_est_un_probleme_json() -> None:
    contrat = _application_avec_une_route().openapi()
    erreurs = [(o, s, r) for o, s, r in _reponses_du_contrat(contrat) if int(s) >= 400]
    assert len(erreurs) > 3  # la garde ne passe pas à vide
    for operation, statut, reponse in erreurs:
        assert list(reponse["content"]) == [MEDIA], f"{operation} {statut}"
        nom = reponse["content"][MEDIA]["schema"]["$ref"].rsplit("/", 1)[-1]
        champs = set(contrat["components"]["schemas"][nom]["properties"])
        assert set(ProblemDetails.model_fields) <= champs, f"{operation} {statut}"


def test_le_422_de_fastapi_est_remplace_par_problem_details_partout() -> None:
    contrat = _application_avec_une_route().openapi()
    assert not {"HTTPValidationError", "ValidationError"} & set(contrat["components"]["schemas"])
    oubli = contrat["paths"]["/api/_test/oubli"]["get"]["responses"]["422"]
    assert oubli["content"] == {MEDIA: {"schema": {"$ref": "#/components/schemas/ProblemDetails"}}}


def test_chaque_operation_a_un_identifiant_et_un_resume() -> None:
    contrat = create_app(reglages("local")).openapi()
    for operations in contrat["paths"].values():
        for operation in operations.values():
            assert operation["operationId"]
            assert operation["summary"]


def test_healthz_et_readyz_declarent_leurs_erreurs() -> None:
    chemins = create_app(reglages("local")).openapi()["paths"]
    # Ni limitées (pas de 429) ni sous `/api/v1/` (pas de 404) : seulement le délai et le 500.
    assert set(chemins["/api/healthz"]["get"]["responses"]) == {"200", "500", "503"}
    assert set(chemins["/api/readyz"]["get"]["responses"]) == {"200", "500", "503"}


async def test_les_erreurs_reelles_respectent_le_schema_problem_details() -> None:
    """`ProblemDetails` décrit ce que `reponse()` produit : on valide de vraies réponses d'erreur."""
    app = _application_avec_une_route()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        reponses = [
            await c.get("/api/nexiste-pas"),
            await c.post("/api/_test/ressource?page=x", json={"nom": "a"}, headers=ECRITURE_LOCALE),
            await c.post(
                "/api/_test/ressource",
                content=b"{",
                headers=ECRITURE_LOCALE | {"content-type": "application/json"},
            ),
        ]
    assert [r.status_code for r in reponses] == [404, 422, 422]
    for r in reponses:
        assert r.headers["content-type"].startswith(MEDIA)
        ProblemDetails.model_validate(r.json())
    champs = ProblemDetails.model_validate(reponses[1].json()).errors or []
    assert {(e.pointer, e.parameter.name if e.parameter else None) for e in champs} == {
        ("/nom", None),
        (None, "page"),
    }
    assert any(e.parameter and e.parameter.emplacement == "query" for e in champs)
    assert {"name": "page", "in": "query"} in [e.get("parameter") for e in reponses[1].json()["errors"]]


def _operations(contrat: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    return [
        (methode, chemin, operation)
        for chemin, operations in contrat["paths"].items()
        for methode, operation in operations.items()
    ]


def _en_tetes(operation: dict[str, Any], statut: str) -> set[str]:
    return set(operation["responses"][statut].get("headers", {}))


def test_toute_reponse_declare_x_request_id() -> None:
    contrat = _application_avec_une_route().openapi()
    reponses = _reponses_du_contrat(contrat)
    assert len(reponses) > 5
    assert [(o, s) for o, s, r in reponses if "X-Request-Id" not in r.get("headers", {})] == []


def test_toute_operation_limitee_declare_son_429_et_ses_en_tetes() -> None:
    contrat = _application_avec_une_route().openapi()
    limitees = [(m, c, o) for m, c, o in _operations(contrat) if c not in NON_LIMITEES]
    assert len(limitees) >= 2
    for methode, chemin, operation in limitees:
        assert _en_tetes(operation, "429") >= {"Retry-After", "RateLimit", "RateLimit-Policy"}, (
            methode,
            chemin,
        )
    assert all("429" not in contrat["paths"][c]["get"]["responses"] for c in NON_LIMITEES)


def test_toute_operation_declare_le_503_du_delai_avec_retry_after() -> None:
    for methode, chemin, operation in _operations(_application_avec_une_route().openapi()):
        assert "Retry-After" in _en_tetes(operation, "503"), (methode, chemin)


def test_une_ecriture_declare_origine_refusee_corps_trop_gros_et_type_refuse() -> None:
    contrat = _application_avec_une_route().openapi()
    ecriture = contrat["paths"]["/api/_test/ressource"]["post"]["responses"]
    lecture = contrat["paths"]["/api/_test/oubli"]["get"]["responses"]
    assert {"403", "413", "415"} <= set(ecriture)
    assert not {"403", "413", "415"} & set(lecture)


def test_toute_operation_declare_le_500_du_gestionnaire_des_erreurs_inattendues() -> None:
    sans_500 = [
        (methode, chemin)
        for methode, chemin, operation in _operations(create_app(reglages("local")).openapi())
        if "500" not in operation["responses"]
    ]
    assert sans_500 == []


async def test_un_corps_qui_n_est_pas_de_l_utf8_rend_un_400_que_toute_ecriture_declare() -> None:
    app = _application_avec_une_route()
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        reponse = await c.post(
            "/api/_test/ressource",
            content='{"nom": "café"}'.encode("latin-1"),
            headers=ECRITURE_LOCALE | {"content-type": "application/json"},
        )
    assert (reponse.status_code, reponse.json()["code"]) == (400, "requete_mal_formee")
    sans_400 = [
        (methode, chemin)
        for methode, chemin, operation in _operations(app.openapi())
        if methode.upper() in METHODES_AVEC_CORPS and "400" not in operation["responses"]
    ]
    assert sans_400 == []
    assert "400" not in app.openapi()["paths"]["/api/_test/oubli"]["get"]["responses"]


def _multiple_de(propriete: dict[str, Any]) -> float | None:
    """Le `multipleOf` d'une propriété, nullable ou non (`anyOf` avec `null`)."""
    for variante in [propriete, *propriete.get("anyOf", [])]:
        if "multipleOf" in variante:
            pas: float = variante["multipleOf"]
            return pas
    return None


@pytest.mark.parametrize(
    ("modele", "champ", "pas"),
    [
        ("NewProduct", "quantity", 0.001),
        ("StockChange", "quantity", 0.001),
        ("ProductChange", "quantity", 0.001),
        ("ReadyDish", "protein_per_part", 0.1),
        ("ReadyDish", "grams_per_part", 0.1),
    ],
)
def test_une_valeur_refusee_au_dela_d_une_decimale_dit_sa_precision_au_contrat(
    modele: str, champ: str, pas: float
) -> None:
    schemas = create_app(reglages("local")).openapi()["components"]["schemas"]
    assert _multiple_de(schemas[modele]["properties"][champ]) == pas


def test_les_adresses_de_v1_declarent_leur_404() -> None:
    chemins = create_app(reglages("local")).openapi()["paths"]
    assert "404" in chemins["/api/v1/me"]["get"]["responses"]
    assert "404" not in chemins["/api/healthz"]["get"]["responses"]


def test_le_304_de_me_declare_etag_et_cache_control_et_les_en_tetes_conditionnels_sont_des_parametres() -> (
    None
):
    me = create_app(reglages("local")).openapi()["paths"]["/api/v1/me"]["get"]
    assert _en_tetes(me, "304") >= {"ETag", "Cache-Control"}
    parametres = {p["name"]: p["in"] for p in me["parameters"]}
    assert parametres["If-None-Match"] == "header"
    assert parametres["If-Match"] == "header"


def test_une_operation_qui_exige_une_version_declare_if_match() -> None:
    sans_if_match = [
        f"{methode.upper()} {chemin}"
        for chemin, operations in create_app(reglages("local")).openapi()["paths"].items()
        for methode, operation in operations.items()
        if "428" in operation["responses"]
        and "If-Match" not in {p["name"] for p in operation.get("parameters", [])}
    ]
    assert sans_if_match == []


def test_une_operation_conditionnelle_declare_l_en_tete_mal_forme_et_la_precondition_fausse() -> None:
    """`conditionnel` lit `If-Match` et `If-None-Match` sur toute route qui les déclare : `400` s'ils sont
    mal formés, `412` s'ils ne correspondent pas."""
    operations = create_app(reglages("local")).openapi()["paths"]
    oublis = [
        (methode.upper(), chemin, statut)
        for chemin, par_methode in operations.items()
        for methode, operation in par_methode.items()
        if "If-Match" in {p["name"] for p in operation.get("parameters", [])}
        for statut in ("400", "412")
        if statut not in operation["responses"]
    ]
    assert oublis == []
    supprime_une_recette = operations["/api/v1/cooking-sessions/{id}/recipes/{recipe_id}"]["delete"]
    assert supprime_une_recette["responses"]["400"]["content"]


def test_les_erreurs_communes_ne_remplacent_pas_la_declaration_d_une_route() -> None:
    app = create_app(reglages("local"))

    @app.get("/api/_test/propre", responses={429: {"description": "Le refus de cette route"}})
    async def propre() -> dict[str, int]:
        return {}

    reponse = app.openapi()["paths"]["/api/_test/propre"]["get"]["responses"]["429"]
    assert reponse["description"] == "Le refus de cette route"
    assert {"Retry-After", "RateLimit", "RateLimit-Policy"} <= set(reponse["headers"])


class ProblemeAvecBrouillon(ProblemDetails):
    brouillon: dict[str, int]


def test_un_probleme_qui_prolonge_problem_details_est_servi_en_problem_json() -> None:
    app = create_app(reglages("local"))

    @app.put("/api/_test/prolonge", responses={409: {"model": ProblemeAvecBrouillon}})
    async def prolonge() -> dict[str, str]:
        return {}

    reponse = app.openapi()["paths"]["/api/_test/prolonge"]["put"]["responses"]["409"]
    assert list(reponse["content"]) == [MEDIA]
    assert reponse["content"][MEDIA]["schema"]["$ref"].endswith("/ProblemeAvecBrouillon")


class Collee(BaseModel):
    texte: str


class Lien(BaseModel):
    url: str


def _application_avec_un_corps_ecrit(schema: dict[str, Any]) -> FastAPI:
    app = create_app(reglages("local"))

    @app.post(
        "/api/_test/corps",
        openapi_extra={"requestBody": {"content": {"application/json": {"schema": schema}}}},
    )
    async def corps() -> dict[str, str]:
        return {}

    return app


def test_les_definitions_d_un_corps_ecrit_a_la_main_rejoignent_les_composants() -> None:
    schema = TypeAdapter(Collee | Lien).json_schema(ref_template=MODELE_DE_REFERENCE)
    contrat = _application_avec_un_corps_ecrit(schema).openapi()
    corps = contrat["paths"]["/api/_test/corps"]["post"]["requestBody"]["content"]["application/json"][
        "schema"
    ]
    assert "$defs" not in corps
    assert {r["$ref"] for r in corps["anyOf"]} == {
        MODELE_DE_REFERENCE.format(model=m) for m in ("Collee", "Lien")
    }
    assert contrat["components"]["schemas"]["Collee"] == Collee.model_json_schema()


def test_une_definition_qui_contredit_un_composant_du_meme_nom_est_refusee() -> None:
    schema = {
        "$ref": MODELE_DE_REFERENCE.format(model="ProblemDetails"),
        "$defs": {"ProblemDetails": {"type": "string"}},
    }
    with pytest.raises(ValueError, match="ProblemDetails"):
        _application_avec_un_corps_ecrit(schema).openapi()
