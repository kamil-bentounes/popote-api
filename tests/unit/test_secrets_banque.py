"""Le coffre des secrets de la banque : aller-retour, contexte lié, rotation, refus des chiffrés abîmés."""

import os

import pytest
from hypothesis import given
from hypothesis import strategies as st

from popote_api.infra.secrets_banque import Coffre, SecretIllisible

CONTEXTE = b"budget_bank_secret|session|11111111-1111-4111-8111-111111111111"
CLE_1 = bytes(range(32))
CLE_2 = bytes(range(32, 64))


def test_aller_retour() -> None:
    coffre = Coffre(CLE_1, 1)
    assert coffre.dechiffre(coffre.chiffre(b"jeton de session", CONTEXTE), CONTEXTE) == b"jeton de session"


@given(clair=st.binary(max_size=256), contexte=st.binary(max_size=64))
def test_aller_retour_pour_tout_clair_et_tout_contexte(clair: bytes, contexte: bytes) -> None:
    coffre = Coffre(CLE_1, 1)
    assert coffre.dechiffre(coffre.chiffre(clair, contexte), contexte) == clair


def test_le_contexte_d_une_autre_ligne_est_refuse() -> None:
    coffre = Coffre(CLE_1, 1)
    chiffre = coffre.chiffre(b"secret", CONTEXTE)
    with pytest.raises(SecretIllisible):
        coffre.dechiffre(chiffre, CONTEXTE.replace(b"1111", b"2222", 1))


def test_un_octet_change_est_refuse_partout() -> None:
    coffre = Coffre(CLE_1, 1)
    chiffre = coffre.chiffre(b"secret", CONTEXTE)
    for position in range(len(chiffre)):
        abime = bytearray(chiffre)
        abime[position] ^= 1
        with pytest.raises(SecretIllisible):
            coffre.dechiffre(bytes(abime), CONTEXTE)


def test_la_cle_precedente_reste_lisible_pendant_une_rotation() -> None:
    ancien = Coffre(CLE_1, 1).chiffre(b"secret", CONTEXTE)
    coffre = Coffre(CLE_2, 2, {1: CLE_1})
    assert coffre.dechiffre(ancien, CONTEXTE) == b"secret"
    assert coffre.chiffre(b"secret", CONTEXTE)[1] == 2


def test_une_cle_retiree_n_est_plus_lisible() -> None:
    ancien = Coffre(CLE_1, 1).chiffre(b"secret", CONTEXTE)
    with pytest.raises(SecretIllisible):
        Coffre(CLE_2, 2).dechiffre(ancien, CONTEXTE)


# Identifiants fixes : les octets tirés changent à chaque collecte ; pytest-xdist veut la même liste partout.
@pytest.mark.parametrize(
    "chiffre",
    [b"", b"\x01\x01", b"\x02" + os.urandom(40), b"\x01" + os.urandom(40)],
    ids=["vide", "trop-court", "version-inconnue", "version-1-illisible"],
)
def test_chiffres_malformes_refuses_sans_message_de_la_bibliotheque(chiffre: bytes) -> None:
    with pytest.raises(SecretIllisible) as erreur:
        Coffre(CLE_1, 1).dechiffre(chiffre, CONTEXTE)
    assert erreur.value.__cause__ is None


def test_deux_chiffrements_du_meme_clair_different_et_les_nonces_sont_uniques() -> None:
    coffre = Coffre(CLE_1, 1)
    nonces = {coffre.chiffre(b"x", CONTEXTE)[2:14] for _ in range(100_000)}
    assert len(nonces) == 100_000


def test_cles_invalides_refusees() -> None:
    with pytest.raises(ValueError, match="32 octets"):
        Coffre(b"trop courte", 1)
    with pytest.raises(ValueError, match="32 octets"):
        Coffre(CLE_1, 300)
    with pytest.raises(ValueError, match="même identifiant"):
        Coffre(CLE_1, 1, {1: CLE_2})


def test_repr_masque() -> None:
    assert repr(Coffre(CLE_1, 1)) == "Coffre(...)"


def test_l_identifiant_de_cle_est_lie_au_chiffre() -> None:
    meme_cle_sous_un_autre_identifiant = Coffre(CLE_1, 2)
    chiffre = bytearray(Coffre(CLE_1, 1).chiffre(b"secret", CONTEXTE))
    with pytest.raises(SecretIllisible):
        meme_cle_sous_un_autre_identifiant.dechiffre(
            bytes(chiffre[:1]) + b"\x02" + bytes(chiffre[2:]), CONTEXTE
        )
