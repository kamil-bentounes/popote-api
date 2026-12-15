"""`ops/parcours_foyer.py` (0.4ter F11) : ses garde-fous et ses lectures, sans réseau.

La course entière se joue contre l'API et la base locales dans `tests/integration/test_parcours_foyer.py`.
"""

import hashlib
import json
import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import parcours_foyer as course
import parcours_sans_mot_de_passe

REF = "abcdefghijklmnopqrst"
DSN_D_ESSAI = f"postgresql://postgres.{REF}:secret@aws-0-eu-west-3.pooler.supabase.com:5432/postgres"
# Écrite ici, pas importée : si la constante dérivait, ce test le verrait.
REFERENCE_DE_LA_PROD = "mjlxfffdirlqmmjzhorg"
BILAN = {
    "reminders_sent": 1,
    "accounts_erased": 0,
    "remaining": 0,
    "abandoned": 0,
    "dropped": 0,
    "due": 0,
    "armed": False,
}


@pytest.fixture(autouse=True)
def essai_epingle_sur_la_reference_de_test(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        parcours_sans_mot_de_passe,
        "EMPREINTE_DE_LA_REFERENCE_D_ESSAI",
        hashlib.sha256(REF.encode()).hexdigest(),
    )


def lance(*argv: str, dsn: str = DSN_D_ESSAI) -> tuple[int, list[str]]:
    lignes: list[str] = []
    sortie = course.main(list(argv), {"ESSAI_DSN": dsn}, ask=pytest.fail, say=lignes.append)
    return sortie, lignes


@pytest.mark.parametrize(
    ("dsn", "motif"),
    [
        ("", "ESSAI_DSN est absente"),
        (
            f"postgresql://postgres.{REFERENCE_DE_LA_PROD}:x@aws-0-eu-west-3.pooler.supabase.com/postgres",
            "prod",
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


def test_sam_et_lea_recoivent_dans_la_boite_de_kamil_sous_deux_etiquettes_que_le_balayage_reconnait() -> None:
    adresses = course.addresses(" Kamil.B@Exemple.fr ", "0a1b2c3d4e5f")

    assert adresses == course.Addresses(
        host="kamil.b+preuve-f11-0a1b2c3d4e5f-sam@exemple.fr",
        guest="kamil.b+preuve-f11-0a1b2c3d4e5f@exemple.fr",
    )
    balayees = re.compile(re.escape(course.SWEPT_ADDRESSES).replace("%", ".*"))
    assert all(balayees.fullmatch(adresse) for adresse in (adresses.host, adresses.guest))


def test_une_passe_appelee_qui_repond_200_rend_ses_nombres() -> None:
    nombres = course.read_pass("appelee", 200, json.dumps(BILAN))

    assert (nombres["reminders_sent"], nombres["accounts_erased"]) == (1, 0)


@pytest.mark.parametrize(
    ("outcome", "status", "content", "motif"),
    [
        ("sans_secret", None, "", "`sans_secret`"),
        ("sans_extension", None, "", "`sans_extension`"),
        ("erreur", None, "", "`erreur`"),
        ("appelee", None, "", "sans réponse"),
        ("appelee", 401, '{"code": "signature_invalide"}', "HTTP 401"),
        ("appelee", 200, "{}", "illisible"),
        ("appelee", 200, json.dumps(BILAN | {"armed": "false"}), "illisible"),
    ],
)
def test_une_passe_non_appelee_sans_reponse_refusee_ou_illisible_est_un_ecart(
    outcome: str, status: int | None, content: str, motif: str
) -> None:
    with pytest.raises(parcours_sans_mot_de_passe.Ecart, match=motif):
        course.read_pass(outcome, status, content)


def test_un_evenement_qui_porte_une_adresse_une_ip_ou_un_prenom_est_releve() -> None:
    valeurs = [
        ("connexion_reussie", "0f0e7c1a-5a62-4c46-9d1b-7a0d7f3c2b11"),
        ("connexion_reussie", "\\x9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"),
        ("invitation_creee", "lea+preuve@exemple.fr"),
        ("session_fermee", "vu depuis 192.168.1.20"),
        ("compte_supprime", "fe80::1ff:fe23:4567:890a"),
        ("deconnexion", "au revoir LÉA"),
    ]

    fuites = course.leaks(valeurs, course.FIRST_NAMES)

    assert fuites == ["invitation_creee", "session_fermee", "compte_supprime", "deconnexion"]


def test_le_bilan_applique_les_cibles_du_foyer() -> None:
    lignes: list[str] = []

    tenu = parcours_sans_mot_de_passe.bilan(
        {"lecture du foyer": [160.0] * 20, "départ": [900.0]}, lignes.append, course.TARGETS_MS
    )

    assert not tenu
    assert lignes == [
        "   lecture du foyer : p95 160 ms sur 20 mesure(s), cible 150 ms : DÉPASSÉ.",
        "   départ : p95 900 ms sur 1 mesure(s), sans verdict (cible 1000 ms).",
    ]
