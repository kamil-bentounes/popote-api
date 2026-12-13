"""Le registre des notifications : chaque entrée respecte les bornes de la base et de l'écran verrouillé."""

import re
from dataclasses import replace

import pytest

from popote_api.push.types import (
    DEFINITIONS,
    MONDE_ACTIF_PAR_DEFAUT,
    DefinitionDePush,
    Monde,
    TypeDePush,
    mondes_reglables,
)

FORME_DU_TYPE = re.compile(r"[a-z][a-z0-9_]{2,40}")
FORME_DU_MONDE = re.compile(r"[a-z][a-z0-9_]{2,40}")  # `push_setting.world`


def test_chaque_monde_a_une_valeur_par_defaut() -> None:
    assert set(MONDE_ACTIF_PAR_DEFAUT) == set(Monde)
    assert all(MONDE_ACTIF_PAR_DEFAUT.values())


@pytest.mark.parametrize("monde", list(Monde))
def test_la_valeur_d_un_monde_est_une_cle_acceptee_par_la_base(monde: Monde) -> None:
    assert FORME_DU_MONDE.fullmatch(monde.value)


def test_la_cle_du_registre_est_le_type_de_la_definition() -> None:
    assert all(cle == definition.type for cle, definition in DEFINITIONS.items())


def test_chaque_type_a_une_definition_et_inversement() -> None:
    assert set(DEFINITIONS) == set(TypeDePush)


@pytest.mark.parametrize("type_", list(TypeDePush))
def test_la_valeur_d_un_type_a_la_forme_de_la_base(type_: TypeDePush) -> None:
    assert FORME_DU_TYPE.fullmatch(type_.value)


@pytest.mark.parametrize("definition", DEFINITIONS.values(), ids=lambda d: d.type.value)
class TestUneDefinition:
    def test_la_duree_de_vie_est_celle_de_la_base(self, definition: DefinitionDePush) -> None:
        assert 60 <= definition.ttl_s <= 86400

    def test_le_chemin_est_interne_a_l_appli(self, definition: DefinitionDePush) -> None:
        chemin = definition.chemin
        assert chemin.startswith("/") and not chemin.startswith("//")
        assert not any(c in chemin for c in ":\\ \t\n")

    def test_le_texte_ne_dit_rien_d_intime(self, definition: DefinitionDePush) -> None:
        texte = definition.texte
        assert 0 < len(texte) <= 80
        assert not any(c.isdigit() for c in texte)
        assert not any(c in texte for c in "{}%")

    def test_l_urgence_est_connue(self, definition: DefinitionDePush) -> None:
        assert definition.urgence in {"very-low", "low", "normal", "high"}


def test_l_essai_part_toujours_et_tout_de_suite() -> None:
    essai = DEFINITIONS[TypeDePush.ESSAI]
    assert (essai.monde, essai.heures_calmes, essai.une_par_jour) == (None, False, False)


def test_aucun_type_du_budget_du_frigo_de_la_semaine_ou_du_foyer_n_est_encore_la() -> None:
    assert [t.value for t in TypeDePush] == [
        "test",
        "cook_timer_rang",
        "cook_timer_forgotten",
        "cook_started",
        "cook_to_store",
    ]


class TestLesMondesReglables:
    ESSAI = DEFINITIONS[TypeDePush.ESSAI]

    def test_un_monde_est_reglable_des_qu_il_gouverne_un_type_et_une_seule_fois(self) -> None:
        registre = [
            replace(self.ESSAI, monde=Monde.BUDGET),
            replace(self.ESSAI, monde=Monde.BUDGET),
            self.ESSAI,
        ]
        assert mondes_reglables(registre) == [Monde.BUDGET]

    def test_un_type_sans_monde_n_est_jamais_reglable(self) -> None:
        assert mondes_reglables([self.ESSAI]) == []

    def test_l_ordre_est_celui_des_mondes_et_non_celui_du_registre(self) -> None:
        registre = [replace(self.ESSAI, monde=Monde.FOYER), replace(self.ESSAI, monde=Monde.BUDGET)]
        assert mondes_reglables(registre) == [Monde.BUDGET, Monde.FOYER]

    def test_le_registre_livre_n_a_aucun_monde_reglable(self) -> None:
        assert mondes_reglables(DEFINITIONS.values()) == []
