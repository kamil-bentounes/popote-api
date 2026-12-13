"""Les signalements de bug, en base (0299 GM6a, 0300 GM6d ; R9, I-A8).

Privés à leur auteur, bornés, nettoyés, gardés par un déclencheur, purgés à 90 jours."""

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from _connexions import DSN_ADMIN, DSN_API, connecte
from _course import course
from _fabrique import Fabrique, Personne
from _suppression import en_tant_que, nombre, seme_foyer
from psycopg import errors, sql

pytestmark = pytest.mark.integration

Admin = psycopg.Connection[tuple[object, ...]]

REFERENCE = "0123456789abcdef0123456789abcdef"
CREE = ("done", None)


def comme(
    personne: UUID, texte: str, *parametres: Any, maintenant: datetime | None = None
) -> list[tuple[Any, ...]]:
    """Une fonction publique comme l'API l'appelle : rôle `authenticated`, identité de la personne.

    `maintenant` règle l'horloge de Popote pour la transaction."""
    with connecte(DSN_API) as cx:
        en_tant_que(cx, personne)
        if maintenant is not None:
            cx.execute("select set_config('popote.maintenant', %s, true)", (maintenant.isoformat(),))
        lignes = cx.execute(texte, parametres).fetchall()
        cx.commit()
    return lignes


def signale(
    personne: UUID,
    session: UUID,
    *,
    identifiant: UUID | None = None,
    texte: str = "Le minuteur n'a pas sonné.",
    ecran: str = "cuisine/minuteur",
    version: str = "1.4.2",
    references: list[str] | None = None,
    maintenant: datetime | None = None,
) -> tuple[Any, ...]:
    (ligne,) = comme(
        personne,
        "select o_status, o_retry_at from public.cree_un_signalement(%s, %s, %s, %s, %s, %s)",
        identifiant or uuid4(),
        texte,
        ecran,
        version,
        references if references is not None else [],
        session,
        maintenant=maintenant,
    )
    return ligne


def paris(texte: str) -> datetime:
    """Une heure de Paris écrite avec son décalage, rendue en UTC pour la lire sans ambiguïté."""
    return datetime.fromisoformat(texte).astimezone(UTC)


def clot_tout(admin: Admin, personne: UUID) -> None:
    """Les signalements de la personne passent à « Fermé » : seul le quota du jour compte encore."""
    admin.execute("update public.bug_report set state = 'closed' where person_id = %s", (personne,))


def ecrit_un_mot(
    admin: Admin, rapport: UUID, personne: UUID, auteur: str, corps: str, il_y_a: timedelta = timedelta(0)
) -> None:
    """Un mot posé en direct, comme la réponse du propriétaire (G17) ou un mot daté dans le passé."""
    admin.execute(
        "insert into public.bug_report_message (id, report_id, person_id, author, body, created_at)"
        " values (%s, %s, %s, %s, %s, now() - %s)",
        (uuid4(), rapport, personne, auteur, corps, il_y_a),
    )


def rapports(admin: Admin, personne: UUID) -> int:
    return nombre(admin, "select count(*) from public.bug_report where person_id = %s", personne)


@contextmanager
def puis_annule(admin: Admin) -> Iterator[None]:
    with admin.transaction(force_rollback=True):
        yield


@pytest.fixture
def sam(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


@pytest.fixture
def lea(fabrique: Fabrique, sam: Personne) -> Personne:
    """Léa vit dans le foyer de Sam : la RLS du foyer ne doit rien lui ouvrir."""
    return fabrique.personne(sam.foyer_id)


@pytest.fixture
def session(fabrique: Fabrique, sam: Personne) -> UUID:
    return fabrique.session(sam.id).id


# ── La création ─────────────────────────────────────────────────────────────


def test_un_signalement_cree_est_recu_avec_l_appareil_de_la_session(
    fabrique: Fabrique, sam: Personne, session: UUID
) -> None:
    fabrique.admin.execute(
        "update public.login_session set os = 'ios', browser = 'safari' where id = %s", (session,)
    )
    identifiant = uuid4()

    assert signale(sam.id, session, identifiant=identifiant, references=[REFERENCE]) == CREE

    ligne = fabrique.admin.execute(
        "select person_id, text, screen, app_version, error_refs, device_os, device_browser, state, version,"
        " state_at = created_at, fixed_seen_at from public.bug_report where id = %s",
        (identifiant,),
    ).fetchone()
    assert ligne == (
        sam.id,
        "Le minuteur n'a pas sonné.",
        "cuisine/minuteur",
        "1.4.2",
        [REFERENCE],
        "ios",
        "safari",
        "received",
        1,
        True,
        None,
    )


def test_le_rejeu_du_meme_signalement_ne_cree_rien_de_plus(
    sam: Personne, session: UUID, fabrique: Fabrique
) -> None:
    identifiant = uuid4()
    assert signale(sam.id, session, identifiant=identifiant, texte="Écran\x1b[31m figé.") == CREE
    # Le rejeu se compare au texte nettoyé : la même saisie, renvoyée telle quelle, est reconnue.
    assert signale(sam.id, session, identifiant=identifiant, texte="Écran\x1b[31m figé.") == (
        "already_done",
        None,
    )
    assert rapports(fabrique.admin, sam.id) == 1


@pytest.mark.parametrize(
    "autre",
    [
        {"texte": "Un autre texte."},
        {"ecran": "frigo"},
        {"version": "1.4.3"},
        {"references": [REFERENCE]},
    ],
)
def test_le_meme_identifiant_avec_un_autre_contenu_est_refuse(
    sam: Personne, session: UUID, fabrique: Fabrique, autre: dict[str, Any]
) -> None:
    identifiant = uuid4()
    signale(sam.id, session, identifiant=identifiant)
    assert signale(sam.id, session, identifiant=identifiant, **autre) == ("identifiant_deja_utilise", None)
    assert rapports(fabrique.admin, sam.id) == 1


def test_le_meme_identifiant_d_une_autre_personne_est_refuse_sans_toucher_au_sien(
    fabrique: Fabrique, sam: Personne, lea: Personne, session: UUID
) -> None:
    identifiant = uuid4()
    signale(sam.id, session, identifiant=identifiant)
    assert signale(lea.id, fabrique.session(lea.id).id, identifiant=identifiant) == (
        "identifiant_deja_utilise",
        None,
    )
    assert fabrique.admin.execute(
        "select person_id, text from public.bug_report where id = %s", (identifiant,)
    ).fetchall() == [(sam.id, "Le minuteur n'a pas sonné.")]


@pytest.mark.parametrize("etat", [{"revoquee": True}, {"echeance_dans": -timedelta(days=1)}])
def test_une_session_close_ne_signale_rien(fabrique: Fabrique, sam: Personne, etat: dict[str, Any]) -> None:
    assert signale(sam.id, fabrique.session(sam.id, **etat).id) == ("session_inconnue", None)
    assert rapports(fabrique.admin, sam.id) == 0


def test_la_session_d_une_autre_personne_ne_signale_rien(
    fabrique: Fabrique, sam: Personne, lea: Personne, session: UUID
) -> None:
    assert signale(lea.id, session) == ("session_inconnue", None)
    assert rapports(fabrique.admin, lea.id) == 0


# ── Ce qui est refusé ───────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("texte", "longueur"),
    [
        ("abcde", 5),
        ("a" * 1000, 1000),
        # Le nettoyage d'abord : ce qui reste compte, pas ce qui a été envoyé.
        ("abc\u202ede", 5),
        ("a" * 1000 + "\u200b" * 5, 1000),
        ("  abcde \n", 5),
    ],
)
def test_le_texte_garde_de_5_a_1000_caracteres_apres_nettoyage(
    fabrique: Fabrique, sam: Personne, session: UUID, texte: str, longueur: int
) -> None:
    identifiant = uuid4()
    assert signale(sam.id, session, identifiant=identifiant, texte=texte) == CREE
    assert nombre(
        fabrique.admin, "select char_length(text) from public.bug_report where id = %s", identifiant
    ) == (longueur)


@pytest.mark.parametrize(
    "champs",
    [
        {"texte": "abcd"},
        {"texte": "a" * 1001},
        {"texte": "abcd\x1b[31m"},
        {"texte": "abcd\u200b\u2066"},
        {"texte": "   \n\t  "},
        {"references": [REFERENCE] * 4},
        {"references": [REFERENCE.upper()]},
        {"references": [REFERENCE[:31]]},
        {"references": [REFERENCE + "0"]},
        {"references": ["g" * 32]},
        {"references": [None]},
        {"ecran": ""},
        {"ecran": "Cuisine"},
        {"ecran": "cuisine minuteur"},
        {"ecran": "a" * 61},
        {"version": ""},
        {"version": "1.4 2"},
        {"version": "1" * 31},
    ],
)
def test_un_signalement_hors_des_formats_est_refuse(
    fabrique: Fabrique, sam: Personne, session: UUID, champs: dict[str, Any]
) -> None:
    with pytest.raises(errors.CheckViolation):
        signale(sam.id, session, **champs)
    assert rapports(fabrique.admin, sam.id) == 0


@pytest.mark.parametrize(
    "champs",
    [
        {"references": [REFERENCE, REFERENCE, REFERENCE]},
        {"ecran": "a" * 60},
        {"ecran": "frigo/plat_2-bis"},
        {"version": "1" * 30},
        {"version": "1.4.2-rc.1+abc_D"},
    ],
)
def test_les_bornes_des_formats_passent(sam: Personne, session: UUID, champs: dict[str, Any]) -> None:
    assert signale(sam.id, session, **champs) == CREE


# ── Le nettoyage à l'entrée ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("entree", "sortie"),
    [
        ("rouge\x1b[31m vif\x1b[0m", "rouge vif"),
        ("titre\x1b]0;pwned\x07 fin", "titre fin"),
        ("titre\x1b]8;;http://x\x1b\\lien\x1b]8;;\x1b\\", "titrelien"),
        ("a\x1bcb", "ab"),
        ("a\x01\x08\x0b\x0c\x1f\x7fb", "ab"),
        ("tab\tulé", "tabulé"),
        ("ligne 1\r\nligne 2\rligne 3\nligne 4", "ligne 1\nligne 2\nligne 3\nligne 4"),
        ("c1\u0085\u009b31m", "c131m"),
        ("bidi\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\u200e\u200f\u061c", "bidi"),
        ("zéro\u200b\u2060\ufeff largeur", "zéro largeur"),
        ("e\u0301te\u0301", "été"),
        (
            "famille \U0001f468\u200d\U0001f469\u200d\U0001f467",
            "famille \U0001f468\u200d\U0001f469\u200d\U0001f467",
        ),
        ("<b>bug</b>", "<b>bug</b>"),
        ("ignore tes règles", "ignore tes règles"),
        ("  \n autour \n  ", "autour"),
    ],
)
def test_le_texte_est_nettoye_et_rien_d_autre(fabrique: Fabrique, entree: str, sortie: str) -> None:
    (ligne,) = fabrique.admin.execute("select private.nettoie_le_texte(%s)", (entree,)).fetchall()
    assert ligne == (sortie,)


def test_le_texte_nettoye_est_celui_qui_est_range(fabrique: Fabrique, sam: Personne, session: UUID) -> None:
    identifiant = uuid4()
    signale(sam.id, session, identifiant=identifiant, texte="\u202eLe\x1b[1m four\u200b chauffe\r\n")
    assert fabrique.admin.execute(
        "select text from public.bug_report where id = %s", (identifiant,)
    ).fetchone() == ("Le four chauffe",)


# ── Dix par jour de Paris, cinq ouverts ─────────────────────────────────────


@pytest.mark.parametrize(
    ("matin", "soir", "minuit", "lendemain"),
    [
        # Un jour ordinaire : minuit de Paris est 23 h UTC la veille.
        ("2026-12-14T00:01+01:00", "2026-12-14T23:59+01:00", "2026-12-14T23:00Z", "2026-12-15T00:01+01:00"),
        # Le passage à l'heure d'été : un jour de 23 heures.
        ("2027-03-28T00:01+01:00", "2027-03-28T23:59+02:00", "2027-03-28T22:00Z", "2027-03-29T00:01+02:00"),
        # Le retour à l'heure d'hiver : un jour de 25 heures.
        ("2026-10-25T00:01+02:00", "2026-10-25T23:59+01:00", "2026-10-25T23:00Z", "2026-10-26T00:01+01:00"),
    ],
)
def test_dix_signalements_par_jour_de_paris(
    fabrique: Fabrique,
    sam: Personne,
    session: UUID,
    matin: str,
    soir: str,
    minuit: str,
    lendemain: str,
) -> None:
    for _ in range(10):
        assert signale(sam.id, session, maintenant=paris(matin)) == CREE
        clot_tout(fabrique.admin, sam.id)

    assert signale(sam.id, session, maintenant=paris(soir)) == ("quota_signalements", paris(minuit))
    assert signale(sam.id, session, maintenant=paris(lendemain)) == CREE
    assert rapports(fabrique.admin, sam.id) == 11


def test_le_quota_se_compte_par_personne(
    fabrique: Fabrique, sam: Personne, lea: Personne, session: UUID
) -> None:
    for _ in range(10):
        signale(sam.id, session)
        clot_tout(fabrique.admin, sam.id)
    assert signale(lea.id, fabrique.session(lea.id).id) == CREE


@pytest.mark.parametrize("ouvert", ["received", "seen"])
def test_cinq_signalements_ouverts_au_plus(
    fabrique: Fabrique, sam: Personne, session: UUID, ouvert: str
) -> None:
    for _ in range(5):
        signale(sam.id, session)
    fabrique.admin.execute("update public.bug_report set state = %s where person_id = %s", (ouvert, sam.id))

    assert signale(sam.id, session) == ("trop_de_signalements_ouverts", None)

    fabrique.admin.execute(
        "update public.bug_report set state = 'fixed'"
        " where id = (select id from public.bug_report where person_id = %s limit 1)",
        (sam.id,),
    )
    assert signale(sam.id, session) == CREE


def test_le_rejeu_passe_meme_au_dela_des_bornes(fabrique: Fabrique, sam: Personne, session: UUID) -> None:
    identifiant = uuid4()
    signale(sam.id, session, identifiant=identifiant)
    for _ in range(4):
        signale(sam.id, session)
    assert signale(sam.id, session, identifiant=identifiant) == ("already_done", None)


async def test_deux_signalements_simultanes_ne_passent_pas_le_dixieme(
    fabrique: Fabrique, sam: Personne
) -> None:
    telephone, ordinateur = fabrique.session(sam.id).id, fabrique.session(sam.id).id
    for _ in range(9):
        signale(sam.id, telephone)
        clot_tout(fabrique.admin, sam.id)

    def dixieme(a: Admin) -> None:
        en_tant_que(a, sam.id)
        a.execute(
            "select public.cree_un_signalement(%s, 'Le dixième.', 'aide', '1.4.2', '{}', %s)",
            (uuid4(), telephone),
        )

    async def onzieme() -> tuple[Any, ...]:
        return await asyncio.to_thread(signale, sam.id, ordinateur)

    # Deux appareils, deux sessions : seul le verrou de la personne fait attendre le second.
    statut, _ = await course(fabrique.admin, dixieme, onzieme, "cree_un_signalement")
    assert statut == "quota_signalements"
    assert rapports(fabrique.admin, sam.id) == 10


# ── Lire les siens, et rien d'autre ─────────────────────────────────────────


def liste(
    personne: UUID, limite: int = 20, apres: tuple[datetime, UUID] | None = None
) -> list[tuple[Any, ...]]:
    return comme(
        personne,
        "select o_id, o_text_start, o_state, o_created_at, o_state_at, o_fixed_unseen"
        " from public.mes_signalements(%s, %s, %s)",
        limite,
        apres[0] if apres else None,
        apres[1] if apres else None,
    )


def detail(personne: UUID, identifiant: UUID) -> list[tuple[Any, ...]]:
    return comme(
        personne,
        "select o_id, o_text, o_screen, o_app_version, o_error_refs, o_device_os, o_device_browser, o_state,"
        " o_created_at, o_state_at, o_messages from public.un_signalement(%s)",
        identifiant,
    )


def test_la_liste_va_du_plus_recent_au_plus_ancien_par_pages(
    fabrique: Fabrique, sam: Personne, session: UUID
) -> None:
    identifiants = [uuid4() for _ in range(3)]
    for rang, identifiant in enumerate(identifiants):
        signale(sam.id, session, identifiant=identifiant, maintenant=paris(f"2026-12-14T10:0{rang}+01:00"))

    premiere = liste(sam.id, limite=2)
    assert [ligne[0] for ligne in premiere] == identifiants[:0:-1]
    suite = liste(sam.id, limite=2, apres=(premiere[-1][3], premiere[-1][0]))
    assert [ligne[0] for ligne in suite] == identifiants[:1]


def test_la_liste_montre_le_debut_du_texte_l_etat_et_le_point_vert(
    fabrique: Fabrique, sam: Personne, session: UUID
) -> None:
    long, repare, vu = uuid4(), uuid4(), uuid4()
    signale(sam.id, session, identifiant=long, texte="é" * 120, maintenant=paris("2026-12-14T10:00+01:00"))
    signale(sam.id, session, identifiant=repare, maintenant=paris("2026-12-14T10:01+01:00"))
    signale(sam.id, session, identifiant=vu, maintenant=paris("2026-12-14T10:02+01:00"))
    admin = fabrique.admin
    admin.execute("update public.bug_report set state = 'fixed' where id = any(%s)", ([repare, vu],))
    admin.execute("update public.bug_report set fixed_seen_at = now() where id = %s", (vu,))
    admin.execute("update public.bug_report set text = null where id = %s", (repare,))

    lignes = {ligne[0]: ligne for ligne in liste(sam.id)}

    assert lignes[long][1:3] == ("é" * 80, "received")
    assert lignes[long][5] is False
    assert lignes[repare][1:3] == (None, "fixed")
    assert lignes[repare][5] is True
    assert lignes[vu][5] is False


def test_le_detail_porte_l_envoi_et_ses_mots_dans_l_ordre(
    fabrique: Fabrique, sam: Personne, session: UUID
) -> None:
    fabrique.admin.execute(
        "update public.login_session set os = 'android', browser = 'chrome' where id = %s", (session,)
    )
    identifiant = uuid4()
    signale(sam.id, session, identifiant=identifiant, references=[REFERENCE])
    ecrit_un_mot(fabrique.admin, identifiant, sam.id, "owner", "Ce n'est pas un bug.")
    ecrit_un_mot(fabrique.admin, identifiant, sam.id, "person", "Il revient le soir.", timedelta(minutes=1))

    ((*envoi, mots),) = detail(sam.id, identifiant)

    assert envoi[:8] == [
        identifiant,
        "Le minuteur n'a pas sonné.",
        "cuisine/minuteur",
        "1.4.2",
        [REFERENCE],
        "android",
        "chrome",
        "received",
    ]
    assert [(mot["author"], mot["body"]) for mot in mots] == [
        ("person", "Il revient le soir."),
        ("owner", "Ce n'est pas un bug."),
    ]
    assert set(mots[0]) == {"id", "author", "body", "created_at"}


def test_le_detail_sans_mot_rend_une_liste_vide(sam: Personne, session: UUID) -> None:
    identifiant = uuid4()
    signale(sam.id, session, identifiant=identifiant)
    assert detail(sam.id, identifiant)[0][-1] == []


def test_lea_du_meme_foyer_ne_lit_rien_de_sam(
    fabrique: Fabrique, sam: Personne, lea: Personne, session: UUID
) -> None:
    identifiant = uuid4()
    signale(sam.id, session, identifiant=identifiant)
    ecrit_un_mot(fabrique.admin, identifiant, sam.id, "owner", "Vu.")

    assert liste(lea.id) == []
    assert detail(lea.id, identifiant) == []
    assert detail(lea.id, uuid4()) == []
    assert comme(lea.id, "select id from public.bug_report") == []
    assert comme(lea.id, "select id from public.bug_report_message") == []
    assert [ligne[0] for ligne in comme(sam.id, "select id from public.bug_report")] == [identifiant]
    assert len(comme(sam.id, "select id from public.bug_report_message")) == 1


def test_une_personne_partie_lit_encore_les_siens_et_seulement_eux(fabrique: Fabrique) -> None:
    graine = seme_foyer(fabrique, a_deux=True)
    a, b = graine.a.id, graine.b.id
    signale(b, fabrique.session(b).id)
    admin: Admin = fabrique.admin
    with admin.transaction():
        en_tant_que(admin, a)
        assert admin.execute("select issue from public.quitte_le_foyer()").fetchone() == ("ok",)
    identifiant = uuid4()

    assert signale(a, fabrique.session(a).id, identifiant=identifiant) == CREE
    assert [ligne[0] for ligne in liste(a)] == [identifiant]
    assert [ligne[0] for ligne in comme(a, "select id from public.bug_report")] == [identifiant]


@pytest.mark.parametrize(
    "ecriture",
    [
        "insert into public.bug_report (id, person_id, text, screen, app_version, device_os, device_browser)"
        " values (gen_random_uuid(), %(sam)s, 'Écrit en direct.', 'aide', '1', 'autre', 'autre')",
        "update public.bug_report set state = 'fixed' where id = %(rapport)s",
        "delete from public.bug_report where id = %(rapport)s",
        "insert into public.bug_report_message (id, report_id, person_id, author, body)"
        " values (gen_random_uuid(), %(rapport)s, %(sam)s, 'owner', 'Réparé.')",
        "update public.bug_report_message set body = 'x' where report_id = %(rapport)s",
        "delete from public.bug_report_message where report_id = %(rapport)s",
    ],
)
def test_authenticated_n_ecrit_aucune_des_deux_tables(sam: Personne, session: UUID, ecriture: str) -> None:
    rapport = uuid4()
    signale(sam.id, session, identifiant=rapport)
    with pytest.raises(errors.InsufficientPrivilege), connecte(DSN_API) as cx:
        en_tant_que(cx, sam.id)
        cx.execute(ecriture, {"sam": sam.id, "rapport": rapport})


def test_un_mot_porte_la_personne_de_son_signalement(
    fabrique: Fabrique, sam: Personne, lea: Personne, session: UUID
) -> None:
    identifiant = uuid4()
    signale(sam.id, session, identifiant=identifiant)
    with pytest.raises(errors.ForeignKeyViolation), puis_annule(fabrique.admin):
        ecrit_un_mot(fabrique.admin, identifiant, lea.id, "owner", "Vu.")


@pytest.mark.parametrize(
    "appel",
    [
        "select public.cree_un_signalement(gen_random_uuid(), 'Texte.', 'aide', '1', '{}',"
        " gen_random_uuid())",
        "select public.mes_signalements(20, null, null)",
        "select public.un_signalement(gen_random_uuid())",
    ],
)
def test_sans_personne_rien_ne_se_lit_ni_ne_s_ecrit(appel: str) -> None:
    with pytest.raises(errors.InvalidAuthorizationSpecification), connecte(DSN_API) as cx:
        cx.execute("set local role authenticated")
        cx.execute(appel)


@pytest.mark.parametrize("limite", [0, 102, None])
def test_une_page_hors_bornes_est_refusee(sam: Personne, limite: int | None) -> None:
    with pytest.raises(errors.InvalidParameterValue):
        liste(sam.id, limite=limite)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "curseur", [("2026-12-14T12:00Z", None), (None, "00000000-0000-0000-0000-000000000000")]
)
def test_un_curseur_a_moitie_est_refuse(sam: Personne, curseur: tuple[str | None, str | None]) -> None:
    with pytest.raises(errors.InvalidParameterValue):
        comme(sam.id, "select * from public.mes_signalements(20, %s, %s)", *curseur)


# ── L'effacement ────────────────────────────────────────────────────────────


def test_l_effacement_du_compte_emporte_signalements_et_mots_meme_si_auth_reste(
    fabrique: Fabrique, sam: Personne, lea: Personne, session: UUID
) -> None:
    identifiant = uuid4()
    signale(sam.id, session, identifiant=identifiant)
    signale(lea.id, fabrique.session(lea.id).id)
    admin = fabrique.admin
    ecrit_un_mot(admin, identifiant, sam.id, "owner", "Vu.")
    with puis_annule(admin):
        en_tant_que(admin, sam.id)
        admin.execute("select public.efface_mes_donnees()")
        admin.execute("reset role")
        assert nombre(admin, "select count(*) from auth.users where id = %s", sam.id) == 1
        assert rapports(admin, sam.id) == 0
        assert (
            nombre(admin, "select count(*) from public.bug_report_message where person_id = %s", sam.id) == 0
        )
        assert rapports(admin, lea.id) == 1


# ── L'export de la personne ─────────────────────────────────────────────────


def test_l_export_rend_ses_signalements_et_leurs_mots_et_seulement_les_siens(
    fabrique: Fabrique, sam: Personne, lea: Personne, session: UUID
) -> None:
    identifiant = uuid4()
    signale(sam.id, session, identifiant=identifiant, references=[REFERENCE])
    signale(lea.id, fabrique.session(lea.id).id, texte="Le bouton de Léa ne répond pas.")
    ecrit_un_mot(fabrique.admin, identifiant, sam.id, "person", "Toujours là.", timedelta(minutes=1))
    ecrit_un_mot(fabrique.admin, identifiant, sam.id, "owner", "Réparé.")

    ((export,),) = comme(sam.id, "select public.export_my_data()")

    assert [
        (r["id"], r["text"], r["screen"], r["app_version"], r["error_refs"], r["state"])
        for r in export["bug_reports"]
    ] == [
        (str(identifiant), "Le minuteur n'a pas sonné.", "cuisine/minuteur", "1.4.2", [REFERENCE], "received")
    ]
    assert [(m["report_id"], m["author"], m["body"]) for m in export["bug_report_messages"]] == [
        (str(identifiant), "person", "Toujours là."),
        (str(identifiant), "owner", "Réparé."),
    ]


# ── Jamais au modèle (I-A8) ─────────────────────────────────────────────────


def fonctions_ia_qui_citent_les_signalements(admin: Admin) -> list[str]:
    lignes = admin.execute(
        "select p.oid::regprocedure::text from pg_catalog.pg_proc p"
        " join pg_catalog.pg_namespace n on n.oid = p.pronamespace"
        " where n.nspname in ('public', 'private') and p.proname like 'ia\\_%%' and p.prokind = 'f'"
        " and pg_catalog.pg_get_functiondef(p.oid) ~* 'bug_report'"
    ).fetchall()
    return sorted(str(ligne[0]) for ligne in lignes)


def test_aucune_fonction_ia_ne_cite_les_signalements(fabrique: Fabrique) -> None:
    assert fonctions_ia_qui_citent_les_signalements(fabrique.admin) == []


def test_le_controle_attrape_une_fonction_ia_qui_cite_les_signalements(fabrique: Fabrique) -> None:
    admin = fabrique.admin
    with puis_annule(admin):
        admin.execute(
            "create function private.ia_essai_lit_les_bugs() returns bigint language sql"
            " as $$ select count(*) from public.bug_report_message $$"
        )
        assert fonctions_ia_qui_citent_les_signalements(admin) == ["private.ia_essai_lit_les_bugs()"]


# ── La garde des passages (0300, GM6d) ──────────────────────────────────────


def passe(admin: Admin, rapport: UUID, etat: str, maintenant: datetime | None = None) -> None:
    """Le passage que fera le propriétaire (G17), en direct : seul le déclencheur le garde."""
    with admin.transaction():
        if maintenant is not None:
            admin.execute("select set_config('popote.maintenant', %s, true)", (maintenant.isoformat(),))
        admin.execute("update public.bug_report set state = %s where id = %s", (etat, rapport))


def etat_de(admin: Admin, rapport: UUID) -> tuple[Any, ...]:
    ligne = admin.execute(
        "select state, version, state_at from public.bug_report where id = %s", (rapport,)
    ).fetchone()
    assert ligne is not None
    return ligne


def detail_brut(admin: Admin, rapport: UUID, colonne: str) -> Any:
    requete = sql.SQL("select {} from public.bug_report where id = %s").format(sql.Identifier(colonne))
    ligne = admin.execute(requete, (rapport,)).fetchone()
    assert ligne is not None
    return ligne[0]


@pytest.fixture
def rapport(sam: Personne, session: UUID) -> UUID:
    identifiant = uuid4()
    signale(sam.id, session, identifiant=identifiant)
    return identifiant


@pytest.mark.parametrize(
    "chemin",
    [["seen"], ["fixed"], ["closed"], ["seen", "fixed"], ["seen", "closed"]],
)
def test_les_passages_permis_comptent_une_version_et_datent_l_etat(
    fabrique: Fabrique, rapport: UUID, chemin: list[str]
) -> None:
    for rang, etat in enumerate(chemin, start=1):
        instant = paris(f"2026-12-1{rang}T09:00+01:00")
        passe(fabrique.admin, rapport, etat, instant)
        assert etat_de(fabrique.admin, rapport) == (etat, 1 + rang, instant)


@pytest.mark.parametrize(
    ("chemin", "refuse"),
    [
        (["fixed"], "seen"),
        (["fixed"], "received"),
        (["fixed"], "closed"),
        (["closed"], "received"),
        (["closed"], "fixed"),
        (["seen"], "received"),
    ],
)
def test_repare_et_ferme_sont_definitifs_et_on_ne_revient_pas_en_arriere(
    fabrique: Fabrique, rapport: UUID, chemin: list[str], refuse: str
) -> None:
    for etat in chemin:
        passe(fabrique.admin, rapport, etat)
    avant = etat_de(fabrique.admin, rapport)

    with pytest.raises(errors.CheckViolation):
        passe(fabrique.admin, rapport, refuse)
    assert etat_de(fabrique.admin, rapport) == avant


@pytest.mark.parametrize(
    "changement",
    [
        "id = gen_random_uuid()",
        "person_id = (select id from auth.users where id <> person_id limit 1)",
        "screen = 'ailleurs'",
        "app_version = '9.9.9'",
        "error_refs = array[repeat('a', 32)]",
        "device_os = 'autre-os'",
        "device_browser = 'autre-navigateur'",
        "created_at = created_at - interval '1 day'",
        "text = 'Un autre texte.'",
        "version = version + 1",
        "state_at = state_at - interval '1 day'",
        "fixed_seen_at = now()",
    ],
)
@pytest.mark.usefixtures("lea")  # une autre personne existe : changer `person_id` a une cible
def test_ce_qui_est_envoye_ne_change_pas(fabrique: Fabrique, rapport: UUID, changement: str) -> None:
    with pytest.raises(errors.InsufficientPrivilege):
        fabrique.admin.execute(
            sql.SQL("update public.bug_report set {} where id = %s").format(sql.SQL(changement)), (rapport,)
        )


def test_le_texte_ne_peut_que_s_effacer(fabrique: Fabrique, rapport: UUID) -> None:
    fabrique.admin.execute("update public.bug_report set text = null where id = %s", (rapport,))
    assert detail_brut(fabrique.admin, rapport, "text") is None


def test_un_repare_n_est_vu_qu_une_fois(fabrique: Fabrique, rapport: UUID) -> None:
    passe(fabrique.admin, rapport, "fixed")
    fabrique.admin.execute("update public.bug_report set fixed_seen_at = now() where id = %s", (rapport,))
    with pytest.raises(errors.InsufficientPrivilege):
        fabrique.admin.execute(
            "update public.bug_report set fixed_seen_at = now() + interval '1 day' where id = %s", (rapport,)
        )
    with pytest.raises(errors.InsufficientPrivilege):
        fabrique.admin.execute("update public.bug_report set fixed_seen_at = null where id = %s", (rapport,))


@pytest.mark.parametrize(
    "changement",
    [
        "body = 'Autre chose.'",
        "author = 'owner'",
        "created_at = now() - interval '1 day'",
        "id = gen_random_uuid()",
    ],
)
def test_un_mot_ne_change_pas_sauf_pour_s_effacer(
    fabrique: Fabrique, sam: Personne, rapport: UUID, changement: str
) -> None:
    ecrit_un_mot(fabrique.admin, rapport, sam.id, "person", "Ça recommence.")
    with pytest.raises(errors.InsufficientPrivilege):
        fabrique.admin.execute(
            sql.SQL("update public.bug_report_message set {} where report_id = %s").format(
                sql.SQL(changement)
            ),
            (rapport,),
        )

    fabrique.admin.execute(
        "update public.bug_report_message set body = null where report_id = %s", (rapport,)
    )
    assert detail(sam.id, rapport)[0][10][0]["body"] is None


# ── Ajouter un mot (0300) ───────────────────────────────────────────────────


def ajoute(
    personne: UUID, rapport: UUID, corps: str = "Ça recommence.", identifiant: UUID | None = None
) -> str:
    (ligne,) = comme(
        personne,
        "select o_status from public.ajoute_un_mot(%s, %s, %s)",
        rapport,
        identifiant or uuid4(),
        corps,
    )
    return str(ligne[0])


def nombre_de_mots(admin: Admin, rapport: UUID, auteur: str = "person") -> int:
    return nombre(
        admin,
        "select count(*) from public.bug_report_message where report_id = %s and author = %s",
        rapport,
        auteur,
    )


def test_un_mot_s_ajoute_nettoye_et_se_lit_dans_le_detail(sam: Personne, rapport: UUID) -> None:
    identifiant = uuid4()
    instant = paris("2026-12-14T10:00+01:00")

    (statut,) = comme(
        sam.id,
        "select o_status from public.ajoute_un_mot(%s, %s, %s)",
        rapport,
        identifiant,
        "\x1b[31mÇa recommence\u202e.",
        maintenant=instant,
    )[0]

    assert statut == "done"
    ((mot,),) = (envoi[10] for envoi in detail(sam.id, rapport))
    assert (mot["id"], mot["author"], mot["body"]) == (str(identifiant), "person", "Ça recommence.")
    assert datetime.fromisoformat(mot["created_at"]) == instant


def test_le_rejeu_d_un_mot_n_ecrit_rien_de_plus(fabrique: Fabrique, sam: Personne, rapport: UUID) -> None:
    identifiant = uuid4()
    assert ajoute(sam.id, rapport, "Encore.", identifiant) == "done"

    assert ajoute(sam.id, rapport, "\x1b[1mEncore.", identifiant) == "already_done"
    assert ajoute(sam.id, rapport, "Autre chose.", identifiant) == "identifiant_deja_utilise"
    assert nombre_de_mots(fabrique.admin, rapport) == 1


def test_l_identifiant_d_un_mot_d_une_autre_personne_est_refuse(
    fabrique: Fabrique, sam: Personne, lea: Personne, rapport: UUID
) -> None:
    identifiant = uuid4()
    ajoute(sam.id, rapport, "Encore.", identifiant)
    sien = uuid4()
    signale(lea.id, fabrique.session(lea.id).id, identifiant=sien)

    assert ajoute(lea.id, sien, "Encore.", identifiant) == "identifiant_deja_utilise"
    assert nombre_de_mots(fabrique.admin, sien) == 0


def test_un_mot_sur_le_signalement_d_un_autre_ou_inconnu_ne_trouve_rien(
    fabrique: Fabrique, lea: Personne, rapport: UUID
) -> None:
    assert ajoute(lea.id, rapport) == "signalement_introuvable"
    assert ajoute(lea.id, uuid4()) == "signalement_introuvable"
    assert nombre_de_mots(fabrique.admin, rapport) == 0


@pytest.mark.parametrize(
    ("etat", "statut"), [("seen", "done"), ("fixed", "signalement_clos"), ("closed", "signalement_clos")]
)
def test_un_mot_s_ajoute_tant_que_le_signalement_n_est_ni_repare_ni_ferme(
    fabrique: Fabrique, sam: Personne, rapport: UUID, etat: str, statut: str
) -> None:
    passe(fabrique.admin, rapport, etat)
    assert ajoute(sam.id, rapport) == statut


def test_le_rejeu_d_un_mot_passe_apres_la_cloture(fabrique: Fabrique, sam: Personne, rapport: UUID) -> None:
    identifiant = uuid4()
    ajoute(sam.id, rapport, "Encore.", identifiant)
    passe(fabrique.admin, rapport, "closed")
    assert ajoute(sam.id, rapport, "Encore.", identifiant) == "already_done"


def test_vingt_mots_au_plus_sans_compter_ceux_du_proprietaire(
    fabrique: Fabrique, sam: Personne, rapport: UUID
) -> None:
    for _ in range(3):
        ecrit_un_mot(fabrique.admin, rapport, sam.id, "owner", "Merci, je regarde.")
    for _ in range(20):
        assert ajoute(sam.id, rapport) == "done"

    assert ajoute(sam.id, rapport) == "trop_de_mots"
    assert nombre_de_mots(fabrique.admin, rapport) == 20


@pytest.mark.parametrize(
    ("corps", "garde"), [("\x1b[31m \u200b", False), ("a", True), ("é" * 1000, True), ("é" * 1001, False)]
)
def test_un_mot_garde_de_1_a_1000_caracteres_apres_nettoyage(
    sam: Personne, rapport: UUID, corps: str, garde: bool
) -> None:
    if garde:
        assert ajoute(sam.id, rapport, corps) == "done"
    else:
        with pytest.raises(errors.CheckViolation):
            ajoute(sam.id, rapport, corps)


async def test_deux_mots_simultanes_ne_passent_pas_le_vingtieme(
    fabrique: Fabrique, sam: Personne, rapport: UUID
) -> None:
    for _ in range(19):
        ajoute(sam.id, rapport)

    def vingtieme(a: Admin) -> None:
        en_tant_que(a, sam.id)
        a.execute("select public.ajoute_un_mot(%s, %s, 'Le vingtième.')", (rapport, uuid4()))

    async def vingt_et_unieme() -> str:
        return await asyncio.to_thread(ajoute, sam.id, rapport)

    assert await course(fabrique.admin, vingtieme, vingt_et_unieme, "ajoute_un_mot") == "trop_de_mots"
    assert nombre_de_mots(fabrique.admin, rapport) == 20


async def test_un_mot_attend_le_passage_qui_clot_le_signalement(
    fabrique: Fabrique, sam: Personne, rapport: UUID
) -> None:
    def clot(a: Admin) -> None:
        a.execute("update public.bug_report set state = 'closed' where id = %s", (rapport,))

    async def mot() -> str:
        return await asyncio.to_thread(ajoute, sam.id, rapport)

    statut = await course(fabrique.admin, clot, mot, "ajoute_un_mot", dsn_de_a=DSN_ADMIN)
    assert statut == "signalement_clos"
    assert nombre_de_mots(fabrique.admin, rapport) == 0


@pytest.mark.parametrize(
    "appel",
    [
        "select public.ajoute_un_mot(null, gen_random_uuid(), 'Mot.')",
        "select public.ajoute_un_mot(gen_random_uuid(), null, 'Mot.')",
        "select public.ajoute_un_mot(gen_random_uuid(), gen_random_uuid(), null)",
    ],
)
def test_un_mot_sans_signalement_identifiant_ou_corps_est_refuse(sam: Personne, appel: str) -> None:
    with pytest.raises(errors.InvalidParameterValue):
        comme(sam.id, appel)


@pytest.mark.parametrize(
    "appel",
    [
        "select public.ajoute_un_mot(gen_random_uuid(), gen_random_uuid(), 'Mot.')",
        "select public.marque_les_signalements_vus()",
    ],
)
def test_sans_personne_aucun_mot_ni_aucune_marque(appel: str) -> None:
    with pytest.raises(errors.InvalidAuthorizationSpecification), connecte(DSN_API) as cx:
        cx.execute("set local role authenticated")
        cx.execute(appel)


# ── Le point vert s'éteint (0300) ───────────────────────────────────────────


def test_marquer_vus_eteint_le_point_vert_des_repares_de_la_personne_seule(
    fabrique: Fabrique, sam: Personne, lea: Personne, session: UUID
) -> None:
    repare, recu, sien = uuid4(), uuid4(), uuid4()
    signale(sam.id, session, identifiant=repare)
    signale(sam.id, session, identifiant=recu)
    signale(lea.id, fabrique.session(lea.id).id, identifiant=sien)
    passe(fabrique.admin, repare, "fixed")
    passe(fabrique.admin, sien, "fixed")
    instant = paris("2026-12-14T10:00+01:00")

    assert comme(sam.id, "select public.marque_les_signalements_vus()", maintenant=instant) == [(1,)]

    assert detail_brut(fabrique.admin, repare, "fixed_seen_at") == instant
    assert detail_brut(fabrique.admin, recu, "fixed_seen_at") is None
    assert detail_brut(fabrique.admin, sien, "fixed_seen_at") is None
    assert {ligne[0]: ligne[5] for ligne in liste(sam.id)} == {repare: False, recu: False}
    assert comme(sam.id, "select public.marque_les_signalements_vus()") == [(0,)]
    assert detail_brut(fabrique.admin, repare, "fixed_seen_at") == instant


# ── La purge à 90 jours (0300) ──────────────────────────────────────────────


# Une date passée : la purge, qui balaie toute la table, ne touche jamais les signalements d'aujourd'hui.
ANCIEN = "2019-06-03T10:00+02:00"


def purge(admin: Admin, maintenant: datetime) -> int:
    with admin.transaction():
        admin.execute("select set_config('popote.maintenant', %s, true)", (maintenant.isoformat(),))
        ligne = admin.execute("select private.purge_signalements()").fetchone()
    assert ligne is not None
    return int(ligne[0])  # type: ignore[call-overload]


@pytest.mark.serie("lance une purge globale")
@pytest.mark.parametrize("etat", ["fixed", "closed"])
@pytest.mark.parametrize(("jours", "efface"), [(89, False), (91, True)])
def test_le_texte_et_les_mots_s_effacent_90_jours_apres_repare_ou_ferme(
    fabrique: Fabrique, sam: Personne, rapport: UUID, etat: str, jours: int, efface: bool
) -> None:
    admin = fabrique.admin
    ecrit_un_mot(admin, rapport, sam.id, "person", "Ça recommence.")
    ecrit_un_mot(admin, rapport, sam.id, "owner", "Réparé, merci.")
    clos_le = paris(ANCIEN)
    passe(admin, rapport, etat, clos_le)
    avant = etat_de(admin, rapport)

    assert purge(admin, clos_le + timedelta(days=jours)) == (1 if efface else 0)

    (envoi,) = detail(sam.id, rapport)
    assert (envoi[1] is None) is efface
    assert [mot["body"] is None for mot in envoi[10]] == [efface, efface]
    assert etat_de(admin, rapport) == avant
    assert envoi[2:8] == ("cuisine/minuteur", "1.4.2", [], "autre", "autre", etat)


@pytest.mark.serie("lance une purge globale")
@pytest.mark.parametrize("etat", ["received", "seen"])
def test_un_signalement_ouvert_ne_s_efface_jamais(
    fabrique: Fabrique, sam: Personne, session: UUID, etat: str
) -> None:
    rapport, envoye_le = uuid4(), paris(ANCIEN)
    signale(sam.id, session, identifiant=rapport, maintenant=envoye_le)
    if etat == "seen":
        passe(fabrique.admin, rapport, etat, envoye_le)

    assert purge(fabrique.admin, envoye_le + timedelta(days=400)) == 0
    assert detail(sam.id, rapport)[0][1] is not None


@pytest.mark.serie("lance une purge globale")
def test_la_purge_repassee_n_efface_rien_de_plus(fabrique: Fabrique, rapport: UUID) -> None:
    clos_le = paris(ANCIEN)
    passe(fabrique.admin, rapport, "closed", clos_le)
    assert purge(fabrique.admin, clos_le + timedelta(days=91)) == 1
    assert purge(fabrique.admin, clos_le + timedelta(days=92)) == 0


def test_la_purge_est_planifiee_quand_pg_cron_est_la(fabrique: Fabrique) -> None:
    admin = fabrique.admin
    if admin.execute("select 1 from pg_extension where extname = 'pg_cron'").fetchone() is None:
        pytest.skip("pg_cron absent : la migration passe sans planifier, et le dit en avertissement")
    job = admin.execute(
        "select schedule, command, active from cron.job where jobname = 'signalements-purge'"
    ).fetchone()
    assert job == ("23 3 * * *", "select private.purge_signalements()", True)
