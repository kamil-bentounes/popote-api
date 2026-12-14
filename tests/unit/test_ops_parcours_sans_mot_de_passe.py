"""`ops/parcours_sans_mot_de_passe.py` (0.4bis S16) : ses garde-fous et ses lectures, sans réseau.

La course entière se joue contre l'API et la base locales dans `tests/integration/
test_parcours_sans_mot_de_passe.py`.
"""

import asyncio
import hashlib
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import parcours_sans_mot_de_passe as course

REF = "abcdefghijklmnopqrst"
DSN_D_ESSAI = f"postgresql://postgres.{REF}:secret@aws-0-eu-west-3.pooler.supabase.com:5432/postgres"
# Écrite ici, pas importée : si la constante dérivait, ce test le verrait.
REFERENCE_DE_LA_PROD = "mjlxfffdirlqmmjzhorg"
COOKIE = "__Host-popote_session=jeton; Max-Age=7776000; Path=/; SameSite=lax; Secure; HttpOnly"


@pytest.fixture(autouse=True)
def essai_epingle_sur_la_reference_de_test(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(course, "EMPREINTE_DE_LA_REFERENCE_D_ESSAI", hashlib.sha256(REF.encode()).hexdigest())


def lance(*argv: str, dsn: str = DSN_D_ESSAI) -> tuple[int, list[str]]:
    lignes: list[str] = []
    sortie = course.main(list(argv), {"ESSAI_DSN": dsn}, demander=pytest.fail, dire=lignes.append)
    return sortie, lignes


@pytest.mark.parametrize(
    ("dsn", "motif"),
    [
        ("", "ESSAI_DSN est absente"),
        (
            f"postgresql://postgres.{REFERENCE_DE_LA_PROD}:x@aws-0-eu-west-3.pooler.supabase.com/postgres",
            "prod",
        ),
        (
            "postgresql://postgres.tsrqponmlkjihgfedcba:x@aws-0-eu-west-3.pooler.supabase.com/postgres",
            "essai",
        ),
        ("postgresql://postgres:postgres@127.0.0.1:54322/postgres", "essai"),
    ],
)
def test_toute_base_autre_que_l_essai_est_refusee_avant_la_moindre_connexion(dsn: str, motif: str) -> None:
    sortie, lignes = lance("--a-blanc", dsn=dsn)

    assert sortie == 2
    assert lignes[0].startswith("REFUS") and motif in lignes[0]


@pytest.mark.parametrize("boite", [None, "kamil+deja@exemple.fr", "pas une adresse"])
def test_une_boite_absente_ou_deja_etiquetee_est_refusee_avant_la_moindre_connexion(
    boite: str | None,
) -> None:
    sortie, lignes = lance(*(["--boite", boite] if boite else []))

    assert (sortie, lignes) == (2, ["REFUS : --boite n'a pas la forme d'une adresse simple (sans « + »)."])


def test_l_invitee_recoit_dans_la_boite_de_kamil_sous_une_etiquette_que_le_balayage_reconnait() -> None:
    adresse = course.adresse_de_l_invitee(" Kamil.B@Exemple.fr ", "0a1b2c3d4e5f")

    assert adresse == "kamil.b+preuve-s16-0a1b2c3d4e5f@exemple.fr"


def test_seul_un_lien_d_invitation_de_l_essai_donne_son_jeton() -> None:
    jeton = "J" * 43

    assert course.jeton_du_lien(f" https://essai.notre-popote.fr/invitation#{jeton}\n", course.ESSAI) == jeton
    for lien in (
        f"https://notre-popote.fr/invitation#{jeton}",
        f"https://essai.notre-popote.fr/invitation#{jeton}x",
    ):
        with pytest.raises(course.Ecart):
            course.jeton_du_lien(lien, course.ESSAI)


def test_le_premier_verdict_de_chaque_mecanisme_compte() -> None:
    entete = (
        "mx.google.com; dkim=pass header.i=@notre-popote.fr; dkim=fail header.i=@relais.example;"
        " SPF=pass smtp.mailfrom=notre-popote.fr; dmarc=fail (p=NONE) header.from=notre-popote.fr"
    )

    assert course.verdicts_du_mail(entete) == {"dkim": "pass", "spf": "pass", "dmarc": "fail"}


def test_le_cookie_de_session_porte_exactement_ses_attributs() -> None:
    assert course.verifie_le_cookie(COOKIE) == "jeton"


@pytest.mark.parametrize(
    "entete",
    [
        None,
        COOKIE.replace("__Host-", ""),
        COOKIE.replace("; Secure", ""),
        COOKIE.replace("; HttpOnly", ""),
        COOKIE.replace("SameSite=lax", "SameSite=None"),
        COOKIE.replace("Path=/", "Path=/api"),
        COOKIE + "; Domain=notre-popote.fr",
        COOKIE.replace("=jeton", "="),
    ],
)
def test_un_cookie_sans_l_un_de_ses_attributs_est_un_ecart(entete: str | None) -> None:
    with pytest.raises(course.Ecart):
        course.verifie_le_cookie(entete)


def test_le_p95_est_la_mesure_de_rang_le_plus_proche() -> None:
    assert course.p95([float(n) for n in range(20, 0, -1)]) == 19.0
    assert course.p95([7.0]) == 7.0


def test_une_route_assez_mesuree_au_dela_de_sa_cible_fait_echouer_le_bilan() -> None:
    lignes: list[str] = []

    tenu = course.bilan({"ouverture par clé": [450.0] * 20, "demande de code": [900.0] * 2}, lignes.append)

    assert not tenu
    assert lignes == [
        "   demande de code : p95 900 ms sur 2 mesure(s), sans verdict (cible 250 ms).",
        "   ouverture par clé : p95 450 ms sur 20 mesure(s), cible 400 ms : DÉPASSÉ.",
    ]


def test_sous_l_echantillon_minimal_aucune_route_ne_fait_echouer_le_bilan() -> None:
    assert course.bilan({"ouverture par clé": [999.0] * (course.ECHANTILLON_MIN - 1)}, lambda _: None)


@pytest.mark.parametrize(
    ("retry_after", "attente"), [("7", [7]), (None, None), ("0", None), ("soon", None), ("961", None)]
)
async def test_une_limite_atteinte_s_attend_le_temps_que_dit_retry_after_borne(
    monkeypatch: pytest.MonkeyPatch, retry_after: str | None, attente: list[int] | None
) -> None:
    attendues: list[float] = []

    async def note(secondes: float) -> None:
        attendues.append(secondes)

    monkeypatch.setattr(asyncio, "sleep", note)
    reponse = httpx.Response(429, headers={"Retry-After": retry_after} if retry_after else {})
    async with httpx.AsyncClient() as client:
        limite = course.Course(client, course.ESSAI, lambda _: None).attend(reponse, "ouvertures par clé")
        if attente is None:
            with pytest.raises(course.Ecart):
                await limite
        else:
            await limite
    assert attendues == (attente or [])
