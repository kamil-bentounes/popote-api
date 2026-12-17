"""`/budget/operations`, `/budget/label-choices`, `/budget/operation-validations` : ranger le compte joint.

Sam et Léa ont un foyer, avec une charge fixe (EDF, 69 €) et un poste (Courses) ; Eve en a un autre. Les
opérations sont écrites telles qu'une lecture du joint les aurait classées (le classement est éprouvé dans
`test_budget_rangement.py`) : ici, ce que les routes en lisent, en écrivent et en refusent.
"""

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import pytest
from _budget_http import INJECTION, Acteur, Monde

from popote_api.api import budget_operations

pytestmark = pytest.mark.integration

OPERATIONS = "/api/v1/budget/operations"
CHOIX = "/api/v1/budget/label-choices"
VALIDATIONS = "/api/v1/budget/operation-validations"


@dataclass
class Foyer:
    monde: Monde
    id: UUID
    edf: UUID
    courses: UUID
    place_sam: UUID
    place_lea: UUID

    def operation(
        self,
        jour: str,
        centimes: int,
        libelle: str,
        *,
        etat: str = "to_tell",
        genre: str | None = None,
        cible: UUID | None = None,
        estimee: bool = False,
        question: str | None = None,
        mois: str | None = None,
        valideur: Acteur | None = None,
        titulaire: Acteur | None = None,
        foyer: UUID | None = None,
    ) -> UUID:
        """Une opération du joint (ou du perso de `titulaire`), telle que le classement l'aurait laissée."""
        ligne = self.monde.fabrique.admin.execute(
            "insert into public.budget_operation (household_id, scope, owner_person_id, op_date,"
            " amount_cents, label, dedupe_key, state, label_kind, charge_id, transfer_seat_id, estimated,"
            " household_question, counted_month, validated_at, validated_by)"
            " values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
            " case when %s <> 'history' then coalesce(%s::date, date_trunc('month', %s::date)::date) end,"
            " case when %s::uuid is not null then now() end, %s) returning id",
            (
                foyer or self.id, "personal" if titulaire else "household",
                titulaire.id if titulaire else None,
                jour, centimes, libelle, uuid4().bytes * 2, etat, genre,
                cible if genre in ("post", "fixed") else None, cible if genre == "transfer" else None,
                estimee, question, etat, mois, jour,
                valideur.id if valideur else None, valideur.id if valideur else None,
            ),
        ).fetchone()  # fmt: skip
        assert ligne is not None
        return ligne[0]  # type: ignore[no-any-return]

    def version(self, operation: UUID) -> int:
        ligne = self.monde.fabrique.admin.execute(
            "select version from public.budget_operation where id = %s", (operation,)
        ).fetchone()
        assert ligne is not None
        return ligne[0]  # type: ignore[no-any-return]


def _foyer_de(monde: Monde, acteur: Acteur) -> UUID:
    ligne = monde.fabrique.admin.execute(
        "select household_id from public.user_profile where id = %s", (acteur.id,)
    ).fetchone()
    assert ligne is not None
    return ligne[0]  # type: ignore[no-any-return]


def _charge(monde: Monde, foyer: UUID, libelle: str, nature: str, centimes: int) -> UUID:
    ligne = monde.fabrique.admin.execute(
        "insert into public.budget_charge (id, household_id, scope, label, theme, amount_cents, period,"
        " nature, natural_key) values (gen_random_uuid(), %s, 'shared', %s, 4, %s, 'month', %s, %s)"
        " returning id",
        (foyer, libelle, centimes, nature, libelle.lower()),
    ).fetchone()
    assert ligne is not None
    return ligne[0]  # type: ignore[no-any-return]


@pytest.fixture
async def foyer(monde: Monde) -> Foyer:
    await monde.sam.brouillon()
    await monde.lea.brouillon()
    for acteur, prenom in ((monde.sam, "Sam"), (monde.lea, "Léa")):
        monde.fabrique.admin.execute(
            "update public.user_profile set display_name = %s where id = %s", (prenom, acteur.id)
        )
    identifiant = _foyer_de(monde, monde.sam)
    return Foyer(
        monde,
        identifiant,
        edf=_charge(monde, identifiant, "EDF", "fixed", 6900),
        courses=_charge(monde, identifiant, "Courses", "post", 50000),
        place_sam=await monde.sam.ma_place(),
        place_lea=await monde.lea.ma_place(),
    )


def si_match(version: int) -> dict[str, str]:
    return {"If-Match": f'"v{version}"'}


def ids(reponse: Any) -> list[str]:
    return [o["id"] for o in reponse.json()["items"]]


# ── La liste ──────────────────────────────────────────────────────────────────────────────────────────


async def test_la_liste_rend_les_operations_du_joint_la_plus_recente_d_abord(foyer: Foyer) -> None:
    monde = foyer.monde
    await monde.eve.brouillon()
    edf = foyer.operation(
        "2026-12-01", -6900, "PRLV EDF 0423", etat="proposed", genre="fixed", cible=foyer.edf
    )
    vir = foyer.operation("2026-12-03", 65000, "VIR", question="whose_transfer")
    courses = foyer.operation(
        "2026-12-02",
        -4520,
        "CB CARREFOUR",
        etat="validated",
        genre="post",
        cible=foyer.courses,
        valideur=monde.lea,
    )
    foyer.operation("2026-10-30", -1000, "HISTORIQUE", etat="history")
    foyer.operation("2026-12-04", -700, "CB PERSO DE LEA", titulaire=monde.lea)
    foyer.operation("2026-12-05", -800, "CB EVE", foyer=_foyer_de(monde, monde.eve))

    tout = await monde.sam.lit(OPERATIONS)
    assert tout.status_code == 200
    assert ids(tout) == [str(vir), str(courses), str(edf)]
    assert tout.json()["next_cursor"] is None
    assert ids(await monde.sam.lit(f"{OPERATIONS}?status=to_sort")) == [str(vir), str(edf)]
    [validee] = (await monde.sam.lit(f"{OPERATIONS}?status=validated")).json()["items"]
    assert validee == {
        "id": str(courses),
        "version": 1,
        "date": "2026-12-02",
        "counted_month": "2026-12",
        "direction": "debit",
        "amount": {"amount_cents": -4520, "currency": "EUR"},
        "bank_label": "CB CARREFOUR",
        "label": {
            "kind": "post", "charge_id": str(foyer.courses), "charge_label": "Courses",
            "seat_id": None, "seat_name": None,
        },
        "status": "validated",
        "estimated": False,
        "chosen": False,
        "question": None,
        "validated_at": validee["validated_at"],
        "validated_by": {"first_name": "Léa", "is_me": False},
        "scope": "household",
        "owner": None,
        "transfer_answers": [],
    }  # fmt: skip
    a_dire = tout.json()["items"][0]
    assert (a_dire["direction"], a_dire["label"], a_dire["question"], a_dire["status"]) == (
        "credit",
        None,
        "whose_transfer",
        "to_sort",
    )


async def test_le_libelle_est_une_donnee_rendue_telle_quelle_et_jamais_journalisee(
    foyer: Foyer, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    operation = foyer.operation("2026-12-01", -98765, INJECTION)
    lue = (await foyer.monde.sam.lit(OPERATIONS)).json()["items"]
    assert [(o["bank_label"], o["label"]) for o in lue] == [(INJECTION, None)]
    reponse = await foyer.monde.sam.ecrit(
        "PATCH",
        f"{OPERATIONS}/{operation}",
        {"label": {"kind": "other"}, "remember_rule": True},
        **si_match(1),
    )
    assert reponse.status_code == 200
    assert reponse.json()["operation"]["bank_label"] == INJECTION
    assert INJECTION not in caplog.text
    assert "98765" not in caplog.text


async def test_la_liste_se_filtre_par_mois_compte_et_par_charge(foyer: Foyer) -> None:
    novembre = foyer.operation(
        "2026-11-28", -3000, "CB LIDL", etat="proposed", genre="post", cible=foyer.courses
    )
    # Arrivée après le point de novembre : comptée en décembre, sa date ne change pas.
    tardive = foyer.operation(
        "2026-11-30", -2000, "CB MONOP", etat="validated", genre="post", cible=foyer.courses,
        mois="2026-12-01", valideur=foyer.monde.sam,
    )  # fmt: skip
    edf = foyer.operation("2026-12-01", -6900, "PRLV EDF", etat="proposed", genre="fixed", cible=foyer.edf)
    sam = foyer.monde.sam
    assert ids(await sam.lit(f"{OPERATIONS}?month=2026-11")) == [str(novembre)]
    assert ids(await sam.lit(f"{OPERATIONS}?month=2026-12")) == [str(edf), str(tardive)]
    assert ids(await sam.lit(f"{OPERATIONS}?charge_id={foyer.courses}")) == [str(tardive), str(novembre)]
    assert ids(await sam.lit(f"{OPERATIONS}?month=2026-12&charge_id={foyer.courses}&status=validated")) == [
        str(tardive)
    ]
    assert ids(await sam.lit(f"{OPERATIONS}?charge_id={uuid4()}")) == []


@pytest.mark.parametrize("requete", ["month=2026-13", "month=2026-1", "month=2026-12-01", "month=٢٠٢٦-12",
                                     "status=history", "status=proposed", "charge_id=edf"])  # fmt: skip
async def test_un_filtre_hors_format_rend_422(foyer: Foyer, requete: str) -> None:
    reponse = await foyer.monde.sam.lit(f"{OPERATIONS}?{requete}")
    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides")


async def test_la_liste_se_pagine_par_jour_puis_par_identifiant(foyer: Foyer) -> None:
    ops = [foyer.operation("2026-12-01", -100 * rang, f"CB {rang}") for rang in range(1, 4)]
    ops.append(foyer.operation("2026-11-30", -500, "CB VEILLE"))
    sam = foyer.monde.sam
    premiere = (await sam.lit(f"{OPERATIONS}?limit=2")).json()
    suite = (await sam.lit(f"{OPERATIONS}?limit=2&cursor={premiere['next_cursor']}")).json()
    attendu = [str(o) for o in sorted(ops[:3], key=str, reverse=True)] + [str(ops[3])]
    assert [o["id"] for o in premiere["items"] + suite["items"]] == attendu
    assert suite["next_cursor"] is None
    foyer.monde.fabrique.admin.execute(
        "insert into public.budget_label_rule (household_id, pattern, target_kind, created_by)"
        " select %s, 'motif ' || n, 'other', %s from generate_series(1, 2) n",
        (foyer.id, sam.id),
    )
    d_une_autre_liste = (await sam.lit("/api/v1/budget/label-rules?limit=1")).json()["next_cursor"]
    refus = await sam.lit(f"{OPERATIONS}?cursor={d_une_autre_liste}")
    assert (refus.status_code, refus.json()["code"]) == (400, "curseur_invalide")


async def test_sans_foyer_rien_ne_se_lit(monde: Monde) -> None:
    reponse = await monde.orpheline.lit(OPERATIONS)
    assert (reponse.status_code, reponse.json()["code"]) == (403, "aucun_foyer")


# ── Les choix ─────────────────────────────────────────────────────────────────────────────────────────


async def test_un_debit_ne_propose_jamais_un_virement_et_un_credit_que_des_virements(foyer: Foyer) -> None:
    debit = foyer.operation("2026-12-01", -4520, "CB")
    credit = foyer.operation("2026-12-01", 65000, "VIR")
    sam = foyer.monde.sam
    choix_du_debit = (await sam.lit(f"{CHOIX}?operation_id={debit}")).json()["choices"]
    assert [(c["kind"], c["charge_id"], c["charge_label"]) for c in choix_du_debit] == [
        ("post", str(foyer.courses), "Courses"), ("fixed", str(foyer.edf), "EDF"),
        ("advance_refund", None, None), ("not_shared", None, None), ("other", None, None),
    ]  # fmt: skip
    choix_du_credit = (await sam.lit(f"{CHOIX}?operation_id={credit}")).json()["choices"]
    assert [(c["kind"], c["seat_id"], c["seat_name"]) for c in choix_du_credit] == [
        ("transfer", str(foyer.place_sam), "Sam"), ("transfer", str(foyer.place_lea), "Léa"),
        ("not_shared", None, None), ("other", None, None),
    ]  # fmt: skip


async def test_les_choix_d_une_operation_d_ailleurs_sont_introuvables(foyer: Foyer) -> None:
    await foyer.monde.eve.brouillon()
    d_eve = foyer.operation("2026-12-01", -800, "CB", foyer=_foyer_de(foyer.monde, foyer.monde.eve))
    historique = foyer.operation("2026-10-01", -800, "CB", etat="history")
    for operation in (d_eve, historique, uuid4()):
        reponse = await foyer.monde.sam.lit(f"{CHOIX}?operation_id={operation}")
        assert (reponse.status_code, reponse.json()["code"]) == (404, "operation_introuvable")
    sans_operation = await foyer.monde.sam.lit(CHOIX)
    assert sans_operation.status_code == 422


# ── L'étiquette ───────────────────────────────────────────────────────────────────────────────────────


async def test_corriger_une_etiquette_la_pose_et_retient_le_libelle(foyer: Foyer) -> None:
    operation = foyer.operation("2026-12-01", -1250, "CB BURGER EXPRESS 0423", etat="proposed", genre="other")
    reponse = await foyer.monde.sam.ecrit(
        "PATCH",
        f"{OPERATIONS}/{operation}",
        {"label": {"kind": "post", "charge_id": str(foyer.courses)}, "remember_rule": True},
        **si_match(1),
    )
    assert reponse.status_code == 200
    assert reponse.headers["etag"] == '"v2"'
    corps = reponse.json()
    assert corps["operation"]["version"] == 2
    assert corps["operation"]["label"]["charge_id"] == str(foyer.courses)
    assert (corps["operation"]["status"], corps["operation"]["estimated"]) == ("to_sort", False)
    regle = corps["retained_rule"]
    assert (regle["pattern"], regle["target"]["kind"], regle["source"]) == (
        "cb burger express",
        "post",
        "correction",
    )
    assert regle["created_by"] == {"first_name": "Sam", "is_me": True}
    retenues = (await foyer.monde.lea.lit("/api/v1/budget/label-rules")).json()["items"]
    assert [r["id"] for r in retenues] == [regle["id"]]


async def test_une_charge_fixe_choisie_a_la_main_ne_se_dit_pas_reconnue(foyer: Foyer) -> None:
    # Spec Budget § 8 : « charge du mois » dit que Popote a reconnu la charge, jamais une étiquette choisie.
    monde = foyer.monde
    reconnue = foyer.operation(
        "2026-12-01", -6900, "PRLV EDF 0423", etat="proposed", genre="fixed", cible=foyer.edf
    )
    a_dire = foyer.operation("2026-12-02", -3611, "OPERATION SECOND 11")
    salle = _charge_a_moi(monde, foyer.id, foyer.place_sam, "Salle de sport", "fixed")
    perso = foyer.operation("2026-12-03", -2990, "PRLV FITNESS PARK", titulaire=monde.sam)

    for operation, charge in ((a_dire, foyer.edf), (perso, salle)):
        reponse = await monde.sam.ecrit(
            "PATCH",
            f"{OPERATIONS}/{operation}",
            {"label": {"kind": "fixed", "charge_id": str(charge)}, "remember_rule": False},
            **si_match(1),
        )
        assert reponse.status_code == 200
        assert reponse.json()["operation"]["chosen"] is True

    lues = (await monde.sam.lit(f"{OPERATIONS}?status=to_sort")).json()["items"]
    assert {o["id"]: (o["label"]["kind"], o["chosen"]) for o in lues} == {
        str(reconnue): ("fixed", False),
        str(a_dire): ("fixed", True),
        str(perso): ("fixed", True),
    }


async def test_la_regle_retenue_est_celle_du_libelle_meme_quand_le_foyer_en_a_d_autres(foyer: Foyer) -> None:
    for libelle in ("CB TOTAL ENERGIES 0423", "PRLV SEPA EDF 0423"):
        operation = foyer.operation("2026-12-01", -6500, libelle, etat="proposed", genre="other")
        reponse = await foyer.monde.sam.ecrit(
            "PATCH",
            f"{OPERATIONS}/{operation}",
            {"label": {"kind": "post", "charge_id": str(foyer.courses)}, "remember_rule": True},
            **si_match(1),
        )
        assert reponse.status_code == 200
    retenue = reponse.json()["retained_rule"]
    retenues = (await foyer.monde.sam.lit("/api/v1/budget/label-rules")).json()["items"]
    assert [r["id"] for r in retenues if r["pattern"] == "prlv sepa edf"] == [retenue["id"]]
    assert retenue["pattern"] == "prlv sepa edf"


async def test_un_virement_se_range_a_la_place_de_quelqu_un(foyer: Foyer) -> None:
    operation = foyer.operation("2026-12-01", 37200, "VIR")
    reponse = await foyer.monde.lea.ecrit(
        "PATCH",
        f"{OPERATIONS}/{operation}",
        {"label": {"kind": "transfer", "seat_id": str(foyer.place_lea)}, "remember_rule": False},
        **si_match(1),
    )
    assert reponse.status_code == 200
    corps = reponse.json()
    assert corps["retained_rule"] is None
    assert corps["operation"]["label"] == {
        "kind": "transfer", "charge_id": None, "charge_label": None,
        "seat_id": str(foyer.place_lea), "seat_name": "Léa",
    }  # fmt: skip
    assert corps["operation"]["question"] is None


async def test_une_etiquette_hors_de_la_liste_est_refusee(foyer: Foyer) -> None:
    debit = foyer.operation("2026-12-01", -4520, "CB")
    sam = foyer.monde.sam
    for etiquette in (
        {"kind": "transfer", "seat_id": str(foyer.place_sam)},  # un débit n'est jamais « le virement de Sam »
        {"kind": "post", "charge_id": str(foyer.edf)},  # EDF est une charge fixe, pas un poste
        {"kind": "post", "charge_id": str(uuid4())},
        {"kind": "leftover_take"},
    ):
        reponse = await sam.ecrit(
            "PATCH", f"{OPERATIONS}/{debit}", {"label": etiquette, "remember_rule": False}, **si_match(1)
        )
        assert (reponse.status_code, reponse.json()["code"]) == (422, "etiquette_hors_liste"), etiquette
    assert foyer.version(debit) == 1


UN = "00000000-0000-0000-0000-000000000001"


@pytest.mark.parametrize(
    "etiquette",
    [
        {"kind": "post"},
        {"kind": "transfer"},
        {"kind": "other", "charge_id": UN},
        {"kind": "post", "charge_id": UN, "seat_id": UN},
        {"kind": "advance_refund", "seat_id": UN},
        {"kind": "inconnue"},
    ],
)  # fmt: skip
async def test_une_etiquette_mal_formee_rend_422(foyer: Foyer, etiquette: dict[str, str]) -> None:
    debit = foyer.operation("2026-12-01", -4520, "CB")
    reponse = await foyer.monde.sam.ecrit(
        "PATCH", f"{OPERATIONS}/{debit}", {"label": etiquette, "remember_rule": False}, **si_match(1)
    )
    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides")


async def test_une_reprise_du_reste_ne_se_retient_pas(foyer: Foyer) -> None:
    debit = foyer.operation("2026-12-01", -3900, "VIR REPRISE")
    reponse = await foyer.monde.sam.ecrit(
        "PATCH",
        f"{OPERATIONS}/{debit}",
        {"label": {"kind": "leftover_take"}, "remember_rule": True},
        **si_match(1),
    )
    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides")
    # Le corps est une union sans étiquette (avec la réponse au double paiement) : Pydantic préfixe le chemin
    # du nom de la variante refusée.
    assert reponse.json()["errors"][0]["pointer"] == "/ChangementDEtiquette/remember_rule"


async def test_une_version_perimee_rend_412_avec_l_operation_a_jour(foyer: Foyer) -> None:
    operation = foyer.operation("2026-12-01", -4520, "CB", etat="proposed", genre="other")
    corps = {"label": {"kind": "not_shared"}, "remember_rule": False}
    assert (
        await foyer.monde.lea.ecrit("PATCH", f"{OPERATIONS}/{operation}", corps, **si_match(1))
    ).status_code == 200
    reponse = await foyer.monde.sam.ecrit(
        "PATCH",
        f"{OPERATIONS}/{operation}",
        {"label": {"kind": "other"}, "remember_rule": False},
        **si_match(1),
    )
    assert (reponse.status_code, reponse.json()["code"]) == (412, "precondition_echouee")
    assert reponse.headers["etag"] == '"v2"'
    courante = reponse.json()["current"]
    assert (courante["id"], courante["version"], courante["label"]["kind"]) == (
        str(operation),
        2,
        "not_shared",
    )
    sans_version = await foyer.monde.sam.ecrit("PATCH", f"{OPERATIONS}/{operation}", corps)
    assert (sans_version.status_code, sans_version.json()["code"]) == (428, "precondition_requise")


async def test_une_operation_d_ailleurs_ne_se_corrige_pas(foyer: Foyer) -> None:
    monde = foyer.monde
    await monde.eve.brouillon()
    d_eve = foyer.operation("2026-12-01", -800, "CB", foyer=_foyer_de(monde, monde.eve))
    historique = foyer.operation("2026-10-01", -800, "CB", etat="history")
    for operation in (d_eve, historique, uuid4()):
        reponse = await monde.sam.ecrit(
            "PATCH",
            f"{OPERATIONS}/{operation}",
            {"label": {"kind": "other"}, "remember_rule": False},
            **si_match(1),
        )
        assert (reponse.status_code, reponse.json()["code"]) == (404, "operation_introuvable")
    assert (foyer.version(d_eve), foyer.version(historique)) == (1, 1)


async def test_cinq_cents_regles_retenues_refusent_d_en_retenir_une_de_plus(foyer: Foyer) -> None:
    foyer.monde.fabrique.admin.execute(
        "insert into public.budget_label_rule (household_id, pattern, target_kind, created_by)"
        " select %s, 'motif ' || n, 'other', %s from generate_series(1, 500) n",
        (foyer.id, foyer.monde.sam.id),
    )
    operation = foyer.operation("2026-12-01", -1250, "CB BURGER EXPRESS", etat="proposed", genre="other")
    reponse = await foyer.monde.sam.ecrit(
        "PATCH",
        f"{OPERATIONS}/{operation}",
        {"label": {"kind": "not_shared"}, "remember_rule": True},
        **si_match(1),
    )
    assert (reponse.status_code, reponse.json()["code"]) == (409, "trop_de_regles")
    assert foyer.version(operation) == 1


async def test_une_operation_d_un_mois_dont_le_point_est_valide_ne_se_corrige_plus(
    foyer: Foyer, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Le point du mois vient avec C9 : d'ici là, la base ne rend jamais `mois_valide` ; sa traduction, si.
    operation = foyer.operation(
        "2026-11-02", -1250, "CB", etat="validated", genre="other", valideur=foyer.monde.sam
    )
    monkeypatch.setattr(
        budget_operations,
        "ETIQUETTE",
        "select jsonb_build_object('status', 'mois_valide') as resultat"
        " from (select %s::uuid, %s::text, %s::uuid, %s::boolean, %s::integer) as parametres",
    )
    reponse = await foyer.monde.sam.ecrit(
        "PATCH",
        f"{OPERATIONS}/{operation}",
        {"label": {"kind": "not_shared"}, "remember_rule": False},
        **si_match(1),
    )
    assert (reponse.status_code, reponse.json()["code"]) == (409, "mois_valide")


# ── « C'est le tien ? » ───────────────────────────────────────────────────────────────────────────────


def attribution(operation: UUID) -> str:
    return f"{OPERATIONS}/{operation}/transfer-attributions"


async def test_le_virement_s_attribue_quand_les_reponses_s_accordent(foyer: Foyer) -> None:
    monde = foyer.monde
    operation = foyer.operation("2026-12-02", 37200, "VIREMENT RECU", question="whose_transfer")

    sam = await monde.sam.ecrit("POST", attribution(operation), {"seat_id": None})
    assert sam.status_code == 200
    corps = sam.json()
    assert corps["outcome"] == "waiting"
    assert (corps["operation"]["version"], corps["operation"]["label"]) == (2, None)
    assert corps["operation"]["question"] == "whose_transfer"
    [reponse_de_sam] = corps["operation"]["transfer_answers"]
    assert (reponse_de_sam["person"], reponse_de_sam["seat_id"]) == (
        {"first_name": "Sam", "is_me": True},
        None,
    )
    assert reponse_de_sam["answered_at"]

    lea = await monde.lea.ecrit("POST", attribution(operation), {"seat_id": str(foyer.place_lea)})
    assert lea.status_code == 200
    corps = lea.json()
    assert corps["outcome"] == "attributed"
    assert (corps["operation"]["version"], corps["operation"]["question"]) == (3, None)
    assert corps["operation"]["label"]["kind"] == "transfer"
    assert corps["operation"]["label"]["seat_id"] == str(foyer.place_lea)

    lue = (await monde.sam.lit(OPERATIONS)).json()["items"]
    assert [(r["person"], r["seat_id"]) for r in lue[0]["transfer_answers"]] == [
        ({"first_name": "Sam", "is_me": True}, None),
        ({"first_name": "Léa", "is_me": False}, str(foyer.place_lea)),
    ]


async def test_une_reponse_hors_de_la_question_est_refusee(foyer: Foyer) -> None:
    monde = foyer.monde
    await monde.eve.brouillon()
    ouverte = foyer.operation("2026-12-02", 37200, "VIREMENT RECU", question="whose_transfer")
    rangee = foyer.operation(
        "2026-12-02", 37200, "VIR SAM", etat="proposed", genre="transfer", cible=foyer.place_sam
    )
    d_eve = foyer.operation(
        "2026-12-02", 37200, "VIR", question="whose_transfer", foyer=_foyer_de(monde, monde.eve)
    )
    refus = [
        (rangee, {"seat_id": str(foyer.place_sam)}, 409, "question_close"),
        (d_eve, {"seat_id": None}, 404, "operation_introuvable"),
        (uuid4(), {"seat_id": None}, 404, "operation_introuvable"),
        (ouverte, {"seat_id": str(await monde.eve.ma_place())}, 404, "place_introuvable"),
        (ouverte, {"seat_id": str(foyer.place_lea)}, 422, "reponse_pour_soi"),
        (ouverte, {}, 422, "donnees_invalides"),
        (ouverte, {"seat_id": "pas-une-place"}, 422, "donnees_invalides"),
    ]
    for operation, corps, statut, code in refus:
        reponse = await monde.sam.ecrit("POST", attribution(operation), corps)
        assert (reponse.status_code, reponse.json()["code"]) == (statut, code), (corps, code)
    assert (foyer.version(ouverte), foyer.version(rangee), foyer.version(d_eve)) == (1, 1, 1)


async def test_un_virement_a_departager_ne_se_range_pas_par_l_etiquette(foyer: Foyer) -> None:
    operation = foyer.operation("2026-12-02", 37200, "VIREMENT RECU", question="whose_transfer")
    sam = foyer.monde.sam
    reponse = await sam.ecrit(
        "PATCH",
        f"{OPERATIONS}/{operation}",
        {"label": {"kind": "transfer", "seat_id": str(foyer.place_sam)}, "remember_rule": False},
        **si_match(1),
    )
    assert (reponse.status_code, reponse.json()["code"]) == (409, "virement_a_departager")
    assert foyer.version(operation) == 1
    autre = await sam.ecrit(
        "PATCH",
        f"{OPERATIONS}/{operation}",
        {"label": {"kind": "other"}, "remember_rule": False},
        **si_match(1),
    )
    assert autre.status_code == 200
    assert autre.json()["operation"]["question"] is None


# ── « Tout valider » ──────────────────────────────────────────────────────────────────────────────────


async def test_tout_valider_rend_un_resultat_par_ligne(foyer: Foyer) -> None:
    monde = foyer.monde
    edf = foyer.operation("2026-12-01", -6900, "PRLV EDF", etat="proposed", genre="fixed", cible=foyer.edf)
    a_dire = foyer.operation("2026-12-01", -2000, "CHEQUE")
    deja = foyer.operation("2026-12-01", -4520, "CB", etat="validated", genre="other", valideur=monde.lea)
    changee = foyer.operation("2026-12-02", -1500, "CB", etat="proposed", genre="other")
    monde.fabrique.admin.execute("update public.budget_operation set version = 2 where id = %s", (changee,))
    estimee = foyer.operation(
        "2026-12-02", -3000, "CB CARREFOUR", etat="proposed", genre="post", cible=foyer.courses, estimee=True
    )
    ailleurs = uuid4()
    corps = {
        "operations": [
            {"id": str(edf), "version": 1}, {"id": str(a_dire), "version": 1},
            {"id": str(deja), "version": 1}, {"id": str(changee), "version": 1},
            {"id": str(estimee), "version": 1}, {"id": str(ailleurs), "version": 1},
        ]
    }  # fmt: skip
    reponse = await monde.sam.ecrit("POST", VALIDATIONS, corps)
    assert reponse.status_code == 200
    assert reponse.json() == {
        "results": [
            {"id": str(edf), "result": "validated", "version": 2},
            {"id": str(a_dire), "result": "needs_label", "version": 1},
            {"id": str(deja), "result": "already_validated", "version": 1},
            {"id": str(changee), "result": "stale_version", "version": 2},
            {"id": str(estimee), "result": "validated", "version": 2},
            {"id": str(ailleurs), "result": "not_found", "version": None},
        ]
    }
    validees = (await monde.lea.lit(f"{OPERATIONS}?status=validated")).json()["items"]
    par_id = {o["id"]: o for o in validees}
    assert set(par_id) == {str(edf), str(deja), str(estimee)}
    assert par_id[str(edf)]["validated_by"] == {"first_name": "Sam", "is_me": False}
    assert par_id[str(estimee)]["estimated"] is False


@pytest.mark.parametrize(
    "corps",
    [
        {"operations": []},
        {"operations": [{"id": UN, "version": 1}] * 501},
        {"operations": [{"id": "pas-un-uuid", "version": 1}]},
        {"operations": [{"id": UN, "version": 0}]},
        {"operations": [{"id": UN, "version": 1_000_000_000}]},
        {"operations": [{"id": UN, "version": "1"}]},
        {"operations": [{"id": UN}]},
        {},
    ],
)
async def test_une_liste_a_valider_mal_formee_rend_422(foyer: Foyer, corps: dict[str, Any]) -> None:
    reponse = await foyer.monde.sam.ecrit("POST", VALIDATIONS, corps)
    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides")


async def test_valider_ne_touche_pas_aux_operations_d_un_autre_foyer(foyer: Foyer) -> None:
    monde = foyer.monde
    await monde.eve.brouillon()
    d_eve = foyer.operation(
        "2026-12-01", -800, "CB", etat="proposed", genre="other", foyer=_foyer_de(monde, monde.eve)
    )
    reponse = await monde.sam.ecrit("POST", VALIDATIONS, {"operations": [{"id": str(d_eve), "version": 1}]})
    assert reponse.json()["results"] == [{"id": str(d_eve), "result": "not_found", "version": None}]
    assert foyer.version(d_eve) == 1


# ── Le perso (C15a) ───────────────────────────────────────────────────────────────────────────────────


def _charge_a_moi(monde: Monde, foyer: UUID, place: UUID, libelle: str, nature: str) -> UUID:
    ligne = monde.fabrique.admin.execute(
        "insert into public.budget_charge (id, household_id, scope, owner_seat_id, label, theme,"
        " amount_cents, period, nature, natural_key)"
        " values (gen_random_uuid(), %s, 'seat', %s, %s, 4, 2990, 'month', %s, %s)"
        " returning id",
        (foyer, place, libelle, nature, libelle.lower()),
    ).fetchone()
    assert ligne is not None
    return ligne[0]  # type: ignore[no-any-return]


def _mois_courant() -> date:
    return datetime.now(ZoneInfo("Europe/Paris")).date().replace(day=1)


async def test_la_liste_rend_le_joint_et_mon_perso_et_celui_de_l_autre_sur_demande(foyer: Foyer) -> None:
    monde = foyer.monde
    joint = foyer.operation("2026-12-01", -6900, "PRLV EDF", etat="proposed", genre="fixed", cible=foyer.edf)
    a_sam = foyer.operation(
        "2026-12-02", -1490, "CB ZARA", etat="proposed", genre="unplanned", titulaire=monde.sam
    )
    a_lea = foyer.operation("2026-12-03", -800, "CB FNAC", titulaire=monde.lea)

    assert ids(await monde.sam.lit(OPERATIONS)) == [str(a_sam), str(joint)]
    assert ids(await monde.sam.lit(f"{OPERATIONS}?status=to_sort")) == [str(a_sam), str(joint)]
    assert ids(await monde.lea.lit(OPERATIONS)) == [str(a_lea), str(joint)]
    assert ids(await monde.sam.lit(f"{OPERATIONS}?scope=household")) == [str(joint)]
    assert ids(await monde.sam.lit(f"{OPERATIONS}?scope=personal")) == [str(a_sam)]
    assert ids(await monde.sam.lit(f"{OPERATIONS}?scope=personal&owner=me")) == [str(a_sam)]
    [de_lea] = (await monde.sam.lit(f"{OPERATIONS}?scope=personal&owner=partner")).json()["items"]
    assert (de_lea["id"], de_lea["scope"], de_lea["owner"]) == (
        str(a_lea),
        "personal",
        {"first_name": "Léa", "is_me": False},
    )
    [mienne, du_joint] = (await monde.sam.lit(OPERATIONS)).json()["items"]
    assert (mienne["scope"], mienne["owner"], mienne["label"]["kind"]) == (
        "personal",
        {"first_name": "Sam", "is_me": True},
        "unplanned",
    )
    assert (du_joint["scope"], du_joint["owner"]) == ("household", None)


@pytest.mark.parametrize(
    "requete", ["owner=partner", "owner=me", "scope=household&owner=partner", "scope=all"]
)
async def test_owner_ne_se_dit_que_d_un_perso(foyer: Foyer, requete: str) -> None:
    reponse = await foyer.monde.sam.lit(f"{OPERATIONS}?{requete}")
    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides")


async def test_ranger_son_perso_se_fait_dans_sa_liste_et_retient_une_regle_a_soi(foyer: Foyer) -> None:
    monde = foyer.monde
    restos = _charge_a_moi(monde, foyer.id, foyer.place_sam, "Mes restos", "post")
    salle = _charge_a_moi(monde, foyer.id, foyer.place_sam, "Salle de sport", "fixed")
    _charge_a_moi(monde, foyer.id, foyer.place_lea, "Restos", "post")
    operation = foyer.operation("2026-12-02", -1490, "CB BURGER EXPRESS 0423", titulaire=monde.sam)

    choix = await monde.sam.lit(f"{CHOIX}?operation_id={operation}")
    assert choix.status_code == 200
    assert [(c["kind"], c["charge_id"], c["charge_label"]) for c in choix.json()["choices"]] == [
        ("post", str(restos), "Mes restos"), ("fixed", str(salle), "Salle de sport"),
        ("unplanned", None, None), ("transfer_to_joint", None, None), ("other", None, None),
    ]  # fmt: skip
    for etiquette in ({"kind": "post", "charge_id": str(foyer.courses)}, {"kind": "not_shared"}):
        refus = await monde.sam.ecrit(
            "PATCH", f"{OPERATIONS}/{operation}", {"label": etiquette, "remember_rule": True}, **si_match(1)
        )
        assert (refus.status_code, refus.json()["code"]) == (422, "etiquette_hors_liste")

    reponse = await monde.sam.ecrit(
        "PATCH",
        f"{OPERATIONS}/{operation}",
        {"label": {"kind": "post", "charge_id": str(restos)}, "remember_rule": True},
        **si_match(1),
    )
    assert reponse.status_code == 200
    assert reponse.headers["etag"] == '"v2"'
    corps = reponse.json()
    assert (corps["operation"]["scope"], corps["operation"]["label"]["charge_label"]) == (
        "personal",
        "Mes restos",
    )
    regle = corps["retained_rule"]
    assert (regle["pattern"], regle["scope"], regle["target"]["charge_id"]) == (
        "cb burger express",
        "personal",
        str(restos),
    )
    validation = await monde.sam.ecrit(
        "POST", VALIDATIONS, {"operations": [{"id": str(operation), "version": 2}]}
    )
    assert validation.json()["results"] == [{"id": str(operation), "result": "validated", "version": 3}]


async def test_l_autre_lit_mon_perso_sans_rien_y_toucher(foyer: Foyer) -> None:
    monde = foyer.monde
    operation = foyer.operation(
        "2026-12-02", -1490, "CB ZARA", etat="proposed", genre="unplanned", titulaire=monde.sam
    )

    choix = await monde.lea.lit(f"{CHOIX}?operation_id={operation}")
    assert (choix.status_code, choix.json()["code"]) == (403, "compte_d_un_autre")
    etiquette = await monde.lea.ecrit(
        "PATCH",
        f"{OPERATIONS}/{operation}",
        {"label": {"kind": "other"}, "remember_rule": True},
        **si_match(1),
    )
    assert (etiquette.status_code, etiquette.json()["code"]) == (403, "compte_d_un_autre")
    validation = await monde.lea.ecrit(
        "POST", VALIDATIONS, {"operations": [{"id": str(operation), "version": 1}]}
    )
    assert validation.json()["results"] == [{"id": str(operation), "result": "forbidden", "version": None}]
    assert foyer.version(operation) == 1
    assert (await monde.lea.lit("/api/v1/budget/label-rules")).json()["items"] == []


async def test_une_validee_du_perso_se_corrige_dans_le_mois_courant_seulement(foyer: Foyer) -> None:
    monde = foyer.monde
    courant = _mois_courant()
    de_ce_mois = foyer.operation(
        courant.isoformat(), -1490, "CB ZARA", etat="validated", genre="unplanned", valideur=monde.sam,
        titulaire=monde.sam,
    )  # fmt: skip
    d_avant = foyer.operation(
        (courant - timedelta(days=1)).isoformat(), -1490, "CB ZARA", etat="validated", genre="unplanned",
        valideur=monde.sam, titulaire=monde.sam,
    )  # fmt: skip
    a_dire_d_avant = foyer.operation(
        (courant - timedelta(days=1)).isoformat(), -800, "CB FNAC", titulaire=monde.sam
    )
    corps = {"label": {"kind": "other"}, "remember_rule": False}

    ok = await monde.sam.ecrit("PATCH", f"{OPERATIONS}/{de_ce_mois}", corps, **si_match(1))
    assert (ok.status_code, ok.json()["operation"]["status"]) == (200, "validated")
    clos = await monde.sam.ecrit("PATCH", f"{OPERATIONS}/{d_avant}", corps, **si_match(1))
    assert (clos.status_code, clos.json()["code"]) == (409, "mois_clos")
    assert foyer.version(d_avant) == 1
    rangee = await monde.sam.ecrit("PATCH", f"{OPERATIONS}/{a_dire_d_avant}", corps, **si_match(1))
    assert rangee.status_code == 200
    validation = await monde.sam.ecrit(
        "POST", VALIDATIONS, {"operations": [{"id": str(a_dire_d_avant), "version": 2}]}
    )
    assert validation.json()["results"] == [{"id": str(a_dire_d_avant), "result": "validated", "version": 3}]


# ── « Mon compte » (C15b) ─────────────────────────────────────────────────────────────────────────────


def apercu(place: UUID, mois: str | None = None) -> str:
    return f"/api/v1/budget/personal-accounts/{place}/overview" + (f"?month={mois}" if mois else "")


def euros(centimes: int) -> dict[str, Any]:
    return {"amount_cents": centimes, "currency": "EUR"}


async def test_mon_compte_rend_ses_nombres_et_ses_cinquante_dernieres_operations(foyer: Foyer) -> None:
    monde = foyer.monde
    restos = _charge_a_moi(monde, foyer.id, foyer.place_sam, "Mes restos", "post")
    salle = _charge_a_moi(monde, foyer.id, foyer.place_sam, "Salle de sport", "fixed")
    foyer.operation("2026-12-01", -6900, "PRLV EDF", etat="proposed", genre="fixed", cible=foyer.edf)
    foyer.operation("2026-11-30", -800, "CB FNAC", titulaire=monde.sam)
    foyer.operation("2026-12-03", -1200, "CB FNAC", titulaire=monde.lea)
    resto = foyer.operation(
        "2026-12-02", -3500, "BRASSERIE", etat="validated", genre="post", cible=restos, valideur=monde.sam,
        titulaire=monde.sam,
    )  # fmt: skip
    a_ranger = [
        foyer.operation(f"2026-12-{1 + n % 28:02d}", -100 - n, "CB ZARA", titulaire=monde.sam)
        for n in range(50)
    ]

    reponse = await monde.sam.lit(apercu(foyer.place_sam, "2026-12"))

    assert reponse.status_code == 200
    corps = reponse.json()
    assert (corps["month"], corps["owner"], corps["can_manage"]) == (
        "2026-12", {"first_name": "Sam", "is_me": True}, True,
    )  # fmt: skip
    # Les deux charges de Sam sont du thème 4 : 59,80 € prévus, le restaurant validé dépensé.
    [theme] = corps["themes"]
    assert theme == {
        "theme": 4, "planned": euros(5980), "spent": euros(3500),
        "remaining": euros(2480), "over_by": euros(0),
    }  # fmt: skip
    assert corps["expected_fixed"] == [
        {"charge_id": str(salle), "name": "Salle de sport", "amount": euros(2990), "period": "month"}
    ]
    assert corps["unplanned"] == {"total": euros(0), "count": 0}
    assert corps["accounts"] == []
    dernieres = corps["latest_operations"]
    assert len(dernieres) == 50
    assert {o["id"] for o in dernieres} <= {str(i) for i in [resto, *a_ranger]}
    assert [(o["date"], o["id"]) for o in dernieres] == sorted(
        ((o["date"], o["id"]) for o in dernieres), reverse=True
    )
    assert {o["scope"] for o in dernieres} == {"personal"}

    par_lea = (await monde.lea.lit(apercu(foyer.place_sam, "2026-12"))).json()
    assert (par_lea["owner"], par_lea["can_manage"]) == ({"first_name": "Sam", "is_me": False}, False)
    assert [o["id"] for o in par_lea["latest_operations"]] == [o["id"] for o in dernieres]


async def test_mon_compte_d_une_place_inconnue_ou_d_ailleurs_rend_404_et_sans_foyer_403(foyer: Foyer) -> None:
    monde = foyer.monde
    for qui, place in ((monde.eve, foyer.place_sam), (monde.sam, uuid4())):
        reponse = await qui.lit(apercu(place))
        assert (reponse.status_code, reponse.json()["code"]) == (404, "place_introuvable")
    sans_foyer = await monde.orpheline.lit(apercu(foyer.place_sam))
    assert (sans_foyer.status_code, sans_foyer.json()["code"]) == (403, "aucun_foyer")


@pytest.mark.parametrize("mois", ["2026-13", "2026-1", "2026-12-01"])
async def test_mon_compte_d_un_mois_hors_format_rend_422(foyer: Foyer, mois: str) -> None:
    reponse = await foyer.monde.sam.lit(apercu(foyer.place_sam, mois))
    assert (reponse.status_code, reponse.json()["code"]) == (422, "donnees_invalides")


# ── « Je l'ajoute à tes charges ? » et « C'était pour le foyer ? » (C15b) ──────────────────────────────

SUGGESTIONS = "/api/v1/budget/personal-charge-suggestions"


def reponses(operation: UUID) -> str:
    return f"{OPERATIONS}/{operation}/household-answers"


def pharmacie(foyer: Foyer, titulaire: Acteur | None = None) -> UUID:
    """Un débit « Pas prévu » du perso de Sam (ou de `titulaire`), ce mois-ci : la pharmacie, 18 €."""
    return foyer.operation(
        _mois_courant().isoformat(), -1800, "PHARMACIE DU CENTRE", etat="proposed", genre="unplanned",
        titulaire=titulaire or foyer.monde.sam,
    )  # fmt: skip


def charge_pharmacie(**champs: Any) -> dict[str, Any]:
    return {"name": "Pharmacie", "amount": euros(1800), "period": "month", "theme": 6} | champs


async def test_proposer_une_charge_rend_le_code_de_l_enseigne_jamais_le_libelle(foyer: Foyer) -> None:
    monde = foyer.monde
    operation = pharmacie(foyer)
    suggestion = uuid4()

    cree = await monde.sam.ecrit("POST", SUGGESTIONS, {"id": str(suggestion), "operation_id": str(operation)})

    assert cree.status_code == 201
    assert cree.json() == {
        "id": str(suggestion), "operation_id": str(operation), "state": "open", "theme": 6,
        "suggested_code": "pharmacy", "suggested_name": "Pharmacie", "charge_id": None,
        "month": _mois_courant().strftime("%Y-%m"),
    }  # fmt: skip
    assert "PHARMACIE DU CENTRE" not in cree.text
    # Une autre clé sur la même opération : la suggestion qui existe, sans seconde ligne.
    encore = await monde.sam.ecrit("POST", SUGGESTIONS, {"id": str(uuid4()), "operation_id": str(operation)})
    assert (encore.status_code, encore.json()) == (200, cree.json())


async def test_une_enseigne_inconnue_se_propose_a_nommer(foyer: Foyer) -> None:
    operation = foyer.operation(
        _mois_courant().isoformat(), -2500, "CB BOUTIQUE INCONNUE", etat="proposed", genre="unplanned",
        titulaire=foyer.monde.sam,
    )  # fmt: skip
    cree = await foyer.monde.sam.ecrit(
        "POST", SUGGESTIONS, {"id": str(uuid4()), "operation_id": str(operation)}
    )
    corps = cree.json()
    assert (cree.status_code, corps["theme"], corps["suggested_code"], corps["suggested_name"]) == (
        201, None, None, None,
    )  # fmt: skip


async def test_proposer_refuse_ce_qui_n_est_pas_un_pas_prevu_de_son_perso(foyer: Foyer) -> None:
    monde = foyer.monde
    a_sam = pharmacie(foyer)
    joint = foyer.operation("2026-12-01", -6900, "PRLV EDF", etat="proposed", genre="fixed", cible=foyer.edf)
    a_dire = foyer.operation(_mois_courant().isoformat(), -800, "CB FNAC", titulaire=monde.sam)
    prise = uuid4()
    assert (
        await monde.sam.ecrit("POST", SUGGESTIONS, {"id": str(prise), "operation_id": str(a_sam)})
    ).status_code == 201

    for qui, operation, attendu in (
        (monde.lea, a_sam, (403, "compte_d_un_autre")),
        (monde.eve, a_sam, (404, "operation_introuvable")),
        (monde.sam, joint, (404, "operation_introuvable")),
        (monde.sam, uuid4(), (404, "operation_introuvable")),
        (monde.sam, a_dire, (409, "hors_pas_prevu")),
    ):
        refus = await qui.ecrit("POST", SUGGESTIONS, {"id": str(uuid4()), "operation_id": str(operation)})
        assert (refus.status_code, refus.json()["code"]) == attendu
    conflit = await monde.sam.ecrit("POST", SUGGESTIONS, {"id": str(prise), "operation_id": str(a_dire)})
    assert (conflit.status_code, conflit.json()["code"]) == (409, "conflit")


async def test_valider_pose_la_charge_a_moi_et_range_l_operation_dessus(foyer: Foyer) -> None:
    monde = foyer.monde
    operation = pharmacie(foyer)
    suggestion = uuid4()
    await monde.sam.ecrit("POST", SUGGESTIONS, {"id": str(suggestion), "operation_id": str(operation)})

    valide = await monde.sam.ecrit("POST", f"{SUGGESTIONS}/{suggestion}/validations", charge_pharmacie())

    assert valide.status_code == 200
    corps = valide.json()
    charge = corps["charge"]
    champs = ("scope", "owner_seat_id", "label", "code", "theme", "amount", "nature")
    assert {k: charge[k] for k in champs} == {
        "scope": "seat", "owner_seat_id": str(foyer.place_sam), "label": "Pharmacie", "code": "pharmacy",
        "theme": 6, "amount": euros(1800), "nature": "post",
    }  # fmt: skip
    assert (corps["suggestion"]["state"], corps["suggestion"]["charge_id"]) == ("validated", charge["id"])
    assert (corps["operation"]["id"], corps["operation"]["status"], corps["operation"]["version"]) == (
        str(operation), "validated", 2,
    )  # fmt: skip
    assert corps["operation"]["label"]["kind"] == "post"
    assert corps["operation"]["label"]["charge_id"] == charge["id"]
    # Rejouée : la même charge, rien de plus.
    encore = await monde.sam.ecrit("POST", f"{SUGGESTIONS}/{suggestion}/validations", charge_pharmacie())
    assert (encore.status_code, encore.json()) == (200, corps)


async def test_valider_rend_les_refus_de_la_charge_et_de_la_suggestion(foyer: Foyer) -> None:
    monde = foyer.monde
    suggestion, autre = uuid4(), uuid4()
    await monde.sam.ecrit("POST", SUGGESTIONS, {"id": str(suggestion), "operation_id": str(pharmacie(foyer))})
    await monde.lea.ecrit(
        "POST", SUGGESTIONS, {"id": str(autre), "operation_id": str(pharmacie(foyer, monde.lea))}
    )
    existante = _charge_a_moi(monde, foyer.id, foyer.place_sam, "Pharmacie", "post")

    deja = await monde.sam.ecrit("POST", f"{SUGGESTIONS}/{suggestion}/validations", charge_pharmacie())
    assert (deja.status_code, deja.json()["code"], deja.json()["existing"]["id"]) == (
        409, "charge_existe", str(existante),
    )  # fmt: skip
    for qui, cible, corps, attendu in (
        (
            monde.sam,
            suggestion,
            charge_pharmacie(name="Ma pharmacie", period="year"),
            (422, "echeance_manquante"),
        ),
        (monde.sam, autre, charge_pharmacie(), (403, "compte_d_un_autre")),
        (monde.eve, suggestion, charge_pharmacie(), (404, "suggestion_introuvable")),
        (monde.sam, uuid4(), charge_pharmacie(), (404, "suggestion_introuvable")),
        (monde.sam, suggestion, charge_pharmacie(amount=euros(0)), (422, "donnees_invalides")),
    ):
        refus = await qui.ecrit("POST", f"{SUGGESTIONS}/{cible}/validations", corps)
        assert (refus.status_code, refus.json()["code"]) == attendu


async def test_ecarter_clot_la_suggestion_et_laisse_l_operation(foyer: Foyer) -> None:
    monde = foyer.monde
    operation = pharmacie(foyer)
    suggestion = uuid4()
    await monde.sam.ecrit("POST", SUGGESTIONS, {"id": str(suggestion), "operation_id": str(operation)})

    for qui, attendu in (
        (monde.lea, (403, "compte_d_un_autre")),
        (monde.eve, (404, "suggestion_introuvable")),
    ):
        refus = await qui.ecrit("POST", f"{SUGGESTIONS}/{suggestion}/dismissals")
        assert (refus.status_code, refus.json()["code"]) == attendu
    ecartee = await monde.sam.ecrit("POST", f"{SUGGESTIONS}/{suggestion}/dismissals")

    assert (ecartee.status_code, ecartee.json()["state"]) == (200, "dismissed")
    assert foyer.version(operation) == 1
    close = await monde.sam.ecrit("POST", f"{SUGGESTIONS}/{suggestion}/validations", charge_pharmacie())
    assert (close.status_code, close.json()["code"]) == (409, "suggestion_close")


async def test_pour_le_foyer_oui_rend_le_brouillon_d_avance_sans_rien_ecrire(foyer: Foyer) -> None:
    monde = foyer.monde
    monde.fabrique.admin.execute(
        "update public.budget_charge set code = 'groceries' where id = %s", (foyer.courses,)
    )
    jour = _mois_courant()
    operation = foyer.operation(
        jour.isoformat(), -4520, "CB CARREFOUR", etat="to_tell", question="for_household", titulaire=monde.sam
    )

    oui = await monde.sam.ecrit("POST", reponses(operation), {"answer": "yes"})

    assert oui.status_code == 200
    assert oui.json()["advance_draft"] == {
        "charge_id": str(foyer.courses), "kind": "post", "amount": euros(4520),
        "incurred_on": jour.isoformat(), "payer_seat_id": str(foyer.place_sam),
    }  # fmt: skip
    assert (oui.json()["operation"]["id"], oui.json()["operation"]["version"]) == (str(operation), 1)
    assert foyer.version(operation) == 1


async def test_pour_le_foyer_non_range_l_operation_en_pas_prevu(foyer: Foyer) -> None:
    monde = foyer.monde
    operation = foyer.operation(
        _mois_courant().isoformat(), -4520, "CB CARREFOUR", etat="to_tell", question="for_household",
        titulaire=monde.sam,
    )  # fmt: skip

    non = await monde.sam.ecrit("POST", reponses(operation), {"answer": "no"})

    assert non.status_code == 200
    rangee = non.json()["operation"]
    assert (rangee["version"], rangee["status"], rangee["label"]["kind"], rangee["question"]) == (
        2, "to_sort", "unplanned", None,
    )  # fmt: skip
    assert non.json()["advance_draft"] is None


async def test_pour_le_foyer_refuse_l_autre_un_credit_et_une_reponse_hors_liste(foyer: Foyer) -> None:
    monde = foyer.monde
    debit = pharmacie(foyer)
    credit = foyer.operation(_mois_courant().isoformat(), 2000, "VIR REMBOURSEMENT", titulaire=monde.sam)
    for qui, operation, corps, attendu in (
        (monde.lea, debit, {"answer": "yes"}, (403, "compte_d_un_autre")),
        (monde.eve, debit, {"answer": "yes"}, (404, "operation_introuvable")),
        (monde.sam, credit, {"answer": "no"}, (422, "etiquette_hors_liste")),
        (monde.sam, debit, {"answer": "maybe"}, (422, "donnees_invalides")),
    ):
        refus = await qui.ecrit("POST", reponses(operation), corps)
        assert (refus.status_code, refus.json()["code"]) == attendu
    assert foyer.version(debit) == 1


# ── Le virement vers le joint (C15c) ──────────────────────────────────────────────────────────────────


def liens(operation: UUID) -> str:
    return f"{OPERATIONS}/{operation}/transfer-link-answers"


def sortie_vers_le_joint(foyer: Foyer, jour: date, *, attend: bool = False) -> UUID:
    """Un débit du perso de Sam qui porte « C'est ton virement vers le joint ? » ; `attend` : le crédit."""
    operation = foyer.operation(
        jour.isoformat(),
        -69100,
        "VIREMENT PERMANENT 0423",
        question="transfer_to_joint",
        titulaire=foyer.monde.sam,
    )
    if attend:
        foyer.monde.fabrique.admin.execute(
            "update public.budget_operation set link_state = 'waiting_credit' where id = %s", (operation,)
        )
    return operation


def aujourd_hui() -> date:
    return datetime.now(ZoneInfo("Europe/Paris")).date()


async def test_un_debit_qui_attend_le_credit_reste_hors_de_la_liste_trois_jours(foyer: Foyer) -> None:
    monde = foyer.monde
    attend = sortie_vers_le_joint(foyer, aujourd_hui() - timedelta(days=2), attend=True)
    echue = sortie_vers_le_joint(foyer, aujourd_hui() - timedelta(days=3), attend=True)

    for requete in ("", "?status=to_sort", "?scope=personal"):
        assert ids(await monde.sam.lit(f"{OPERATIONS}{requete}")) == [str(echue)]
    assert str(attend) not in ids(await monde.lea.lit(f"{OPERATIONS}?scope=personal&owner=partner"))
    [question] = (await monde.sam.lit(OPERATIONS)).json()["items"]
    assert (question["status"], question["label"], question["question"]) == (
        "to_sort", None, "transfer_to_joint",
    )  # fmt: skip


async def test_oui_range_le_debit_en_virement_vers_le_joint_sans_rien_journaliser(
    foyer: Foyer, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    operation = sortie_vers_le_joint(foyer, aujourd_hui())

    oui = await foyer.monde.sam.ecrit("POST", liens(operation), {"answer": "yes"})

    assert oui.status_code == 200
    rangee = oui.json()
    assert (rangee["version"], rangee["status"], rangee["label"]["kind"], rangee["question"]) == (
        2, "to_sort", "transfer_to_joint", None,
    )  # fmt: skip
    assert "VIREMENT PERMANENT" not in caplog.text
    assert "69100" not in caplog.text


async def test_non_range_le_debit_pour_soi(foyer: Foyer) -> None:
    operation = sortie_vers_le_joint(foyer, aujourd_hui())

    non = await foyer.monde.sam.ecrit("POST", liens(operation), {"answer": "no"})

    assert non.status_code == 200
    rangee = non.json()
    assert (rangee["version"], rangee["label"]["kind"], rangee["question"]) == (2, "unplanned", None)
    deja = await foyer.monde.sam.ecrit("POST", liens(operation), {"answer": "yes"})
    assert (deja.status_code, deja.json()["code"]) == (409, "question_close")


async def test_le_lien_refuse_l_autre_un_credit_et_une_reponse_hors_liste(foyer: Foyer) -> None:
    monde = foyer.monde
    debit = sortie_vers_le_joint(foyer, aujourd_hui())
    credit = foyer.operation(_mois_courant().isoformat(), 2000, "VIR REMBOURSEMENT", titulaire=monde.sam)
    for qui, operation, corps, attendu in (
        (monde.lea, debit, {"answer": "yes"}, (403, "compte_d_un_autre")),
        (monde.eve, debit, {"answer": "yes"}, (404, "operation_introuvable")),
        (monde.sam, uuid4(), {"answer": "yes"}, (404, "operation_introuvable")),
        (monde.sam, credit, {"answer": "no"}, (422, "etiquette_hors_liste")),
        (monde.sam, pharmacie(foyer), {"answer": "yes"}, (409, "question_close")),
        (monde.sam, debit, {"answer": "maybe"}, (422, "donnees_invalides")),
    ):
        refus = await qui.ecrit("POST", liens(operation), corps)
        assert (refus.status_code, refus.json()["code"]) == attendu
    assert foyer.version(debit) == 1


@pytest.mark.parametrize(
    ("chemin", "corps"),
    [
        (SUGGESTIONS, {"id": str(uuid4()), "operation_id": str(uuid4())}),
        (f"{SUGGESTIONS}/{uuid4()}/validations", charge_pharmacie()),
        (f"{SUGGESTIONS}/{uuid4()}/dismissals", None),
        (reponses(uuid4()), {"answer": "no"}),
        (liens(uuid4()), {"answer": "no"}),
    ],
    # Des noms fixes : pytest-xdist refuse une collecte qui diffère d'un processus à l'autre.
    ids=["suggestion", "validation", "rejet", "reponse", "lien"],
)
async def test_les_suggestions_sans_foyer_rendent_403(foyer: Foyer, chemin: str, corps: Any) -> None:
    refus = await foyer.monde.orpheline.ecrit("POST", chemin, corps)
    assert (refus.status_code, refus.json()["code"]) == (403, "aucun_foyer")
