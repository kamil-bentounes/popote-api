"""Le vecteur de la RFC 8291 (§ 5 et annexe A) : la bibliothèque rend l'exemple, octet pour octet."""

import base64

import http_ece
from cryptography.hazmat.primitives.asymmetric import ec

# Recopié de https://www.rfc-editor.org/rfc/rfc8291.txt, § 5 et annexe A : des clés d'exemple, sans valeur.
TEXTE = b"When I grow up, I want to be a watermelon"
SECRET_D_AUTHENTIFICATION = "BTBZMqHH6r4Tts7J_aSIgg"  # gitleaks:allow
RECEVEUR_PUBLIQUE = (
    "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4"  # gitleaks:allow
    "bjyPjs7Vd8pZGH6SRpkNtoIAiw4"  # gitleaks:allow
)
RECEVEUR_PRIVEE = "q1dXpw3UpT5VOmu_cf_v6ih07Aems3njxI-JWgLcM94"  # gitleaks:allow
EMETTEUR_PRIVEE = "yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"  # gitleaks:allow
SEL = "DGv6ra1nlYgDCS1FRnbzlw"  # gitleaks:allow
CORPS_ATTENDU = (
    "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27ml"  # gitleaks:allow
    "mlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPT"  # gitleaks:allow
    "pK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN"  # gitleaks:allow
)


def decode(texte: str) -> bytes:
    return base64.urlsafe_b64decode(texte + "=" * (-len(texte) % 4))


def cle_privee(texte: str) -> ec.EllipticCurvePrivateKey:
    return ec.derive_private_key(int.from_bytes(decode(texte), "big"), ec.SECP256R1())


def test_la_bibliotheque_rend_le_corps_de_la_rfc_octet_pour_octet() -> None:
    corps = http_ece.encrypt(
        TEXTE,
        salt=decode(SEL),
        private_key=cle_privee(EMETTEUR_PRIVEE),
        dh=decode(RECEVEUR_PUBLIQUE),
        auth_secret=decode(SECRET_D_AUTHENTIFICATION),
        version="aes128gcm",
    )
    assert corps == decode(CORPS_ATTENDU)
    # 86 octets d'en-tête et 58 de texte chiffré (la RFC écrit `Content-Length: 145` : une coquille).
    assert len(corps) == 144


def test_le_receveur_de_la_rfc_dechiffre_le_corps_de_la_rfc() -> None:
    clair = http_ece.decrypt(
        decode(CORPS_ATTENDU),
        private_key=cle_privee(RECEVEUR_PRIVEE),
        auth_secret=decode(SECRET_D_AUTHENTIFICATION),
        version="aes128gcm",
    )
    assert clair == TEXTE
