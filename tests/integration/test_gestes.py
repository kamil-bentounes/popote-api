"""Les gestes de la fiche d'un plat (W15d, S8, § 9, § 10 ; D10) : jeter, sortir, congeler des parts choisies,
et « Annuler » dans les 30 s.

Sam et Léa ont un foyer ; Eve, un autre. Tout se lit et s'écrit à l'heure de la base : les parts s'y datent
depuis son jour. Les règles de chaque geste (éligibilité, dates, verrous, annulation part à part) sont
éprouvées par `tests/db/gestes-sur-des-parts.test.ts` ; ici, les routes : leurs statuts, leurs refus, la
fiche et la semaine relues, le rejeu.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from _client import application_de_test, client_de, cookie
from _fabrique import Fabrique

from popote_api.infra.db import Base

pytestmark = pytest.mark.integration

ECRITURE = {"Origin": "http://localhost:5173", "X-Popote-Client": "web"}
LASAGNES = "Lasagnes aux légumes"
GESTES = ("discards", "take-outs", "freezings")


@dataclass
class Foyer:
    client: httpx.AsyncClient
    fabrique: Fabrique
    foyer: UUID
    sam: UUID
    lea: UUID
    eve: UUID
    autre: UUID

    def aujourdhui(self) -> date:
        ligne = self.fabrique.admin.execute("select private.jour_de_paris(public.maintenant())").fetchone()
        assert ligne is not None
        jour: date = ligne[0]
        return jour

    def part(
        self, *, lieu: str = "frigo", foyer: UUID | None = None, label: str = LASAGNES, cuite_il_y_a: int = 0
    ) -> UUID:
        """Une part cuite il y a `cuite_il_y_a` jours, au frigo (bonne trois jours après aujourd'hui) ou au
        congélateur (60 jours)."""
        identifiant = uuid4()
        self.fabrique.admin.execute(
            "insert into public.portion (id, household_id, label, grams, kcal, protein_g, fiber_g, carb_g,"
            " fat_g, cooked_on, due_on, location, frozen_at)"
            " values (%s, %s, %s, 340, 480, 31, 5, 40, 15, private.jour_de_paris(public.maintenant()) - %s,"
            " private.jour_de_paris(public.maintenant()) + case when %s = 'congelateur' then 60 else 3 end,"
            " %s, case when %s = 'congelateur' then now() end)",
            (identifiant, foyer or self.foyer, label, cuite_il_y_a, lieu, lieu, lieu),
        )
        return identifiant

    def plat(self, part: UUID) -> UUID:
        ligne = self.fabrique.admin.execute(
            "select dish_id from public.portion where id = %s", (part,)
        ).fetchone()
        assert ligne is not None
        plat: UUID = ligne[0]
        return plat

    def choisies(self, *parts: UUID) -> list[dict[str, Any]]:
        """Les parts telles que la fiche les donne : identifiant et version lue."""
        lignes = self.fabrique.admin.execute(
            "select id, version from public.portion where id = any(%s) order by id", (list(parts),)
        ).fetchall()
        return [{"portion_id": str(identifiant), "version": version} for identifiant, version in lignes]

    def etat(self, part: UUID) -> tuple[Any, ...]:
        ligne = self.fabrique.admin.execute(
            "select location, state from public.portion where id = %s", (part,)
        ).fetchone()
        assert ligne is not None
        return tuple(ligne)

    def prevoit(self, personne: UUID, jour: date, part: UUID) -> None:
        """La part, prévue au soir de `jour` pour `personne`."""
        self.fabrique.admin.execute(
            "insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id)"
            " values (%s, %s, %s, 'diner', 'prevu', %s)",
            (self.foyer, personne, jour, part),
        )

    def part_du_soir(self, personne: UUID, jour: date) -> object:
        ligne = self.fabrique.admin.execute(
            "select portion_id from public.meal_slot"
            " where user_profile_id = %s and day = %s and meal = 'diner' and state = 'prevu'",
            (personne, jour),
        ).fetchone()
        return None if ligne is None else ligne[0]

    async def geste(
        self,
        geste: str,
        plat: UUID,
        corps: dict[str, Any],
        *,
        par: UUID | None = None,
        cle: UUID | None = None,
    ) -> httpx.Response:
        return await self._ecrit(f"/api/v1/dishes/{plat}/{geste}", corps, par or self.sam, cle)

    async def annule(self, geste: object, *, par: UUID | None = None) -> httpx.Response:
        return await self._ecrit(f"/api/v1/gestures/{geste}/cancellations", {}, par or self.sam, None)

    async def apercu(
        self, plat: UUID, parts: list[UUID], cuite_le: object, *, par: UUID | None = None
    ) -> httpx.Response:
        """L'aperçu de la correction du jour de cuisson, comme la fiche le demande avant d'écrire ; sans
        `cuite_le`, sans jour."""
        params: dict[str, str | list[str]] = {"portion_id": [str(part) for part in parts]}
        if cuite_le is not None:
            params["cooked_on"] = str(cuite_le)
        session = cookie(self.fabrique.session(par or self.sam))
        route = f"/api/v1/dishes/{plat}/correction-preview"
        return await self.client.get(route, params=params, headers=session)

    async def annule_la_saisie(self, saisie: dict[str, Any]) -> httpx.Response:
        route = f"/api/v1/me/meal-entries/{saisie['id']}/cancellations"
        return await self._ecrit(route, {"entry_version": saisie["version"]}, self.sam, None)

    async def _ecrit(self, route: str, corps: Any, personne: UUID, cle: UUID | None) -> httpx.Response:
        entetes = (
            cookie(self.fabrique.session(personne)) | ECRITURE | {"Idempotency-Key": f'"{cle or uuid4()}"'}
        )
        return await self.client.post(route, json=corps, headers=entetes)


@pytest.fixture
async def foyer(base: Base, monkeypatch: pytest.MonkeyPatch, fabrique: Fabrique) -> AsyncIterator[Foyer]:
    app = application_de_test(base, monkeypatch)
    foyer, autre = fabrique.foyer(), fabrique.foyer()
    sam = fabrique.personne(foyer).id
    lea = fabrique.personne(foyer).id
    eve = fabrique.personne(autre).id
    async with client_de(app) as client:
        yield Foyer(client, fabrique, foyer, sam, lea, eve, autre)


def corps_de(geste: str, parts: list[dict[str, Any]], **autres: object) -> dict[str, Any]:
    corps = {"id": str(uuid4()), "parts": parts, **autres}
    if geste == "freezings":
        corps.setdefault("release_planned", True)
    return corps


def soir_de(reponse: httpx.Response, jour: date, personne: UUID) -> dict[str, Any]:
    """La case du soir de `jour` pour `personne`, dans la semaine relue de la réponse."""
    (case,) = [
        case
        for journee in reponse.json()["week_patch"]["days"]
        if journee["day"] == jour.isoformat()
        for case in journee["meals"][1]["slots"]
        if case["person_id"] == str(personne)
    ]
    return case


def delai_d_annulation(reponse: httpx.Response) -> timedelta:
    corps = reponse.json()
    return datetime.fromisoformat(corps["undo_until"]) - datetime.fromisoformat(
        corps["week_patch"]["server_now"]
    )


async def test_jeter_des_parts_les_jette_lache_leurs_repas_et_rend_la_semaine(foyer: Foyer) -> None:
    prevue, libre = foyer.part(), foyer.part()
    demain = foyer.aujourdhui() + timedelta(days=1)
    foyer.prevoit(foyer.sam, demain, prevue)
    corps = corps_de("discards", foyer.choisies(prevue, libre))

    reponse = await foyer.geste("discards", foyer.plat(prevue), corps)

    assert reponse.status_code == 201, reponse.text
    assert {cle: reponse.json()[cle] for cle in ("outcome", "gesture_id", "released_meals", "dish")} == {
        "outcome": "done",
        "gesture_id": corps["id"],
        "released_meals": [{"day": demain.isoformat(), "meal": "dinner", "person_id": str(foyer.sam)}],
        "dish": None,  # plus aucune part vivante : la fiche se ferme
    }
    assert timedelta(seconds=29) < delai_d_annulation(reponse) <= timedelta(seconds=30)
    assert soir_de(reponse, demain, foyer.sam)["plan"] is None
    assert (foyer.etat(prevue), foyer.etat(libre)) == (("frigo", "jetee"), ("frigo", "jetee"))


async def test_jeter_une_part_sur_deux_rend_la_fiche_relue(foyer: Foyer) -> None:
    jetee, gardee = foyer.part(), foyer.part()

    reponse = await foyer.geste("discards", foyer.plat(jetee), corps_de("discards", foyer.choisies(jetee)))

    assert reponse.status_code == 201, reponse.text
    assert reponse.json()["dish"]["dish"]["dish_id"] == str(foyer.plat(gardee))
    assert [part["portion_id"] for part in reponse.json()["dish"]["portions"]] == [str(gardee)]


async def test_sortir_des_parts_les_met_au_frigo_et_offre_un_repas_de_demain(foyer: Foyer) -> None:
    sortie = foyer.part(lieu="congelateur")
    demain = foyer.aujourdhui() + timedelta(days=1)
    corps = corps_de("take-outs", foyer.choisies(sortie))

    reponse = await foyer.geste("take-outs", foyer.plat(sortie), corps)

    assert reponse.status_code == 201, reponse.text
    assert (reponse.json()["outcome"], reponse.json()["gesture_id"]) == ("done", corps["id"])
    assert timedelta(seconds=29) < delai_d_annulation(reponse) <= timedelta(seconds=30)
    assert reponse.json()["offers"] == [
        {
            "portion_id": str(sortie),
            "day": demain.isoformat(),
            "meal": "dinner",
            "person_id": str(foyer.sam),
            "slot_version": soir_de(reponse, demain, foyer.sam)["version"],
        }
    ]
    (part,) = reponse.json()["dish"]["portions"]
    assert (part["state"], part["allowed"]["freeze"]) == ("taken_out", "no")
    assert foyer.etat(sortie) == ("frigo", "decongelee")
    assert reponse.json()["released_meals"] == []


async def test_sortir_une_part_prevue_apres_sa_nouvelle_date_vide_ce_repas_et_le_dit(foyer: Foyer) -> None:
    sortie = foyer.part(lieu="congelateur")
    jeudi = foyer.aujourdhui() + timedelta(days=3)
    foyer.prevoit(foyer.lea, jeudi, sortie)

    reponse = await foyer.geste(
        "take-outs", foyer.plat(sortie), corps_de("take-outs", foyer.choisies(sortie))
    )

    assert reponse.status_code == 201, reponse.text
    assert reponse.json()["released_meals"] == [
        {"day": jeudi.isoformat(), "meal": "dinner", "person_id": str(foyer.lea)}
    ]
    assert foyer.part_du_soir(foyer.lea, jeudi) is None
    assert [offre["portion_id"] for offre in reponse.json()["offers"]] == [str(sortie)]


@pytest.mark.parametrize("lache", [True, False])
async def test_congeler_lache_les_repas_prevus_seulement_si_on_le_demande(foyer: Foyer, lache: bool) -> None:
    congelee = foyer.part()
    demain = foyer.aujourdhui() + timedelta(days=1)
    foyer.prevoit(foyer.lea, demain, congelee)
    corps = corps_de("freezings", foyer.choisies(congelee), release_planned=lache)

    reponse = await foyer.geste("freezings", foyer.plat(congelee), corps)

    assert reponse.status_code == 201, reponse.text
    liberes = [{"day": demain.isoformat(), "meal": "dinner", "person_id": str(foyer.lea)}] if lache else []
    assert reponse.json()["released_meals"] == liberes
    assert timedelta(seconds=29) < delai_d_annulation(reponse) <= timedelta(seconds=30)
    assert (soir_de(reponse, demain, foyer.lea)["plan"] is None) is lache
    assert foyer.part_du_soir(foyer.lea, demain) == (None if lache else congelee)
    assert reponse.json()["dish"]["portions"][0]["place"] == "freezer"
    assert foyer.etat(congelee) == ("congelateur", "au_frais")


@pytest.mark.parametrize("geste", GESTES)
async def test_le_meme_geste_renvoye_ne_fait_rien_de_plus(foyer: Foyer, geste: str) -> None:
    part = foyer.part(lieu="congelateur" if geste == "take-outs" else "frigo")
    if geste != "take-outs":
        foyer.prevoit(foyer.sam, foyer.aujourdhui() + timedelta(days=1), part)
    corps, cle = corps_de(geste, foyer.choisies(part)), uuid4()
    premiere = await foyer.geste(geste, foyer.plat(part), corps, cle=cle)

    meme_cle = await foyer.geste(geste, foyer.plat(part), corps, cle=cle)
    autre_cle = await foyer.geste(geste, foyer.plat(part), corps)

    assert premiere.status_code == 201, premiere.text
    effet = "offers" if geste == "take-outs" else "released_meals"
    assert premiere.json()[effet] != []
    assert (meme_cle.status_code, meme_cle.json()) == (201, premiere.json())
    assert autre_cle.status_code == 200, autre_cle.text
    rejeu = autre_cle.json()
    assert (rejeu["outcome"], rejeu["gesture_id"], rejeu["undo_until"]) == (
        "already_done",
        corps["id"],
        premiere.json()["undo_until"],
    )
    # Ce que le geste a fait est dit une fois, au premier envoi.
    assert rejeu[effet] == []
    assert rejeu["dish"] == premiere.json()["dish"]


@pytest.mark.parametrize("geste", GESTES)
async def test_un_identifiant_deja_pris_pour_un_autre_envoi_est_refuse(foyer: Foyer, geste: str) -> None:
    lieu = "congelateur" if geste == "take-outs" else "frigo"
    premiere, seconde = foyer.part(lieu=lieu), foyer.part(lieu=lieu)
    corps = corps_de(geste, foyer.choisies(premiere))
    assert (await foyer.geste(geste, foyer.plat(premiere), corps)).status_code == 201

    reponse = await foyer.geste(geste, foyer.plat(seconde), corps | {"parts": foyer.choisies(seconde)})

    assert (reponse.status_code, reponse.json()["code"]) == (409, "identifiant_deja_utilise")
    assert foyer.etat(seconde) == (lieu, "au_frais")


@pytest.mark.parametrize("geste", GESTES)
async def test_une_part_qui_a_change_refuse_tout_et_rend_la_fiche_relue(foyer: Foyer, geste: str) -> None:
    lieu = "congelateur" if geste == "take-outs" else "frigo"
    mangee, restee = foyer.part(lieu=lieu), foyer.part(lieu=lieu)
    lues = foyer.choisies(mangee, restee)
    # Léa vient de manger l'une des deux : sa version a changé depuis que Sam a ouvert la fiche.
    foyer.fabrique.admin.execute("update public.portion set state = 'mangee' where id = %s", (mangee,))

    reponse = await foyer.geste(geste, foyer.plat(restee), corps_de(geste, lues))

    assert (reponse.status_code, reponse.json()["code"]) == (409, "parts_changees")
    assert [part["portion_id"] for part in reponse.json()["dish"]["portions"]] == [str(restee)]
    assert foyer.etat(restee) == (lieu, "au_frais")


@pytest.mark.parametrize(
    ("geste", "lieu", "raison"),
    [("take-outs", "frigo", "not_frozen"), ("freezings", "congelateur", "already_frozen")],
)
async def test_une_part_que_le_geste_ne_prend_pas_dit_pourquoi(
    foyer: Foyer, geste: str, lieu: str, raison: str
) -> None:
    part = foyer.part(lieu=lieu)

    reponse = await foyer.geste(geste, foyer.plat(part), corps_de(geste, foyer.choisies(part)))

    assert (reponse.status_code, reponse.json()["code"]) == (409, "part_non_eligible")
    assert reponse.json()["parts"] == [{"portion_id": str(part), "reason": raison}]
    assert [p["portion_id"] for p in reponse.json()["dish"]["portions"]] == [str(part)]
    assert foyer.etat(part) == (lieu, "au_frais")


@pytest.mark.parametrize("geste", GESTES)
async def test_le_plat_d_un_autre_foyer_se_lit_comme_un_plat_inconnu(foyer: Foyer, geste: str) -> None:
    lieu = "congelateur" if geste == "take-outs" else "frigo"
    chez_eve = foyer.part(lieu=lieu, foyer=foyer.autre, label="Gratin d'Eve")

    etranger = await foyer.geste(geste, foyer.plat(chez_eve), corps_de(geste, foyer.choisies(chez_eve)))
    inconnu = await foyer.geste(geste, uuid4(), corps_de(geste, foyer.choisies(chez_eve)))

    for reponse in (etranger, inconnu):
        assert (reponse.status_code, reponse.json()["code"]) == (404, "introuvable")
        assert "Gratin" not in reponse.text
    assert foyer.etat(chez_eve) == (lieu, "au_frais")


@pytest.mark.parametrize("geste", GESTES)
async def test_sans_foyer_un_geste_est_refuse(foyer: Foyer, geste: str) -> None:
    part = foyer.part()
    entetes = cookie(foyer.fabrique.session(foyer.fabrique.compte())) | ECRITURE
    entetes |= {"Idempotency-Key": f'"{uuid4()}"'}

    reponse = await foyer.client.post(
        f"/api/v1/dishes/{foyer.plat(part)}/{geste}",
        json=corps_de(geste, foyer.choisies(part)),
        headers=entetes,
    )

    assert (reponse.status_code, reponse.json()["code"]) == (403, "aucun_foyer")


def _parts(nombre: int) -> list[dict[str, Any]]:
    return [{"portion_id": str(uuid4()), "version": 1} for _ in range(nombre)]


ABSENT = object()  # le champ manque au corps


@pytest.mark.parametrize(
    ("geste", "changement"),
    [
        *((geste, {"parts": []}) for geste in GESTES),
        ("discards", {"parts": _parts(51)}),
        ("take-outs", {"parts": _parts(1) * 2}),
        ("freezings", {"parts": [{"portion_id": str(uuid4()), "version": 0}]}),
        ("discards", {"parts": [{"portion_id": str(uuid4())}]}),
        ("take-outs", {"parts": [{"portion_id": str(uuid4()), "version": 1, "state": "fridge"}]}),
        ("freezings", {"release_planned": ABSENT}),
        ("discards", {"release_planned": True}),
        ("take-outs", {"id": "pas-un-identifiant"}),
    ],
)
async def test_un_corps_hors_contrat_est_refuse_sans_rien_ecrire(
    foyer: Foyer, geste: str, changement: dict[str, Any]
) -> None:
    part = foyer.part(lieu="congelateur" if geste == "take-outs" else "frigo")
    corps = corps_de(geste, foyer.choisies(part)) | changement

    reponse = await foyer.geste(
        geste, foyer.plat(part), {cle: valeur for cle, valeur in corps.items() if valeur is not ABSENT}
    )

    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides")
    assert foyer.etat(part)[1] == "au_frais"


async def test_annuler_rend_l_etat_d_avant_et_le_repas_reste_libre_reprend_sa_part(foyer: Foyer) -> None:
    part = foyer.part()
    demain = foyer.aujourdhui() + timedelta(days=1)
    foyer.prevoit(foyer.sam, demain, part)
    jete = await foyer.geste("discards", foyer.plat(part), corps_de("discards", foyer.choisies(part)))

    reponse = await foyer.annule(jete.json()["gesture_id"], par=foyer.lea)
    rejouee = await foyer.annule(jete.json()["gesture_id"])

    assert reponse.status_code == 200, reponse.text
    assert (reponse.json()["restored"], reponse.json()["not_restored"]) == ([str(part)], [])
    assert reponse.json()["lost_meals"] == []
    (rendue,) = reponse.json()["dish"]["portions"]
    assert (rendue["portion_id"], rendue["state"]) == (str(part), "fridge")
    assert rendue["planned_on"]["day"] == demain.isoformat()
    assert foyer.etat(part) == ("frigo", "au_frais")
    assert foyer.part_du_soir(foyer.sam, demain) == part
    assert (rejouee.status_code, rejouee.json()) == (200, reponse.json())


@pytest.mark.parametrize("geste", ["take-outs", "freezings"])
async def test_annuler_sortir_ou_congeler_rend_aussi_le_repas_vide(foyer: Foyer, geste: str) -> None:
    part = foyer.part(lieu="congelateur" if geste == "take-outs" else "frigo")
    # Sortie, la part n'est plus bonne que trois jours : le repas de J+3 la perd ; congelée, celui de demain.
    jour = foyer.aujourdhui() + timedelta(days=3 if geste == "take-outs" else 1)
    foyer.prevoit(foyer.lea, jour, part)
    fait = await foyer.geste(geste, foyer.plat(part), corps_de(geste, foyer.choisies(part)))
    assert fait.json()["released_meals"] != []

    reponse = await foyer.annule(fait.json()["gesture_id"])

    assert reponse.status_code == 200, reponse.text
    assert (reponse.json()["restored"], reponse.json()["lost_meals"]) == ([str(part)], [])
    assert foyer.part_du_soir(foyer.lea, jour) == part


@pytest.mark.parametrize("pris", ["une autre part", "je ne mange pas là"])
async def test_annuler_quand_le_repas_a_pris_autre_chose_rend_la_part_libre_et_le_dit(
    foyer: Foyer, pris: str
) -> None:
    part, autre = foyer.part(), foyer.part(label="Chili sin carne")
    demain = foyer.aujourdhui() + timedelta(days=1)
    foyer.prevoit(foyer.sam, demain, part)
    jete = await foyer.geste("discards", foyer.plat(part), corps_de("discards", foyer.choisies(part)))
    foyer.fabrique.admin.execute(
        "update public.meal_slot set portion_id = %s, away = %s"
        " where user_profile_id = %s and day = %s and meal = 'diner'",
        (autre if pris == "une autre part" else None, pris == "je ne mange pas là", foyer.sam, demain),
    )

    reponse = await foyer.annule(jete.json()["gesture_id"])
    rejouee = await foyer.annule(jete.json()["gesture_id"])

    assert reponse.status_code == 200, reponse.text
    assert reponse.json()["restored"] == [str(part)]
    assert reponse.json()["lost_meals"] == [
        {"day": demain.isoformat(), "meal": "dinner", "person_id": str(foyer.sam)}
    ]
    assert reponse.json()["dish"]["portions"][0]["planned_on"] is None
    assert foyer.part_du_soir(foyer.sam, demain) == (autre if pris == "une autre part" else None)
    assert rejouee.json() == reponse.json()


async def test_annuler_quand_la_case_du_repas_est_partie_la_recree_avec_sa_part(foyer: Foyer) -> None:
    part = foyer.part()
    demain = foyer.aujourdhui() + timedelta(days=1)
    foyer.prevoit(foyer.sam, demain, part)
    jete = await foyer.geste("discards", foyer.plat(part), corps_de("discards", foyer.choisies(part)))
    foyer.fabrique.admin.execute(
        "delete from public.meal_slot where user_profile_id = %s and day = %s", (foyer.sam, demain)
    )

    reponse = await foyer.annule(jete.json()["gesture_id"])

    assert (reponse.status_code, reponse.json()["lost_meals"]) == (200, [])
    assert foyer.part_du_soir(foyer.sam, demain) == part


async def test_annuler_apres_30_secondes_est_trop_tard(foyer: Foyer) -> None:
    part = foyer.part()
    jete = await foyer.geste("discards", foyer.plat(part), corps_de("discards", foyer.choisies(part)))
    foyer.fabrique.admin.execute(
        "update public.portion_gesture set created_at = created_at - interval '31 seconds' where id = %s",
        (jete.json()["gesture_id"],),
    )

    reponse = await foyer.annule(jete.json()["gesture_id"])

    assert (reponse.status_code, reponse.json()["code"]) == (409, "annulation_trop_tard")
    assert reponse.json()["dish"] is None
    assert foyer.etat(part) == ("frigo", "jetee")


async def test_le_geste_d_un_autre_foyer_ne_s_annule_pas(foyer: Foyer) -> None:
    part = foyer.part(foyer=foyer.autre)
    corps = corps_de("discards", foyer.choisies(part))
    jete = await foyer.geste("discards", foyer.plat(part), corps, par=foyer.eve)

    for geste in (jete.json()["gesture_id"], uuid4()):
        reponse = await foyer.annule(geste)
        assert (reponse.status_code, reponse.json()["code"]) == (404, "reglement_introuvable")
        assert LASAGNES not in reponse.text
    assert foyer.etat(part) == ("frigo", "jetee")


# ── Corriger et retirer (W15c) : sans identifiant de geste ni annulation ; `Idempotency-Key` rejoue. ──────
SANS_ANNULER = ("corrections", "removals")


def corps_sans_annuler(route: str, parts: list[dict[str, Any]], foyer: Foyer) -> dict[str, Any]:
    if route == "corrections":
        return {"parts": parts, "cooked_on": (foyer.aujourdhui() - timedelta(days=1)).isoformat()}
    return {"parts": parts, "reason": "fewer"}


def a_la_regle(foyer: Foyer, part: UUID, *, cuite_il_y_a: int = 0) -> None:
    """La part suit la règle : cuite il y a `cuite_il_y_a` jours, à manger 4 jours après."""
    foyer.fabrique.admin.execute(
        "update public.portion set cooked_on = %s, due_on = %s::date + 4 where id = %s",
        (
            foyer.aujourdhui() - timedelta(days=cuite_il_y_a),
            foyer.aujourdhui() - timedelta(days=cuite_il_y_a),
            part,
        ),
    )


async def test_corriger_le_jour_de_cuisson_rapproche_la_date_et_rend_la_fiche_et_la_semaine(
    foyer: Foyer,
) -> None:
    part = foyer.part()
    a_la_regle(foyer, part)
    avant_hier = foyer.aujourdhui() - timedelta(days=2)
    cle = uuid4()
    corps = {"parts": foyer.choisies(part), "cooked_on": avant_hier.isoformat()}

    reponse = await foyer.geste("corrections", foyer.plat(part), corps, cle=cle)
    rejouee = await foyer.geste("corrections", foyer.plat(part), corps, cle=cle)

    assert reponse.status_code == 200, reponse.text
    assert set(reponse.json()) == {"dish", "released_meals", "week_patch"}
    assert reponse.json()["released_meals"] == []
    assert reponse.json()["dish"]["dish"]["cooked_on"] == avant_hier.isoformat()
    (corrigee,) = reponse.json()["dish"]["portions"]
    assert corrigee["due_on"] == (avant_hier + timedelta(days=4)).isoformat()
    assert (rejouee.status_code, rejouee.json()) == (200, reponse.json())


async def test_corriger_le_jour_de_cuisson_vide_le_repas_ou_la_part_serait_a_jeter_et_le_dit(
    foyer: Foyer,
) -> None:
    part = foyer.part()
    a_la_regle(foyer, part)
    demain, dans_trois_jours = (foyer.aujourdhui() + timedelta(days=jours) for jours in (1, 3))
    foyer.prevoit(foyer.sam, demain, part)
    foyer.prevoit(foyer.lea, dans_trois_jours, part)
    corps = {"parts": foyer.choisies(part), "cooked_on": (foyer.aujourdhui() - timedelta(days=2)).isoformat()}

    reponse = await foyer.geste("corrections", foyer.plat(part), corps)

    assert reponse.status_code == 200, reponse.text
    assert reponse.json()["released_meals"] == [
        {"day": dans_trois_jours.isoformat(), "meal": "dinner", "person_id": str(foyer.lea)}
    ]
    assert foyer.part_du_soir(foyer.sam, demain) == part
    assert foyer.part_du_soir(foyer.lea, dans_trois_jours) is None


async def test_corriger_la_personne_donne_la_part_a_lea_puis_a_vous_deux(foyer: Foyer) -> None:
    part = foyer.part()

    pour_lea = await foyer.geste(
        "corrections", foyer.plat(part), {"parts": foyer.choisies(part), "for_person_id": str(foyer.lea)}
    )
    pour_vous_deux = await foyer.geste(
        "corrections", foyer.plat(part), {"parts": foyer.choisies(part), "for_person_id": None}
    )
    pour_eve = await foyer.geste(
        "corrections", foyer.plat(part), {"parts": foyer.choisies(part), "for_person_id": str(foyer.eve)}
    )

    assert pour_lea.status_code == 200, pour_lea.text
    assert pour_lea.json()["dish"]["portions"][0]["for_person_id"] == str(foyer.lea)
    assert pour_vous_deux.status_code == 200, pour_vous_deux.text
    assert pour_vous_deux.json()["dish"]["portions"][0]["for_person_id"] is None
    assert (pour_eve.status_code, pour_eve.json()["code"]) == (422, "donnees_invalides")


@pytest.mark.parametrize(
    ("decalage", "code"),
    [(1, "cible_impossible"), (0, "correction_non_prudente")],
    ids=["demain", "plus_tard"],
)
async def test_corriger_ne_va_ni_vers_le_futur_ni_plus_tard_que_la_cuisson(
    foyer: Foyer, decalage: int, code: str
) -> None:
    part = foyer.part()
    a_la_regle(foyer, part, cuite_il_y_a=1)
    corps = {
        "parts": foyer.choisies(part),
        "cooked_on": (foyer.aujourdhui() + timedelta(days=decalage)).isoformat(),
    }

    reponse = await foyer.geste("corrections", foyer.plat(part), corps)

    assert (reponse.status_code, reponse.json()["code"]) == (422, code)
    assert foyer.etat(part) == ("frigo", "au_frais")


@pytest.mark.parametrize(
    "changement",
    [{}, {"cooked_on": None}, {"cooked_on": "hier"}, {"for_person_id": "Léa"}, {"color": "rouge"}],
    ids=["rien", "jour_nul", "jour_illisible", "personne_illisible", "champ_inconnu"],
)
async def test_une_correction_hors_contrat_est_refusee(foyer: Foyer, changement: dict[str, Any]) -> None:
    part = foyer.part()

    reponse = await foyer.geste(
        "corrections", foyer.plat(part), {"parts": foyer.choisies(part), **changement}
    )

    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides")


# ── L'aperçu de la correction (0958, § 9) : les repas qu'elle lâcherait, dits avant, sans rien écrire. ──


@pytest.mark.parametrize(("suit_la_regle", "lache_le_repas_de_lea"), [(True, True), (False, False)])
async def test_l_apercu_dit_les_repas_que_la_correction_lacherait_sans_rien_ecrire(
    foyer: Foyer, suit_la_regle: bool, lache_le_repas_de_lea: bool
) -> None:
    part = foyer.part()  # sans la règle, sa date est celle de l'emballage : la correction ne la touche pas
    if suit_la_regle:
        a_la_regle(foyer, part)
    # À la règle, la correction la rend à jeter dans deux jours ; sans, elle reste bonne jusqu'au troisième.
    demain, dans_deux_jours = (foyer.aujourdhui() + timedelta(days=jours) for jours in (1, 2))
    foyer.prevoit(foyer.sam, demain, part)
    foyer.prevoit(foyer.lea, dans_deux_jours, part)
    avant_hier = foyer.aujourdhui() - timedelta(days=2)
    lues = foyer.choisies(part)

    apercu = await foyer.apercu(foyer.plat(part), [part], avant_hier)
    gardee = foyer.part_du_soir(foyer.lea, dans_deux_jours)
    corrigee = await foyer.geste(
        "corrections", foyer.plat(part), {"parts": lues, "cooked_on": avant_hier.isoformat()}
    )

    lache = [{"day": dans_deux_jours.isoformat(), "meal": "dinner", "person_id": str(foyer.lea)}]
    assert apercu.status_code == 200, apercu.text
    assert apercu.json() == {"released_meals": lache if lache_le_repas_de_lea else []}
    assert gardee == part
    # La version lue avant l'aperçu vaut encore : il n'a rien écrit.
    assert corrigee.status_code == 200, corrigee.text
    assert corrigee.json()["released_meals"] == apercu.json()["released_meals"]


@pytest.mark.parametrize(
    ("decalage", "code"),
    [(1, "cible_impossible"), (0, "correction_non_prudente")],
    ids=["demain", "plus_tard"],
)
async def test_l_apercu_refuse_comme_la_correction_un_jour_futur_ou_plus_tard(
    foyer: Foyer, decalage: int, code: str
) -> None:
    part = foyer.part()
    a_la_regle(foyer, part, cuite_il_y_a=1)

    reponse = await foyer.apercu(foyer.plat(part), [part], foyer.aujourdhui() + timedelta(days=decalage))

    assert (reponse.status_code, reponse.json()["code"]) == (422, code)


async def test_l_apercu_d_une_part_a_jeter_dit_pourquoi_avec_la_fiche_relue(foyer: Foyer) -> None:
    part = foyer.part()
    foyer.fabrique.admin.execute(
        "update public.portion set due_on = %s where id = %s", (foyer.aujourdhui(), part)
    )

    reponse = await foyer.apercu(foyer.plat(part), [part], foyer.aujourdhui() - timedelta(days=1))

    assert (reponse.status_code, reponse.json()["code"]) == (409, "part_non_eligible")
    assert reponse.json()["parts"] == [{"portion_id": str(part), "reason": "to_discard"}]
    assert [lue["portion_id"] for lue in reponse.json()["dish"]["portions"]] == [str(part)]


async def test_l_apercu_d_une_part_qui_n_est_pas_du_plat_rend_la_fiche_relue(foyer: Foyer) -> None:
    part, ailleurs = foyer.part(), foyer.part(label="Curry de pois chiches")

    reponse = await foyer.apercu(foyer.plat(part), [part, ailleurs], foyer.aujourdhui() - timedelta(days=1))

    assert (reponse.status_code, reponse.json()["code"]) == (409, "parts_changees")
    assert [lue["portion_id"] for lue in reponse.json()["dish"]["portions"]] == [str(part)]


async def test_l_apercu_chez_un_autre_foyer_se_lit_comme_un_plat_inconnu(foyer: Foyer) -> None:
    chez_eve = foyer.part(foyer=foyer.autre, label="Gratin d'Eve")
    hier = foyer.aujourdhui() - timedelta(days=1)

    etranger = await foyer.apercu(foyer.plat(chez_eve), [chez_eve], hier)
    inconnu = await foyer.apercu(uuid4(), [chez_eve], hier)
    sans_foyer = await foyer.apercu(foyer.plat(chez_eve), [chez_eve], hier, par=foyer.fabrique.compte())

    for reponse in (etranger, inconnu):
        assert (reponse.status_code, reponse.json()["code"]) == (404, "introuvable")
        assert "Gratin" not in reponse.text
    assert (sans_foyer.status_code, sans_foyer.json()["code"]) == (403, "aucun_foyer")


@pytest.mark.parametrize(
    ("nombre", "doublee", "cuite_le"),
    [(0, False, -1), (51, False, -1), (1, True, -1), (1, False, "hier"), (1, False, None)],
    ids=["aucune", "51", "doublon", "jour_illisible", "sans_jour"],
)
async def test_un_apercu_hors_contrat_est_refuse(
    foyer: Foyer, nombre: int, doublee: bool, cuite_le: int | str | None
) -> None:
    gardee = foyer.part()
    parts = [uuid4() for _ in range(nombre)] * (2 if doublee else 1)
    jour = foyer.aujourdhui() + timedelta(days=cuite_le) if isinstance(cuite_le, int) else cuite_le

    reponse = await foyer.apercu(foyer.plat(gardee), parts, jour)

    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides")
    retiree = foyer.part()
    demain = foyer.aujourdhui() + timedelta(days=1)
    foyer.prevoit(foyer.lea, demain, retiree)

    reponse = await foyer.geste(
        "removals", foyer.plat(retiree), {"parts": foyer.choisies(retiree), "reason": "fewer"}
    )

    assert reponse.status_code == 200, reponse.text
    assert set(reponse.json()) == {"dish", "released_meals", "week_patch"}
    assert reponse.json()["released_meals"] == [
        {"day": demain.isoformat(), "meal": "dinner", "person_id": str(foyer.lea)}
    ]
    assert [part["portion_id"] for part in reponse.json()["dish"]["portions"]] == [str(gardee)]
    assert soir_de(reponse, demain, foyer.lea)["plan"] is None
    assert (
        foyer.fabrique.admin.execute("select 1 from public.portion where id = %s", (retiree,)).fetchone()
        is None
    )


@pytest.mark.parametrize(("perimee_depuis", "statut"), [(7, 200), (6, 409)])
async def test_je_l_ai_mangee_retire_une_part_a_jeter_depuis_7_jours(
    foyer: Foyer, perimee_depuis: int, statut: int
) -> None:
    part = foyer.part()
    foyer.fabrique.admin.execute(
        "update public.portion set due_on = %s where id = %s",
        (foyer.aujourdhui() - timedelta(days=perimee_depuis), part),
    )

    reponse = await foyer.geste(
        "removals", foyer.plat(part), {"parts": foyer.choisies(part), "reason": "ate_it"}
    )

    assert reponse.status_code == statut, reponse.text
    if statut == 409:
        assert reponse.json()["code"] == "part_non_eligible"
        assert reponse.json()["parts"] == [{"portion_id": str(part), "reason": "still_notable"}]
        assert foyer.etat(part) == ("frigo", "au_frais")


@pytest.mark.parametrize("raison", [None, "discard", "lost"])
async def test_un_retrait_sans_raison_du_contrat_est_refuse(foyer: Foyer, raison: object) -> None:
    part = foyer.part()

    reponse = await foyer.geste(
        "removals", foyer.plat(part), {"parts": foyer.choisies(part), "reason": raison}
    )

    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides")
    assert foyer.etat(part) == ("frigo", "au_frais")


@pytest.mark.parametrize("route", SANS_ANNULER)
async def test_corriger_ou_retirer_une_part_qui_a_change_rend_la_fiche_relue(
    foyer: Foyer, route: str
) -> None:
    mangee, restee = foyer.part(), foyer.part()
    lues = foyer.choisies(mangee, restee)
    foyer.fabrique.admin.execute("update public.portion set state = 'mangee' where id = %s", (mangee,))

    reponse = await foyer.geste(route, foyer.plat(restee), corps_sans_annuler(route, lues, foyer))

    assert (reponse.status_code, reponse.json()["code"]) == (409, "parts_changees")
    assert [part["portion_id"] for part in reponse.json()["dish"]["portions"]] == [str(restee)]
    assert foyer.etat(restee) == ("frigo", "au_frais")


@pytest.mark.parametrize("route", SANS_ANNULER)
async def test_corriger_ou_retirer_une_part_a_jeter_dit_pourquoi(foyer: Foyer, route: str) -> None:
    part = foyer.part()
    foyer.fabrique.admin.execute(
        "update public.portion set due_on = %s where id = %s", (foyer.aujourdhui(), part)
    )

    reponse = await foyer.geste(
        route, foyer.plat(part), corps_sans_annuler(route, foyer.choisies(part), foyer)
    )

    assert (reponse.status_code, reponse.json()["code"]) == (409, "part_non_eligible")
    assert reponse.json()["parts"] == [{"portion_id": str(part), "reason": "to_discard"}]
    assert foyer.etat(part) == ("frigo", "au_frais")


@pytest.mark.parametrize("route", SANS_ANNULER)
async def test_corriger_ou_retirer_chez_un_autre_foyer_se_lit_comme_un_plat_inconnu(
    foyer: Foyer, route: str
) -> None:
    chez_eve = foyer.part(foyer=foyer.autre, label="Gratin d'Eve")

    etranger = await foyer.geste(
        route, foyer.plat(chez_eve), corps_sans_annuler(route, foyer.choisies(chez_eve), foyer)
    )
    inconnu = await foyer.geste(route, uuid4(), corps_sans_annuler(route, foyer.choisies(chez_eve), foyer))
    sans_foyer = await foyer.geste(
        route,
        foyer.plat(chez_eve),
        corps_sans_annuler(route, foyer.choisies(chez_eve), foyer),
        par=foyer.fabrique.compte(),
    )

    for reponse in (etranger, inconnu):
        assert (reponse.status_code, reponse.json()["code"]) == (404, "introuvable")
        assert "Gratin" not in reponse.text
    assert (sans_foyer.status_code, sans_foyer.json()["code"]) == (403, "aucun_foyer")
    assert foyer.etat(chez_eve) == ("frigo", "au_frais")


@pytest.mark.parametrize(
    "parts",
    [[], _parts(51), _parts(1) * 2, [{"portion_id": str(uuid4()), "version": 0}]],
    ids=["aucune", "51", "doublon", "version_0"],
)
@pytest.mark.parametrize("route", SANS_ANNULER)
async def test_corriger_ou_retirer_des_parts_hors_contrat_est_refuse(
    foyer: Foyer, route: str, parts: list[dict[str, Any]]
) -> None:
    part = foyer.part()

    reponse = await foyer.geste(route, foyer.plat(part), corps_sans_annuler(route, parts, foyer))

    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides")


# « En manger une » (W15c, § 9) : les parts choisies deviennent le repas montré, à la place du plat prévu.


def repas_d_hier(foyer: Foyer, parts: list[dict[str, Any]], **autres: object) -> dict[str, Any]:
    hier = foyer.aujourdhui() - timedelta(days=1)
    return {"id": str(uuid4()), "parts": parts, "day": hier.isoformat(), "meal": "dinner", **autres}


def saisie_du_soir(foyer: Foyer, jour: date) -> tuple[Any, ...]:
    ligne = foyer.fabrique.admin.execute(
        "select state, portion_id from public.meal_slot"
        " where user_profile_id = %s and day = %s and meal = 'diner'",
        (foyer.sam, jour),
    ).fetchone()
    assert ligne is not None
    return tuple(ligne)


async def test_en_manger_une_remplace_le_plat_prevu_et_rend_la_saisie_la_fiche_et_le_morceau(
    foyer: Foyer,
) -> None:
    prevue = foyer.part()
    mangee, restee = foyer.part(label="Curry", cuite_il_y_a=1), foyer.part(label="Curry", cuite_il_y_a=1)
    hier = foyer.aujourdhui() - timedelta(days=1)
    foyer.prevoit(foyer.sam, hier, prevue)
    corps = repas_d_hier(foyer, foyer.choisies(mangee))

    reponse = await foyer.geste("eatings", foyer.plat(mangee), corps)

    assert reponse.status_code == 201, reponse.text
    assert reponse.headers["location"] == f"/api/v1/me/meal-entries/{corps['id']}"
    sortie = reponse.json()
    assert sortie.keys() == {"entry", "release_offer", "lost_meals", "replacement_offers", "dish", "patch"}
    assert sortie["entry"] == {
        "id": corps["id"],
        "version": 1,
        "kind": "meal",
        "day": hier.isoformat(),
        "meal": "dinner",
    }
    assert (sortie["release_offer"], sortie["lost_meals"], sortie["replacement_offers"]) == (None, [], [])
    assert [part["portion_id"] for part in sortie["dish"]["portions"]] == [str(restee)]
    assert sortie["patch"]["outcome"] == "done"
    assert foyer.etat(mangee) == ("frigo", "mangee")
    # La part prévue n'est pas mangée : elle reste au frigo, son devenir à décider.
    assert foyer.etat(prevue) == ("frigo", "au_frais")
    assert saisie_du_soir(foyer, hier) == ("mange", None)


async def test_en_manger_une_puis_annuler_rend_les_parts_et_le_plat_prevu(foyer: Foyer) -> None:
    prevue, mangee = foyer.part(), foyer.part(label="Curry", cuite_il_y_a=1)
    hier = foyer.aujourdhui() - timedelta(days=1)
    foyer.prevoit(foyer.sam, hier, prevue)
    corps = repas_d_hier(foyer, foyer.choisies(mangee))
    saisie = (await foyer.geste("eatings", foyer.plat(mangee), corps)).json()["entry"]

    reponse = await foyer.annule_la_saisie(saisie)

    assert (reponse.status_code, reponse.json()["restored_planned"]) == (200, True), reponse.text
    assert foyer.etat(mangee) == ("frigo", "au_frais")
    assert saisie_du_soir(foyer, hier) == ("prevu", prevue)


async def test_en_manger_une_renvoyee_ne_mange_rien_de_plus(foyer: Foyer) -> None:
    premiere, seconde = foyer.part(label="Curry", cuite_il_y_a=1), foyer.part(label="Curry", cuite_il_y_a=1)
    corps, cle = repas_d_hier(foyer, foyer.choisies(premiere)), uuid4()
    envoi = await foyer.geste("eatings", foyer.plat(premiere), corps, cle=cle)

    meme_cle = await foyer.geste("eatings", foyer.plat(premiere), corps, cle=cle)
    autre_cle = await foyer.geste("eatings", foyer.plat(premiere), corps)
    autres_parts = await foyer.geste(
        "eatings", foyer.plat(seconde), corps | {"parts": foyer.choisies(seconde)}
    )

    assert envoi.status_code == 201, envoi.text
    assert (meme_cle.status_code, meme_cle.json()) == (201, envoi.json())
    assert autre_cle.status_code == 200, autre_cle.text
    assert "location" not in autre_cle.headers
    assert autre_cle.json()["entry"] == envoi.json()["entry"]
    assert autre_cle.json()["patch"]["outcome"] == "already_done"
    assert (autres_parts.status_code, autres_parts.json()["code"]) == (409, "identifiant_deja_utilise")
    assert foyer.etat(seconde) == ("frigo", "au_frais")


async def test_en_manger_une_qui_a_change_rend_409_et_la_fiche_relue(foyer: Foyer) -> None:
    mangee, restee = foyer.part(label="Curry"), foyer.part(label="Curry")
    lues = foyer.choisies(mangee, restee)
    foyer.fabrique.admin.execute("update public.portion set state = 'mangee' where id = %s", (mangee,))

    reponse = await foyer.geste("eatings", foyer.plat(restee), repas_d_hier(foyer, lues))

    assert (reponse.status_code, reponse.json()["code"]) == (409, "parts_changees")
    assert [part["portion_id"] for part in reponse.json()["dish"]["portions"]] == [str(restee)]
    assert foyer.etat(restee) == ("frigo", "au_frais")


async def test_en_manger_une_quand_la_part_prevue_ne_prend_pas_son_devenir_dit_pourquoi(foyer: Foyer) -> None:
    sortie, mangee = foyer.part(lieu="congelateur"), foyer.part(label="Curry", cuite_il_y_a=1)
    foyer.fabrique.admin.execute("update public.portion set location = 'frigo' where id = %s", (sortie,))
    foyer.prevoit(foyer.sam, foyer.aujourdhui() - timedelta(days=1), sortie)
    corps = repas_d_hier(foyer, foyer.choisies(mangee), part_fate="freezer")

    reponse = await foyer.geste("eatings", foyer.plat(mangee), corps)

    assert (reponse.status_code, reponse.json()["code"]) == (409, "part_non_eligible")
    assert reponse.json()["parts"] == [{"portion_id": str(sortie), "reason": "taken_out"}]
    assert [part["portion_id"] for part in reponse.json()["dish"]["portions"]] == [str(mangee)]
    assert foyer.etat(mangee) == ("frigo", "au_frais")


async def test_en_manger_une_chez_un_autre_foyer_se_lit_comme_un_plat_inconnu(foyer: Foyer) -> None:
    chez_eve = foyer.part(foyer=foyer.autre, label="Gratin d'Eve")
    corps = repas_d_hier(foyer, foyer.choisies(chez_eve))

    etranger = await foyer.geste("eatings", foyer.plat(chez_eve), corps)
    inconnu = await foyer.geste("eatings", uuid4(), corps)
    sans_foyer = await foyer.geste("eatings", foyer.plat(chez_eve), corps, par=foyer.fabrique.compte())

    for reponse in (etranger, inconnu):
        assert (reponse.status_code, reponse.json()["code"]) == (404, "introuvable")
        assert "Gratin" not in reponse.text
    assert (sans_foyer.status_code, sans_foyer.json()["code"]) == (403, "aucun_foyer")
    assert foyer.etat(chez_eve) == ("frigo", "au_frais")


@pytest.mark.parametrize("decalage", [1, -8])
async def test_en_manger_une_a_venir_ou_trop_ancienne_est_impossible(foyer: Foyer, decalage: int) -> None:
    part = foyer.part(label="Curry")
    jour = foyer.aujourdhui() + timedelta(days=decalage)

    reponse = await foyer.geste(
        "eatings", foyer.plat(part), repas_d_hier(foyer, foyer.choisies(part), day=jour.isoformat())
    )

    assert (reponse.status_code, reponse.json()["code"]) == (422, "cible_impossible")
    assert foyer.etat(part) == ("frigo", "au_frais")


@pytest.mark.parametrize(
    "changement",
    [
        {"parts": []},
        {"parts": _parts(1) * 2},
        {"meal": "breakfast"},
        {"day": ABSENT},
        {"expired_ok": None},
        {"part_fate": "garbage"},
        {"release_planned": True},
    ],
)
async def test_en_manger_une_hors_contrat_est_refuse_sans_rien_ecrire(
    foyer: Foyer, changement: dict[str, Any]
) -> None:
    part = foyer.part(label="Curry")
    corps = repas_d_hier(foyer, foyer.choisies(part)) | changement

    reponse = await foyer.geste(
        "eatings", foyer.plat(part), {cle: valeur for cle, valeur in corps.items() if valeur is not ABSENT}
    )

    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides")
    assert foyer.etat(part) == ("frigo", "au_frais")
