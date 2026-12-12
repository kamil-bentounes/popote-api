"""G19 : le registre de ce que Popote garde (spec § 11, arbitrage I3).

Chaque ligne porte la preuve de sa durée (le test qui la borne, dans ce dépôt) ou le plan qui l'annonce quand
sa purge n'y est pas encore : une preuve qui ne mène à aucun test fait échouer ce fichier.
"""

import re
from pathlib import Path

import pytest

from popote_api.domain.retention import (
    RETENTIONS,
    Duration,
    OnAccountDeletion,
    Proof,
    RetainedThing,
    Retention,
    RetentionUnit,
)

RACINE = Path(__file__).resolve().parents[2]


def _definit_le_test(preuve: Proof) -> bool:
    texte = (RACINE / preuve.path).read_text(encoding="utf-8")
    motif = rf"^\s*(?:async\s+)?(?:def|class)\s+{re.escape(preuve.test)}\b"
    return re.search(motif, texte, re.MULTILINE) is not None


def test_chaque_chose_a_une_ligne_et_une_seule() -> None:
    choses = [ligne.thing for ligne in RETENTIONS]
    assert sorted(choses) == sorted(RetainedThing)


@pytest.mark.parametrize("ligne", RETENTIONS, ids=lambda ligne: ligne.thing.value)
def test_chaque_preuve_mene_a_un_test_qui_existe(ligne: Retention) -> None:
    if ligne.proof is None:
        assert ligne.announced_by
        return
    assert (RACINE / ligne.proof.path).is_file(), ligne.proof.path
    assert _definit_le_test(ligne.proof), f"{ligne.proof.test} absent de {ligne.proof.path}"


@pytest.mark.parametrize(
    "preuve",
    [
        Proof("tests/integration/absent.py", "test_rien"),
        Proof("tests/unit/test_retention.py", "test_qui_n_existe_pas"),
    ],
)
def test_une_preuve_sans_test_est_vue(preuve: Proof) -> None:
    assert not ((RACINE / preuve.path).is_file() and _definit_le_test(preuve))


def test_une_ligne_a_soit_une_preuve_soit_une_annonce() -> None:
    duree = Duration(RetentionUnit.DAYS, 3)
    with pytest.raises(ValueError, match="une preuve ou une annonce, et une seule"):
        Retention(RetainedThing.SENT_NOTIFICATIONS, duree, OnAccountDeletion.ERASED_NOW, 30)
    with pytest.raises(ValueError, match="une preuve ou une annonce, et une seule"):
        Retention(
            RetainedThing.SENT_NOTIFICATIONS,
            duree,
            OnAccountDeletion.ERASED_NOW,
            30,
            proof=Proof("tests/unit/test_retention.py", "test_chaque_chose_a_une_ligne_et_une_seule"),
            announced_by="un plan",
        )


@pytest.mark.parametrize(
    "unite", [RetentionUnit.DAYS, RetentionUnit.MONTHS, RetentionUnit.UNTIL_CLOSED_PLUS_DAYS]
)
def test_une_duree_comptee_exige_un_nombre_positif_ou_nul(unite: RetentionUnit) -> None:
    for valeur in (None, -1):
        with pytest.raises(ValueError, match="nombre"):
            Duration(unite, valeur)
    assert Duration(unite, 0).value == 0


@pytest.mark.parametrize(
    "unite",
    [
        RetentionUnit.UNTIL_ACCOUNT_DELETION,
        RetentionUnit.WHILE_HOUSEHOLD_EXISTS,
        RetentionUnit.UNTIL_READ_END,
    ],
)
def test_une_duree_sans_compte_refuse_un_nombre(unite: RetentionUnit) -> None:
    with pytest.raises(ValueError, match="nombre"):
        Duration(unite, 30)
    assert Duration(unite).value is None
