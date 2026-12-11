"""Les comptes offerts au retour de la banque : les lisibles, une fois chacun, jamais un déjà branché."""

import hashlib
import hmac

from popote_api.domain.banque.proposition import (
    COMPTES_OFFERTS_AU_PLUS,
    CompteOffert,
    comptes_offerts,
    identite,
)
from popote_api.infra.banque import CompteLu

CLE = b"k" * 32


def lu(nom: str, *, uid: str | None = "uid", last4: str = "0189", kind: str = "CACC") -> CompteLu:
    return CompteLu(uid=uid, last4=last4, kind=kind, currency="EUR", identification_hash=f"empreinte-{nom}")


def test_l_identite_est_un_hmac_opaque_et_stable_de_l_empreinte_du_prestataire() -> None:
    attendu = hmac.new(CLE, b"identite|empreinte-joint", hashlib.sha256).hexdigest()
    assert identite(CLE, "empreinte-joint") == attendu
    assert identite(b"j" * 32, "empreinte-joint") != attendu
    assert "empreinte" not in attendu


def test_chaque_compte_lisible_est_offert_dans_l_ordre_de_la_banque() -> None:
    offerts = comptes_offerts((lu("joint"), lu("livret", last4="AB12", kind="SVGS")), CLE, frozenset())
    assert offerts == (
        CompteOffert(0, "0189", "CACC", identite(CLE, "empreinte-joint")),
        CompteOffert(1, "AB12", "SVGS", identite(CLE, "empreinte-livret")),
    )


def test_un_compte_illisible_n_est_pas_offert_et_ne_prend_pas_de_rang() -> None:
    comptes = (
        lu("bloque", uid=None),
        lu("court", last4="189"),
        lu("etrange", last4="01-9"),
        lu("inconnu", kind="TRAN"),
        lu("bon"),
    )
    assert comptes_offerts(comptes, CLE, frozenset()) == (
        CompteOffert(0, "0189", "CACC", identite(CLE, "empreinte-bon")),
    )


def test_une_identite_rendue_deux_fois_n_est_offerte_qu_une_fois() -> None:
    offerts = comptes_offerts((lu("joint", last4="0001"), lu("joint", last4="0002")), CLE, frozenset())
    assert [compte.last4 for compte in offerts] == ["0001"]


def test_un_compte_deja_branche_dans_le_foyer_n_est_pas_offert() -> None:
    offerts = comptes_offerts((lu("joint"), lu("perso")), CLE, frozenset({identite(CLE, "empreinte-joint")}))
    assert [(compte.ordinal, compte.identity_hmac) for compte in offerts] == [
        (0, identite(CLE, "empreinte-perso"))
    ]


def test_au_dela_du_plafond_les_comptes_suivants_ne_sont_pas_offerts() -> None:
    comptes = tuple(lu(str(rang)) for rang in range(COMPTES_OFFERTS_AU_PLUS + 3))
    offerts = comptes_offerts(comptes, CLE, frozenset())
    assert [compte.ordinal for compte in offerts] == list(range(COMPTES_OFFERTS_AU_PLUS))


def test_ce_qui_part_en_base_ne_porte_ni_uid_ni_empreinte() -> None:
    (offert,) = comptes_offerts((lu("joint", uid="uid-secret"),), CLE, frozenset())
    assert offert.pour_la_base() == {
        "ordinal": 0, "last4": "0189", "kind": "CACC", "identity_hmac": identite(CLE, "empreinte-joint")
    }  # fmt: skip
    assert "uid-secret" not in repr(offert) and "empreinte" not in repr(offert)
