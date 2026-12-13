"""Les rappels de la cuisine (spec Cuisiner § 11.3, § 16, critère 23) : rien d'intime à l'écran."""

import pytest

from popote_api.push.types import DEFINITIONS, DefinitionDePush, TypeDePush

RAPPELS_DE_LA_CUISINE = [
    DEFINITIONS[TypeDePush.MINUTEUR_SONNE],
    DEFINITIONS[TypeDePush.MINUTEUR_OUBLIE],
    DEFINITIONS[TypeDePush.SESSION_COMMENCE],
    DEFINITIONS[TypeDePush.SESSION_A_RANGER],
]


@pytest.mark.parametrize("definition", RAPPELS_DE_LA_CUISINE, ids=lambda d: d.type.value)
def test_un_rappel_ne_nomme_aucun_plat_ni_aucun_chiffre_ni_montant(definition: DefinitionDePush) -> None:
    assert not any(c.isdigit() or c in "€$£{}%" for c in definition.texte)
    assert "euro" not in definition.texte.lower()


@pytest.mark.parametrize("definition", RAPPELS_DE_LA_CUISINE, ids=lambda d: d.type.value)
def test_un_rappel_mene_a_la_cuisine_a_toute_heure_sans_interrupteur(definition: DefinitionDePush) -> None:
    # Un minuteur sonne la nuit aussi, et ranger un plat cuit ne peut pas attendre 8 h.
    assert (definition.chemin, definition.monde, definition.aux_heures_calmes, definition.une_par_jour) == (
        "/cuisiner",
        None,
        "passer",
        False,
    )
