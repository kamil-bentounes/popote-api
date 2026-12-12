"""Les règles d'un `robots.txt` pour notre robot, selon la RFC 9309."""

import time

import pytest

from popote_api.infra.robots import parse_robots

AGENT = "PopoteLecture"


def allows(text: str, target: str) -> bool:
    return parse_robots(text, AGENT).allows(target)


def test_un_fichier_vide_permet_tout() -> None:
    assert allows("", "/tarte")


def test_disallow_interdit_le_chemin_et_ce_qui_le_prolonge() -> None:
    text = "User-agent: *\nDisallow: /prive"

    assert not allows(text, "/prive")
    assert not allows(text, "/prive/tarte?part=4")
    assert not allows(text, "/privee")
    assert allows(text, "/tarte")
    assert allows(text, "/recettes/prive")


def test_un_disallow_vide_ne_ferme_rien() -> None:
    assert allows("User-agent: *\nDisallow:", "/tarte")


def test_le_groupe_de_notre_robot_remplace_celui_de_tous() -> None:
    assert not allows("User-agent: PopoteLecture\nDisallow: /\n\nUser-agent: *\nAllow: /", "/tarte")
    assert allows("User-agent: *\nDisallow: /\n\nUser-agent: PopoteLecture\nAllow: /", "/tarte")
    assert allows("User-agent: *\nDisallow: /\n\nUser-agent: PopoteLecture\nDisallow:", "/tarte")


def test_un_user_agent_se_juge_par_son_jeton_sans_sa_version() -> None:
    assert not allows("User-agent: PopoteLecture/1\nDisallow: /", "/tarte")
    assert not allows("User-agent: PopoteLecture (+https://popote.example)\nDisallow: /", "/tarte")
    assert allows("User-agent: PopoteLecture-Test\nDisallow: /", "/tarte")


def test_un_groupe_d_un_autre_robot_ne_nous_concerne_pas() -> None:
    assert allows("User-agent: Googlebot\nDisallow: /", "/tarte")
    assert allows("User-agent: Popote\nDisallow: /", "/tarte")


def test_noms_et_cles_se_lisent_sans_casse() -> None:
    assert not allows("user-AGENT: popotelecture\nDISALLOW: /", "/tarte")


def test_plusieurs_user_agent_de_suite_partagent_leurs_regles() -> None:
    assert not allows("User-agent: Googlebot\nUser-agent: PopoteLecture\nDisallow: /", "/tarte")


def test_les_groupes_de_notre_robot_se_cumulent() -> None:
    text = (
        "User-agent: PopoteLecture\nDisallow: /a\n\n"
        "User-agent: Googlebot\nDisallow: /\n\n"
        "User-agent: PopoteLecture\nDisallow: /b"
    )

    assert not allows(text, "/a")
    assert not allows(text, "/b")
    assert allows(text, "/c")


def test_une_regle_apres_une_regle_appartient_au_meme_groupe_et_un_user_agent_en_ouvre_un_autre() -> None:
    text = "User-agent: PopoteLecture\nDisallow: /a\nDisallow: /b\nUser-agent: Googlebot\nDisallow: /c"

    assert not allows(text, "/b")
    assert allows(text, "/c")


@pytest.mark.parametrize(
    ("text", "target", "allowed"),
    [
        ("User-agent: *\nAllow: /\nDisallow: /prive", "/prive/tarte", False),
        ("User-agent: *\nAllow: /\nDisallow: /prive", "/tarte", True),
        ("User-agent: *\nDisallow: /\nAllow: /recettes", "/recettes/tarte", True),
        ("User-agent: *\nDisallow: /\nAllow: /recettes", "/menus", False),
        ("User-agent: *\nDisallow: /tarte\nAllow: /tarte", "/tarte", True),
    ],
)
def test_le_motif_le_plus_long_decide_et_allow_l_emporte_a_egalite(
    text: str, target: str, allowed: bool
) -> None:
    assert allows(text, target) is allowed


@pytest.mark.parametrize(
    ("pattern", "target", "matched"),
    [
        ("/*?imprimer", "/tarte?imprimer=1", True),
        ("/*?imprimer", "/tarte", False),
        ("/*.pdf$", "/menus/semaine.pdf", True),
        ("/*.pdf$", "/menus/semaine.pdf?v=2", False),
        ("/tarte$", "/tarte", True),
        ("/tarte$", "/tartes", False),
        ("/a*b*c", "/a-c-b-c", True),
        ("/a*b*c$", "/abcabc", True),
        ("/a*bc$", "/abc", True),
        ("/a*bc$", "/ac", False),
        ("/ab*b$", "/ab", False),
        ("*/brouillon", "/recettes/brouillon/1", True),
        ("/**", "/tarte", True),
    ],
)
def test_etoile_et_dollar(pattern: str, target: str, matched: bool) -> None:
    assert allows(f"User-agent: *\nDisallow: {pattern}", target) is not matched


@pytest.mark.parametrize(
    ("pattern", "target"),
    [
        ("/crème", "/cr%C3%A8me"),
        ("/cr%c3%a8me", "/cr%C3%A8me"),
        ("/%7Eamis", "/~amis"),
        ("/tarte/%62%61%7A", "/tarte/baz"),
        ("/tarte-a-%2A.html", "/tarte-a-*.html"),
        ("/tarte-%24", "/tarte-$"),
        ("/prix$euros", "/prix$euros"),
    ],
)
def test_les_echappements_se_comparent_sous_la_forme_de_la_rfc(pattern: str, target: str) -> None:
    assert not allows(f"User-agent: *\nDisallow: {pattern}", target)


@pytest.mark.parametrize(
    ("pattern", "target"),
    [
        ("/a%2Fb", "/a/b"),
        ("/tarte%3Fpart", "/tarte?part"),
        ("/tarte-a-%2A", "/tarte-a-crumble"),
        ("/tarte-%24", "/tarte-"),
    ],
)
def test_un_caractere_reserve_echappe_reste_une_lettre(pattern: str, target: str) -> None:
    assert allows(f"User-agent: *\nDisallow: {pattern}", target)


def test_commentaires_lignes_inconnues_et_regles_hors_groupe_sont_ignores() -> None:
    text = (
        "Disallow: /\n"
        "# User-agent: PopoteLecture\n"
        "User-agent: * # tout le monde\n"
        "Crawl-delay: 10\n"
        "Disallow: /prive # pas ici\n"
        "Sitemap: https://recettes.example/plan.xml\n"
        "ligne sans deux-points\n"
    )

    assert allows(text, "/tarte")
    assert not allows(text, "/prive")


def test_les_fins_de_ligne_cr_et_crlf_separent_les_lignes() -> None:
    assert not allows("User-agent: *\rDisallow: /a\r\nDisallow: /b", "/a")
    assert not allows("User-agent: *\rDisallow: /a\r\nDisallow: /b", "/b")


def test_robots_txt_reste_toujours_lisible() -> None:
    assert allows("User-agent: *\nDisallow: /", "/robots.txt")


def test_un_motif_pathologique_se_juge_sans_retour_arriere() -> None:
    text = "User-agent: *\nDisallow: /" + "*a" * 5_000 + "b"
    target = "/" + "a" * 2_000

    started = time.perf_counter()
    assert allows(text, target)
    assert time.perf_counter() - started < 1
