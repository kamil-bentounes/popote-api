"""Les gardes des places et des charges du Budget (migration 0157) : accords, revenus, clé, version."""

from typing import Any
from uuid import UUID, uuid4

import pytest
from _budget_foyers import Foyers, change_l_etat, comme, pose, version_du_plan
from _fabrique import Fabrique
from psycopg import errors, sql

pytestmark = pytest.mark.integration

LIE_LA_PLACE = "update public.budget_seat set person_id = %s where id = %s"
CHANGE_L_AUTEUR = "update public.budget_plan set author_id = %s where household_id = %s"
INSERE_UNE_PLACE = "insert into public.budget_seat (household_id, slot) values (%s, %s)"
CHANGE_LE_PRENOM = "update public.budget_seat set display_name = %s where id = %s"
CHANGE_LE_PRENOM_SANS_REVENU = (
    "update public.budget_seat set income_cents = income_cents, display_name = 'Léa' where id = %s"
)
CHANGE_LA_VERSION = "update public.budget_charge set version = %s where id = %s"

# ── les places ────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "modification", ["id = gen_random_uuid()", "household_id = gen_random_uuid()", "slot = 2"]
)
def test_l_identite_d_une_place_ne_change_jamais(foyers: Foyers, modification: str) -> None:
    with pytest.raises(errors.DatabaseError):
        foyers.admin.execute(
            sql.SQL("update public.budget_seat set {} where id = %s").format(sql.SQL(modification)),
            (foyers.place_sam,),
        )


def test_une_place_se_lie_une_fois_a_une_personne_de_son_foyer(foyers: Foyers) -> None:
    admin = foyers.admin
    libre = admin.execute(
        "insert into public.budget_seat (household_id, slot) values (%s, 2) returning id", (foyers.b,)
    ).fetchone()
    assert libre is not None
    with pytest.raises(errors.CheckViolation, match="personne_hors_du_foyer"):
        admin.execute("update public.budget_seat set person_id = %s where id = %s", (foyers.sam, libre[0]))
    with pytest.raises(errors.UniqueViolation):
        admin.execute("update public.budget_seat set person_id = %s where id = %s", (foyers.eve, libre[0]))
    nouvelle = admin.execute("select id from public.user_profile where id = %s", (foyers.eve,)).fetchone()
    assert nouvelle is not None
    with pytest.raises(errors.CheckViolation, match="place_deja_liee"):
        admin.execute(
            "update public.budget_seat set person_id = %s where id = %s", (foyers.lea, foyers.place_eve)
        )
    admin.execute("update public.budget_seat set person_id = null where id = %s", (foyers.place_eve,))
    admin.execute(
        "update public.budget_seat set person_id = %s where id = %s", (foyers.eve, foyers.place_eve)
    )


def test_les_accords_ne_s_ecrivent_que_sous_le_reglage_des_fonctions_d_accord(foyers: Foyers) -> None:
    for colonne in ("income_confirmed_at", "share_accepted_at"):
        with (
            pytest.raises(errors.CheckViolation, match="accord_reserve"),
            comme(foyers.admin, foyers.lea) as curseur,
        ):
            curseur.execute(
                sql.SQL("update public.budget_seat set {} = now() where id = %s").format(
                    sql.Identifier(colonne)
                ),
                (foyers.place_lea,),
            )
        with comme(foyers.admin, foyers.lea, accord=True) as curseur:
            curseur.execute(
                sql.SQL("update public.budget_seat set {} = now() where id = %s").format(
                    sql.Identifier(colonne)
                ),
                (foyers.place_lea,),
            )


def revenu(foyers: Foyers, appelant: UUID | None, place: UUID, *, accord: bool = False) -> None:
    with comme(foyers.admin, appelant, accord=accord) as curseur:
        curseur.execute("update public.budget_seat set income_cents = 123400 where id = %s", (place,))


def test_un_revenu_ne_change_que_par_sa_personne_ou_par_celui_qui_a_pose_tant_que_l_autre_n_a_rien_confirme(
    foyers: Foyers,
) -> None:
    revenu(foyers, foyers.sam, foyers.place_sam)
    revenu(foyers, foyers.lea, foyers.place_lea)
    revenu(foyers, foyers.sam, foyers.place_lea)  # Sam dit le revenu de Léa : elle n'a rien confirmé
    with pytest.raises(errors.CheckViolation, match="revenu_de_l_autre"):
        revenu(foyers, foyers.lea, foyers.place_sam)  # jamais celui de Sam
    with comme(foyers.admin, None, accord=True, garde=True) as curseur:
        curseur.execute(
            "update public.budget_seat set income_confirmed_at = now() where id = %s", (foyers.place_lea,)
        )
    with pytest.raises(errors.CheckViolation, match="revenu_de_l_autre"):
        revenu(foyers, foyers.sam, foyers.place_lea)  # confirmé : seule Léa le change
    revenu(foyers, foyers.lea, foyers.place_lea)
    with pytest.raises(errors.CheckViolation, match="revenu_de_l_autre"):
        revenu(foyers, foyers.eve, foyers.place_lea)  # personne d'un autre foyer
    with pytest.raises(errors.CheckViolation, match="revenu_de_l_autre"):
        revenu(foyers, None, foyers.place_sam)  # aucun appelant
    revenu(foyers, None, foyers.place_sam, accord=True)  # une fonction d'accord ou de départ


def test_un_revenu_n_est_pas_change_par_la_personne_d_une_place_vide_qui_n_est_pas_l_auteur(
    foyers: Foyers,
) -> None:
    foyers.admin.execute("update public.budget_seat set person_id = null where id = %s", (foyers.place_lea,))
    revenu(foyers, foyers.sam, foyers.place_lea)
    with pytest.raises(errors.CheckViolation, match="revenu_de_l_autre"):
        revenu(foyers, foyers.lea, foyers.place_lea)


def test_apres_le_depart_de_l_auteur_l_arrivant_ne_prend_pas_la_main_sur_celui_qui_reste(
    foyers: Foyers, fabrique: Fabrique
) -> None:
    foyers.admin.execute("delete from public.user_profile where id = %s", (foyers.sam,))
    assert foyers.admin.execute(
        "select author_id from public.budget_plan where household_id = %s", (foyers.a,)
    ).fetchone() == (None,)
    max_ = fabrique.personne(foyers.a).id
    foyers.admin.execute(
        "update public.budget_seat set person_id = %s where id = %s", (max_, foyers.place_sam)
    )
    with pytest.raises(errors.CheckViolation, match="revenu_de_l_autre"):
        revenu(foyers, max_, foyers.place_lea)
    with pytest.raises(errors.CheckViolation, match="revenu_de_l_autre"):
        revenu(foyers, foyers.lea, foyers.place_sam)
    with comme(foyers.admin, None, accord=True, garde=True) as curseur:
        curseur.execute(
            "update public.budget_plan set author_id = %s where household_id = %s", (foyers.lea, foyers.a)
        )
    revenu(foyers, foyers.lea, foyers.place_sam)
    with pytest.raises(errors.CheckViolation, match="revenu_de_l_autre"):
        revenu(foyers, max_, foyers.place_lea)


def test_l_auteur_du_plan_ne_se_change_que_sous_le_reglage_des_fonctions_d_accord(foyers: Foyers) -> None:
    with pytest.raises(errors.CheckViolation, match="plan_auteur_reserve"):
        foyers.admin.execute(
            "update public.budget_plan set author_id = %s where household_id = %s", (foyers.lea, foyers.a)
        )


def test_le_profil_qui_part_libere_la_place_sans_toucher_aux_charges(foyers: Foyers) -> None:
    # Les charges de la place partent avec le départ (`budget_apres_un_depart`, 0225), pas avec le profil.
    pose(foyers, scope="seat", owner_seat_id=foyers.place_lea)
    foyers.admin.execute("delete from public.user_profile where id = %s", (foyers.lea,))
    assert foyers.admin.execute(
        "select person_id from public.budget_seat where id = %s", (foyers.place_lea,)
    ).fetchone() == (None,)
    assert foyers.admin.execute(
        "select count(*) from public.budget_charge where household_id = %s", (foyers.a,)
    ).fetchone() == (1,)


def test_deux_places_au_plus_une_par_rang(foyers: Foyers) -> None:
    with pytest.raises(errors.UniqueViolation):
        foyers.admin.execute(
            "insert into public.budget_seat (household_id, slot) values (%s, 2)", (foyers.a,)
        )
    with pytest.raises(errors.CheckViolation):
        foyers.admin.execute(
            "insert into public.budget_seat (household_id, slot) values (%s, 3)", (foyers.b,)
        )


@pytest.mark.parametrize("nom", ["", "   ", "x" * 31])
def test_le_prenom_d_une_place_n_est_ni_blanc_ni_trop_long(foyers: Foyers, nom: str) -> None:
    with pytest.raises(errors.CheckViolation):
        foyers.admin.execute(
            "update public.budget_seat set display_name = %s where id = %s", (nom, foyers.place_lea)
        )


def test_un_ecrit_sans_changement_n_avance_pas_la_version(foyers: Foyers) -> None:
    avant = version_du_plan(foyers)
    foyers.admin.execute(
        "update public.budget_seat set income_cents = income_cents, display_name = 'Léa' where id = %s",
        (foyers.place_lea,),
    )
    foyers.admin.execute(
        "update public.budget_seat set income_cents = income_cents where household_id in (%s, %s)",
        (foyers.a, foyers.b),
    )
    assert version_du_plan(foyers) == avant


def test_la_version_du_plan_avance_avec_un_revenu_ou_une_part_pas_avec_un_prenom(foyers: Foyers) -> None:
    avant = version_du_plan(foyers)
    foyers.admin.execute(
        "update public.budget_seat set display_name = 'Léa' where id = %s", (foyers.place_lea,)
    )
    assert version_du_plan(foyers) == avant
    with comme(foyers.admin, foyers.lea, garde=True) as curseur:
        curseur.execute(
            "update public.budget_seat set income_cents = 140000 where id = %s", (foyers.place_lea,)
        )
    foyers.admin.execute("update public.budget_seat set share_bps = 6500 where id = %s", (foyers.place_sam,))
    assert version_du_plan(foyers) == avant + 2
    assert version_du_plan(foyers, foyers.b) == 1


# ── les charges ───────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "colonnes",
    [
        {"amount_cents": 0},
        {"amount_cents": 9_999_901},
        {"label": ""},
        {"label": "x" * 81},
        {"theme": 0},
        {"theme": 8},
        {"nature": "autre"},
        {"code": "Internet"},
        {"period": "month", "due_month": 3},
        {"period": "year", "due_month": 13},
        {"scope": "seat"},
        {"scope": "shared", "owner_seat_id": "place_sam"},
        {"scope": "seat", "owner_seat_id": "place_eve"},
    ],
)
def test_une_charge_incoherente_est_refusee(foyers: Foyers, colonnes: dict[str, Any]) -> None:
    colonnes = {
        nom: getattr(foyers, v) if isinstance(v, str) and v.startswith("place_") else v
        for nom, v in colonnes.items()
    }
    with pytest.raises(errors.IntegrityError):
        pose(foyers, **colonnes)


def test_les_bornes_d_une_charge_sont_admises(foyers: Foyers) -> None:
    pose(foyers, amount_cents=1, natural_key="a")
    pose(foyers, amount_cents=9_999_900, natural_key="b", label="x" * 80)
    pose(foyers, period="year", due_month=12, natural_key="c", code="home_loan")


@pytest.mark.parametrize("libelle", ["   ", "\t"])
def test_un_libelle_blanc_est_refuse(foyers: Foyers, libelle: str) -> None:
    with pytest.raises(errors.CheckViolation):
        pose(foyers, label=libelle)
    with pytest.raises(errors.CheckViolation):
        pose(foyers, natural_key=libelle)


def test_la_version_d_une_charge_n_avance_que_de_un(foyers: Foyers) -> None:
    identifiant = pose(foyers)
    foyers.admin.execute(CHANGE_LA_VERSION, (2, identifiant))
    for version in (4, 1):
        with pytest.raises(errors.CheckViolation, match="charge_version_interdite"):
            foyers.admin.execute(
                "update public.budget_charge set version = %s where id = %s", (version, identifiant)
            )


def test_une_charge_de_place_n_avance_pas_la_version_d_un_plan_en_pause(foyers: Foyers) -> None:
    change_l_etat(foyers, "posed")
    change_l_etat(foyers, "paused")
    avant = version_du_plan(foyers)
    pose(foyers, scope="seat", owner_seat_id=foyers.place_lea)
    assert version_du_plan(foyers) == avant
    pose(foyers, natural_key="assurance")
    assert version_du_plan(foyers) == avant + 1


def test_une_charge_dite_deux_fois_n_en_fait_qu_une_mais_chaque_place_a_la_sienne(foyers: Foyers) -> None:
    pose(foyers)
    with pytest.raises(errors.UniqueViolation):
        pose(foyers)
    pose(foyers, scope="seat", owner_seat_id=foyers.place_sam, natural_key="forfait", label="Forfait mobile")
    pose(foyers, scope="seat", owner_seat_id=foyers.place_lea, natural_key="forfait", label="Forfait mobile")
    with pytest.raises(errors.UniqueViolation):
        pose(foyers, scope="seat", owner_seat_id=foyers.place_lea, natural_key="forfait")
    pose(foyers, household_id=foyers.b)


@pytest.mark.parametrize("colonne", ["id", "household_id", "scope", "owner_seat_id", "natural_key"])
def test_l_identite_d_une_charge_ne_change_jamais(foyers: Foyers, colonne: str) -> None:
    identifiant = pose(foyers, scope="seat", owner_seat_id=foyers.place_sam)
    nouvelle = {
        "id": uuid4(),
        "household_id": foyers.b,
        "scope": "shared",
        "owner_seat_id": foyers.place_lea,
        "natural_key": "autre",
    }[colonne]
    with pytest.raises(errors.DatabaseError):
        foyers.admin.execute(
            sql.SQL("update public.budget_charge set {} = %s where id = %s").format(sql.Identifier(colonne)),
            (nouvelle, identifiant),
        )
    foyers.admin.execute(
        "update public.budget_charge set label = 'Renommée', amount_cents = 4000 where id = %s",
        (identifiant,),
    )


def test_la_version_du_plan_suit_les_charges_a_deux_et_les_charges_de_place_tant_que_c_est_un_brouillon(
    foyers: Foyers,
) -> None:
    depart = version_du_plan(foyers)
    deux = pose(foyers)
    place = pose(foyers, scope="seat", owner_seat_id=foyers.place_lea, natural_key="forfait")
    assert version_du_plan(foyers) == depart + 2
    foyers.admin.execute("update public.budget_charge set amount_cents = amount_cents where id = %s", (deux,))
    assert version_du_plan(foyers) == depart + 2
    foyers.admin.execute("update public.budget_charge set amount_cents = 3500 where id = %s", (deux,))
    foyers.admin.execute("delete from public.budget_charge where id = %s", (place,))
    assert version_du_plan(foyers) == depart + 4
    change_l_etat(foyers, "posed")
    posee = pose(foyers, scope="seat", owner_seat_id=foyers.place_lea, natural_key="musique")
    foyers.admin.execute("update public.budget_charge set amount_cents = 900 where id = %s", (posee,))
    foyers.admin.execute("delete from public.budget_charge where id = %s", (posee,))
    assert version_du_plan(foyers) == depart + 4
    pose(foyers, natural_key="assurance")
    assert version_du_plan(foyers) == depart + 5


def test_supprimer_le_foyer_emporte_le_plan_les_places_et_les_charges(foyers: Foyers) -> None:
    pose(foyers, scope="seat", owner_seat_id=foyers.place_sam, natural_key="forfait")
    pose(foyers)
    with foyers.admin.transaction(force_rollback=True):
        foyers.admin.execute("delete from public.user_profile where household_id = %s", (foyers.a,))
        foyers.admin.execute("delete from public.household where id = %s", (foyers.a,))
        for table in ("budget_plan", "budget_seat", "budget_charge"):
            ligne = foyers.admin.execute(
                sql.SQL("select count(*) from public.{} where household_id = %s").format(
                    sql.Identifier(table)
                ),
                (foyers.a,),
            ).fetchone()
            assert ligne == (0,)


def test_une_place_ne_naît_ni_liee_a_une_personne_d_un_autre_foyer_ni_avec_des_accords(
    foyers: Foyers, fabrique: Fabrique
) -> None:
    autre = fabrique.foyer()
    foyers.admin.execute("insert into public.budget_plan (household_id) values (%s)", (autre,))
    insertion = "insert into public.budget_seat (household_id, slot, person_id) values (%s, 1, %s)"
    with pytest.raises(errors.CheckViolation, match="personne_hors_du_foyer"):
        foyers.admin.execute(insertion, (autre, foyers.sam))
    for colonne in ("income_confirmed_at", "share_accepted_at"):
        with pytest.raises(errors.CheckViolation, match="accord_reserve"):
            foyers.admin.execute(
                sql.SQL(
                    "insert into public.budget_seat (household_id, slot, {}) values (%s, 1, now())"
                ).format(sql.Identifier(colonne)),
                (autre,),
            )
    with comme(foyers.admin, None, accord=True) as curseur:
        curseur.execute(
            "insert into public.budget_seat (household_id, slot, share_accepted_at) values (%s, 1, now())",
            (autre,),
        )


def test_une_place_qui_change_de_personne_perd_les_accords_de_la_precedente(foyers: Foyers) -> None:
    with comme(foyers.admin, None, accord=True, garde=True) as curseur:
        curseur.execute(
            "update public.budget_seat set income_confirmed_at = now(), share_accepted_at = now()"
            " where id = %s",
            (foyers.place_lea,),
        )
    foyers.admin.execute("update public.budget_seat set person_id = null where id = %s", (foyers.place_lea,))
    foyers.admin.execute(
        "update public.budget_seat set person_id = %s where id = %s", (foyers.lea, foyers.place_lea)
    )
    ligne = foyers.admin.execute(
        "select income_confirmed_at, share_accepted_at from public.budget_seat where id = %s",
        (foyers.place_lea,),
    ).fetchone()
    assert ligne == (None, None)


def test_le_depart_d_une_personne_efface_ses_accords_par_la_cle_etrangere(foyers: Foyers) -> None:
    with comme(foyers.admin, None, accord=True, garde=True) as curseur:
        curseur.execute(
            "update public.budget_seat set share_accepted_at = now() where id = %s", (foyers.place_lea,)
        )
    foyers.admin.execute("delete from public.user_profile where id = %s", (foyers.lea,))
    ligne = foyers.admin.execute(
        "select person_id, share_accepted_at from public.budget_seat where id = %s", (foyers.place_lea,)
    ).fetchone()
    assert ligne == (None, None)
