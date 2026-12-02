"""Le jeton RS256 d'Enable Banking : forme, durée, garde, refus des clés faibles."""

import base64
import json
import threading
from typing import Any

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa

from popote_api.infra.jwt_banque import CleRefusee, SignataireBanque

APPLICATION = "00000000-0000-4000-8000-000000000001"


def _pem(cle: Any) -> bytes:
    return cle.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )


@pytest.fixture(scope="module")
def cle() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(65537, 3072)


def _decode(morceau: str) -> Any:
    return json.loads(base64.urlsafe_b64decode(morceau + "=" * (-len(morceau) % 4)))


def test_jeton_signe_en_rs256_verifiable_par_la_cle_publique(cle: rsa.RSAPrivateKey) -> None:
    signataire = SignataireBanque(_pem(cle), APPLICATION, horloge=lambda: 1_800_000_000.0)
    en_tete, corps, signature = signataire.jeton().split(".")
    assert _decode(en_tete) == {"typ": "JWT", "alg": "RS256", "kid": APPLICATION}
    assert _decode(corps) == {
        "iss": "enablebanking.com",
        "aud": "api.enablebanking.com",
        "iat": 1_799_999_990,
        "exp": 1_800_000_290,
    }
    cle.public_key().verify(
        base64.urlsafe_b64decode(signature + "=" * (-len(signature) % 4)),
        f"{en_tete}.{corps}".encode(),
        padding.PKCS1v15(),
        hashes.SHA256(),
    )


def test_duree_de_vie_bien_sous_le_maximum_du_prestataire(cle: rsa.RSAPrivateKey) -> None:
    corps = _decode(SignataireBanque(_pem(cle), APPLICATION, horloge=lambda: 1.8e9).jeton().split(".")[1])
    assert corps["exp"] - corps["iat"] == 300 <= 86_400


def test_jeton_garde_240_s_puis_renouvele(cle: rsa.RSAPrivateKey) -> None:
    maintenant = [1.8e9]
    signataire = SignataireBanque(_pem(cle), APPLICATION, horloge=lambda: maintenant[0])
    premier = signataire.jeton()
    maintenant[0] += 239
    assert signataire.jeton() == premier
    maintenant[0] += 2
    assert signataire.jeton() != premier


def test_un_seul_jeton_par_intervalle_sous_concurrence(cle: rsa.RSAPrivateKey) -> None:
    signataire = SignataireBanque(_pem(cle), APPLICATION, horloge=lambda: 1.8e9)
    jetons: list[str] = []
    fils = [threading.Thread(target=lambda: jetons.append(signataire.jeton())) for _ in range(8)]
    for fil in fils:
        fil.start()
    for fil in fils:
        fil.join()
    assert len(set(jetons)) == 1


@pytest.mark.parametrize(
    "pem",
    [
        b"pas une cle",
        _pem(rsa.generate_private_key(65537, 2048)),
        _pem(ec.generate_private_key(ec.SECP256R1())),
    ],
    ids=["illisible", "trop courte", "elliptique"],
)
def test_cle_refusee(pem: bytes) -> None:
    with pytest.raises(CleRefusee) as erreur:
        SignataireBanque(pem, APPLICATION)
    assert "PRIVATE" not in str(erreur.value)


def test_repr_ne_montre_ni_cle_ni_jeton_ni_application(cle: rsa.RSAPrivateKey) -> None:
    signataire = SignataireBanque(_pem(cle), APPLICATION)
    jeton = signataire.jeton()
    assert "PRIVATE" not in repr(signataire)
    assert jeton not in repr(signataire)
    assert APPLICATION not in repr(signataire)


def test_une_horloge_qui_recule_renouvelle_le_jeton(cle: rsa.RSAPrivateKey) -> None:
    maintenant = [1.8e9]
    signataire = SignataireBanque(_pem(cle), APPLICATION, horloge=lambda: maintenant[0])
    premier = signataire.jeton()
    maintenant[0] -= 100
    assert signataire.jeton() != premier
