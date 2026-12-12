"""Le registre des notifications : chaque entrée respecte les bornes de la base et de l'écran verrouillé."""

import json
import re
from string import Formatter
from typing import get_args

import pytest

from popote_api.push.charge import TAILLE_MAX, charge_utile
from popote_api.push.garde_texte import PARAMETRES_AUTORISES, TEXTE_MAX, verifie_le_texte
from popote_api.push.types import (
    DEFINITIONS,
    MONDE_ACTIF_PAR_DEFAUT,
    Conduite,
    DefinitionDePush,
    Monde,
    TypeDePush,
)

FORME_DU_TYPE = re.compile(r"[a-z][a-z0-9_]{2,40}")
FORME_DU_MONDE = re.compile(r"[a-z][a-z0-9_]{2,40}")  # `push_setting.world`
# Le nom court de `private.push_condition_<nom>`, qui tient dans les 63 octets d'un nom de Postgres.
FORME_DE_LA_CONDITION = re.compile(r"[a-z][a-z0-9_]{2,40}")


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

    def test_le_gabarit_ne_dit_rien_d_intime(self, definition: DefinitionDePush) -> None:
        texte = definition.texte
        assert 0 < len(texte) <= 80
        verifie_le_texte(texte)

    def test_le_gabarit_ne_nomme_que_des_parametres_autorises_sans_conversion(
        self, definition: DefinitionDePush
    ) -> None:
        for _, nom, format_, conversion in Formatter().parse(definition.texte):
            assert nom is None or (nom in PARAMETRES_AUTORISES and not format_ and conversion is None)

    def test_le_plus_long_texte_forme_tient_dans_la_charge(self, definition: DefinitionDePush) -> None:
        # Quatre octets par signe, la borne du texte formé : aucun paramètre ne peut faire déborder la charge.
        charge = charge_utile("\U0001f600" * TEXTE_MAX, definition.chemin, "https://" + "x" * 60 + ".fr")
        assert len(charge) <= TAILLE_MAX
        assert json.loads(charge)["notification"]["body"] == "\U0001f600" * TEXTE_MAX

    def test_l_urgence_est_connue(self, definition: DefinitionDePush) -> None:
        assert definition.urgence in {"very-low", "low", "normal", "high"}

    def test_le_sujet_des_envois_d_un_type_regle_est_son_monde(self, definition: DefinitionDePush) -> None:
        # Hors d'un monde : la cuisine (jamais coupée) ou l'essai (demandé).
        attendu = {definition.monde.value} if definition.monde else {"kitchen", "test"}
        assert definition.sujet_des_envois in attendu

    def test_la_conduite_aux_heures_calmes_est_connue(self, definition: DefinitionDePush) -> None:
        assert definition.aux_heures_calmes in get_args(Conduite)

    def test_la_condition_est_un_nom_court_de_fonction(self, definition: DefinitionDePush) -> None:
        assert definition.condition is None or FORME_DE_LA_CONDITION.fullmatch(definition.condition)


def test_une_definition_qui_oublie_sa_conduite_aux_heures_calmes_ne_se_construit_pas() -> None:
    with pytest.raises(TypeError, match="aux_heures_calmes"):
        DefinitionDePush(  # type: ignore[call-arg]
            type=TypeDePush.ESSAI,
            texte="Sans conduite.",
            chemin="/",
            ttl_s=300,
            urgence="normal",
            monde=None,
            une_par_jour=False,
            sujet_des_envois="test",
        )


def test_l_essai_part_toujours_et_tout_de_suite() -> None:
    essai = DEFINITIONS[TypeDePush.ESSAI]
    assert (essai.monde, essai.aux_heures_calmes, essai.une_par_jour, essai.condition) == (
        None,
        "passer",
        False,
        None,
    )


def test_l_arrivee_dans_le_foyer_attend_le_matin_sous_le_sujet_du_foyer() -> None:
    arrivee = DEFINITIONS[TypeDePush.FOYER_ARRIVEE]
    assert arrivee.type.value == "household_member_joined"
    assert (arrivee.texte, arrivee.chemin) == ("Quelqu'un a rejoint ton foyer.", "/foyer")
    # La durée de vie qu'en donne la mise en file (0297) : un jour.
    assert arrivee.ttl_s == 86400
    assert (arrivee.monde, arrivee.sujet_des_envois) == (Monde.FOYER, "household")
    assert (arrivee.aux_heures_calmes, arrivee.une_par_jour, arrivee.condition) == ("differer", False, None)
