"""Le réglage de modèle par tâche, de bout en bout (plan socle 0.5 IA, § 11, I17d) : Sam et Léa règlent le
réglage de leur foyer, Eve celui du sien ; une personne sans foyer n'en a pas. La liste fermée est celle de
`llm-config.yaml` ; changer demande la preuve récente ; chaque changement s'écrit au journal.

Les admissions du catalogue livré sont remplacées par celles d'`ADMIS` : ces tests ne dépendent pas des
rapports.
"""

from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
import yaml
from _budget_http import Acteur
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique
from _ia import Settings

from popote_api.ia.config import ProviderTier
from popote_api.ia.llm_config import CONFIG_PATH, LlmConfig
from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

MODELES = "/api/v1/assistant/modeles"
GRATUIT = "gemini_gratuit/gemini-3.5-flash-lite"
PETIT = "gemini_payant/gemini-3.5-flash-lite"
FORT = "gemini_payant/gemini-4-hydrogen"
QWEN = "groq/qwen/qwen3.8-27b"
ADMIS = {
    "aider": {GRATUIT: "reduit", FORT: "equivalent"},
    "classer_operations": {FORT: "equivalent", PETIT: "equivalent"},
}


def catalogue_admis() -> LlmConfig:
    donnees = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    for tache, chaine in donnees["chains"].items():
        niveaux = ADMIS.get(tache, {})
        donnees["chains"][tache] = [
            {
                **maillon,
                "admission": {"report": "0" * 64, "level": niveaux[maillon["link"]], "date": "2026-11-20"},
            }
            if maillon["link"] in niveaux
            else {cle: valeur for cle, valeur in maillon.items() if cle != "admission"}
            for maillon in chaine
        ]
    return LlmConfig.model_validate(donnees)


CATALOGUE = catalogue_admis()


@dataclass
class Foyers:
    sam: Acteur
    lea: Acteur
    eve: Acteur
    orpheline: Acteur
    # Sam, sa preuve passée depuis plus de 5 minutes.
    sam_sans_preuve: Acteur
    foyer: UUID
    fabrique: Fabrique

    def journal(self) -> list[tuple[Any, ...]]:
        return self.fabrique.admin.execute(
            "select person_id, avant, apres from public.ia_reglage_journal"
            " where household_id = %s order by id",
            (self.foyer,),
        ).fetchall()


@pytest.fixture
def foyers(base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique) -> Foyers:
    app = application_de_test(base, monkeypatch)
    app.state.llm_config = CATALOGUE
    client = client_de(app)
    foyer = fabrique.foyer()
    sam, lea = fabrique.personne(foyer), fabrique.personne(foyer)
    eve = fabrique.personne(fabrique.foyer())

    def acteur(identifiant: UUID, preuve_il_y_a: timedelta = timedelta(0)) -> Acteur:
        return Acteur(identifiant, client, cookie(fabrique.session(identifiant, preuve_il_y_a=preuve_il_y_a)))

    return Foyers(
        sam=acteur(sam.id),
        lea=acteur(lea.id),
        eve=acteur(eve.id),
        orpheline=acteur(fabrique.compte()),
        sam_sans_preuve=acteur(sam.id, timedelta(seconds=301)),
        foyer=foyer,
        fabrique=fabrique,
    )


def tache(reponse: httpx.Response, nom: str) -> dict[str, Any]:
    assert reponse.status_code == 200, reponse.text
    return next(entree for entree in reponse.json()["tasks"] if entree["task"] == nom)


async def pose(acteur: Acteur, chemin: str, corps: dict[str, Any]) -> httpx.Response:
    """Un `PUT` du réglage, avec sa clé d'idempotence comme toute écriture d'un connecté."""
    entetes = acteur.entetes() | {"Idempotency-Key": f'"{uuid4()}"'}
    return await acteur.client.put(chemin, json=corps, headers=entetes)


def refus(reponse: httpx.Response) -> tuple[int, str]:
    return reponse.status_code, reponse.json()["code"]


async def test_le_modele_choisi_par_sam_vaut_pour_lea_et_pas_pour_eve(foyers: Foyers) -> None:
    choisi = await pose(foyers.sam, f"{MODELES}/aider", {"first": FORT})

    assert tache(choisi, "aider")["first"] == FORT
    assert tache(await foyers.lea.lit(MODELES), "aider")["first"] == FORT
    assert tache(await foyers.eve.lit(MODELES), "aider")["first"] is None
    assert foyers.journal() == [
        (
            foyers.sam.id,
            {"preset": "equilibre", "premiers": {}},
            {"preset": "equilibre", "premiers": {"aider": FORT}},
        )
    ]


async def test_une_option_dit_qui_ou_ce_qu_il_garde_son_cout_et_son_niveau(foyers: Foyers) -> None:
    gratuit = CATALOGUE.providers[ProviderTier.GEMINI_FREE]
    payant = CATALOGUE.providers[ProviderTier.GEMINI_PAID]

    aider = tache(await foyers.sam.lit(MODELES), "aider")

    assert [
        (
            option["id"],
            option["label"],
            option["where"],
            option["kept"],
            option["free_per_day"],
            option["level"],
        )
        for option in aider["options"]
    ] == [
        (GRATUIT, f"{gratuit.label} (gemini-3.5-flash-lite)", gratuit.location, gratuit.keeps, 12, "reduced"),
        (FORT, f"{payant.label} (gemini-4-hydrogen)", payant.location, payant.keeps, None, "normal"),
    ]
    assert [(option["may_train"], option["human_review"]) for option in aider["options"]] == [
        (True, True),
        (False, False),
    ]
    couts = [option["cost_hint_month"] for option in aider["options"]]
    assert couts[0] == {"amount_cents": 0, "currency": "EUR"}
    assert couts[1]["amount_cents"] > 0
    # Seules les tâches qui ont un modèle à proposer ; `classer_operations` n'a que son maillon sans lot.
    assert [entree["task"] for entree in (await foyers.sam.lit(MODELES)).json()["tasks"]] == [
        "aider",
        "classer_operations",
    ]
    assert [
        option["id"] for option in tache(await foyers.sam.lit(MODELES), "classer_operations")["options"]
    ] == [PETIT]


@pytest.mark.parametrize(
    ("nom", "maillon"),
    [
        ("aider", PETIT),  # dans la chaîne, sans rapport d'évaluation
        ("aider", QWEN),  # d'une autre chaîne
        ("aider", "inconnu/modele"),
        ("classer_operations", FORT),  # appelé en lot
    ],
)
async def test_un_modele_hors_liste_est_refuse_sans_rien_ecrire(
    foyers: Foyers, nom: str, maillon: str
) -> None:
    reponse = await pose(foyers.sam, f"{MODELES}/{nom}", {"first": maillon})

    assert refus(reponse) == (422, "modele_hors_liste")
    assert foyers.journal() == []


async def test_une_tache_inconnue_est_introuvable(foyers: Foyers) -> None:
    reponse = await pose(foyers.sam, f"{MODELES}/cuisiner", {"first": None})

    assert refus(reponse) == (404, "tache_introuvable")


async def test_sans_preuve_recente_rien_ne_change_mais_tout_se_lit(foyers: Foyers) -> None:
    premier = await pose(foyers.sam_sans_preuve, f"{MODELES}/aider", {"first": FORT})
    prereglage = await pose(foyers.sam_sans_preuve, MODELES, {"preset": "econome"})

    assert refus(premier) == refus(prereglage) == (403, "reauthentification_requise")
    assert (await foyers.sam_sans_preuve.lit(MODELES)).status_code == 200
    assert foyers.journal() == []


async def test_sans_foyer_il_n_y_a_rien_a_regler(foyers: Foyers) -> None:
    reponses = [
        await foyers.orpheline.lit(MODELES),
        await pose(foyers.orpheline, MODELES, {"preset": "econome"}),
        await pose(foyers.orpheline, f"{MODELES}/aider", {"first": FORT}),
    ]

    assert [refus(reponse) for reponse in reponses] == [(403, "aucun_foyer")] * 3


async def test_econome_efface_les_choix_et_s_ecrit_au_journal(foyers: Foyers) -> None:
    await pose(foyers.sam, f"{MODELES}/aider", {"first": FORT})

    reponse = await pose(foyers.lea, MODELES, {"preset": "econome"})

    assert reponse.json()["preset"] == "econome"
    assert tache(reponse, "aider")["first"] is None
    assert [(personne, apres) for personne, _, apres in foyers.journal()][-1] == (
        foyers.lea.id,
        {"preset": "econome", "premiers": {}},
    )


async def test_qualite_depasse_le_plafond_du_foyer_et_ne_se_choisit_pas(
    foyers: Foyers, settings: Settings
) -> None:
    offres = {offre["id"]: offre for offre in (await foyers.sam.lit(MODELES)).json()["presets"]}

    reponse = await pose(foyers.sam, MODELES, {"preset": "qualite"})

    assert [offre["available"] for offre in offres.values()] == [True, True, False]
    assert (
        offres["econome"]["cost_hint_month"]["amount_cents"]
        < offres["qualite"]["cost_hint_month"]["amount_cents"]
    )
    assert refus(reponse) == (422, "prereglage_trop_cher")
    assert foyers.journal() == []


async def test_qualite_se_choisit_quand_le_proprietaire_releve_le_plafond(
    foyers: Foyers, settings: Settings
) -> None:
    settings.set("ia_plafond_foyer_max_eur", {"amount": 40})

    offres = {offre["id"]: offre for offre in (await foyers.sam.lit(MODELES)).json()["presets"]}
    reponse = await pose(foyers.sam, MODELES, {"preset": "qualite"})

    assert offres["qualite"]["available"]
    assert reponse.status_code == 200, reponse.text
    assert reponse.json()["preset"] == "qualite"


async def test_un_maillon_nul_rend_la_tache_a_son_prereglage(foyers: Foyers) -> None:
    await pose(foyers.sam, f"{MODELES}/aider", {"first": FORT})

    reponse = await pose(foyers.sam, f"{MODELES}/aider", {"first": None})

    assert tache(reponse, "aider")["first"] is None


async def test_les_services_sont_ceux_de_la_configuration(foyers: Foyers) -> None:
    reponse = await foyers.orpheline.lit("/api/v1/assistant/services")

    assert reponse.status_code == 200
    services = {service["name"]: service for service in reponse.json()["services"]}
    gratuit = CATALOGUE.providers[ProviderTier.GEMINI_FREE]
    assert set(services) == {
        CATALOGUE.providers[palier].label
        for palier in (
            ProviderTier.GEMINI_FREE,
            ProviderTier.GEMINI_PAID,
            ProviderTier.GROQ,
            ProviderTier.CLOUDFLARE,
        )
    }
    assert {
        cle: services[gratuit.label][cle] for cle in ("location", "kept", "may_train", "human_review")
    } == {
        "location": gratuit.location,
        "kept": gratuit.keeps,
        "may_train": True,
        "human_review": True,
    }
    assert "aider" in services[gratuit.label]["used_for"]
