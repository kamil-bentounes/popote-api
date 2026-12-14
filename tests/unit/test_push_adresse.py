"""La liste blanche des services de push : un refus par piège connu, aucune adresse devinée."""

import pytest

from popote_api.push.adresse import adresse_push_valide

ACCEPTEES = [
    "https://fcm.googleapis.com/fcm/send/AbC-_123",
    "https://fcm.googleapis.com/wp/AbC-_123",
    "https://updates.push.services.mozilla.com/wpush/v2/AbCdEfGh",
    "https://web.push.apple.com/AbCdEfGhIjKl",
    "https://wns2-par02p.notify.windows.com/w/?token=AbCd",
]
REFUSEES = [
    "https://FCM.googleapis.com/fcm/send/AbC-_123",
    "HTTPS://fcm.googleapis.com/fcm/send/AbC-_123",
    "https://fcm.googleapis.com:443/fcm/send/AbC-_123",
    "https://fcm.googleapis.com:0443/fcm/send/AbC-_123",
    "https://fcm.googleapis.com:/fcm/send/AbC-_123",
    "https://evil.test\\.push.apple.com/fcm/send/xx",
    "https://evil.test%2f.push.apple.com/fcm/send/xx",
    "https://a_b.notify.windows.com/fcm/send/xxxxx",
    "https://a;b.push.apple.com/fcm/send/xxxxxxxx",
    "https://a..push.apple.com/fcm/send/xxxxxxxxx",
    "http://fcm.googleapis.com/fcm/send/AbC-_123",
    "https://fcm.googleapis.com.evil.test/fcm/send/x",
    "https://evil.fcm.googleapis.com/fcm/send/x",
    "https://xfcm.googleapis.com/fcm/send/x",
    "https://fcm.googleapis.com@evil.test/fcm/send/x",
    "https://user:pw@fcm.googleapis.com/fcm/send/x",
    "https://user@fcm.googleapis.com/fcm/send/x",
    "https://fcm.googleapis.com:8443/fcm/send/x",
    "https://fcm.googleapis.com:0/fcm/send/x",
    "https://fcm.googleapis.com\\@evil.test/fcm/send/x",
    "https://fcm.googleapis.com./fcm/send/x",
    "https://127.0.0.1/fcm/send/xxxxxxxx",
    "https://[::1]/fcm/send/xxxxxxxxxxxxxx",
    "https://2130706433/fcm/send/xxxxxxxxxx",
    "https://localhost/fcm/send/xxxxxxxxxxxx",
    "https://push.apple.com/fcm/send/xxxxxxxx",
    "https://.push.apple.com/fcm/send/xxxxxxx",
    "https://fcm.googleapis.com/fcm/send/x#fragment",
    "https://fcm.googleapis.com/fcm/send/x y",
    "https://fcm.googleapis.com/fcm/send/x\ty",
    "https://fcm.googleapis.com/fcm/send/x\ny",
    "https://fcm.googleapis.com/fcm/send/x\x07y",
    "https://fcm.googleapis.com/fcm/send/x" + chr(0xA0) + "y",
    "https://f" + chr(0x441) + "m.googleapis.com/fcm/send/xxxx",
    "https://fcm.googleapis.com",
    "https://fcm.googleapis.com/" + "x" * 2048,
    "ftp://fcm.googleapis.com/fcm/send/xxxxxx",
    "//fcm.googleapis.com/fcm/send/xxxxxxxxxx",
    "https:///fcm/send/xxxxxxxxxxxxxxxx",
    "",
    "https://",
    None,
    42,
    b"https://fcm.googleapis.com/fcm/send/x",
]


@pytest.mark.parametrize("adresse", ACCEPTEES)
def test_une_adresse_d_un_service_connu_passe(adresse: str) -> None:
    assert adresse_push_valide(adresse)


@pytest.mark.parametrize("adresse", REFUSEES)
def test_un_piege_est_refuse(adresse: object) -> None:
    assert not adresse_push_valide(adresse)


def test_le_joker_veut_une_etiquette_avant_le_suffixe() -> None:
    assert adresse_push_valide("https://a.push.apple.com/xxxxxxxxxxx")
    assert not adresse_push_valide("https://push.apple.com/xxxxxxxxxxx")
    assert not adresse_push_valide("https://notify.windows.com/xxxxxxxxxxx")


def test_un_hote_de_test_ne_passe_que_s_il_est_declare() -> None:
    faux = "http://127.0.0.1:9911/push/abcdefgh"
    assert not adresse_push_valide(faux)
    assert not adresse_push_valide(faux, hotes_de_test={"127.0.0.1:9912"})
    assert adresse_push_valide(faux, hotes_de_test={"127.0.0.1:9911"})
    assert not adresse_push_valide("https://127.0.0.1:9911/push/abcdefgh", hotes_de_test={"127.0.0.1:9911"})


def test_la_longueur_maximale_est_incluse() -> None:
    debut = "https://fcm.googleapis.com/"
    assert adresse_push_valide(debut + "x" * (2048 - len(debut)))
    assert not adresse_push_valide(debut + "x" * (2049 - len(debut)))


def test_un_hote_de_test_s_ecrit_une_seule_fois() -> None:
    declares = {"127.0.0.1:9911"}
    assert not adresse_push_valide("http://127.0.0.1/push/abcdefghij", hotes_de_test=declares)
    assert not adresse_push_valide("http://user@127.0.0.1:9911/push/abcdefgh", hotes_de_test=declares)


def test_un_hote_de_test_nomme_n_admet_que_https_sans_port() -> None:
    """En local, le vrai service d'un Chromium d'essai (`jmt17.google.com`, N14) hors de la liste blanche."""
    vraie = "https://jmt17.google.com/fcm/send/abcdefgh"
    assert not adresse_push_valide(vraie)
    assert adresse_push_valide(vraie, hotes_de_test={"jmt17.google.com"})
    assert not adresse_push_valide(vraie, hotes_de_test={"google.com"})
    for autre in (
        "http://jmt17.google.com/fcm/send/abcdefgh",
        "https://jmt17.google.com:443/fcm/send/abcdefgh",
        "https://JMT17.google.com/fcm/send/abcdefgh",
        "https://x.jmt17.google.com/fcm/send/abcdefgh",
    ):
        assert not adresse_push_valide(autre, hotes_de_test={"jmt17.google.com"}), autre
