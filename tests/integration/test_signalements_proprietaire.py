"""Les fonctions du propriétaire sur les signalements, en base (0306 GM6c ; spec § 10.3, arbitrage I2, D6).

Le seul lecteur des signalements des autres : un compte désigné par son UUID, appelé par le script
local (`popote_internal`), jamais par une route. Chaque lecture laisse une trace, chaque clôture
prévient l'auteur."""

import asyncio
import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from _connexions import DSN_ADMIN, DSN_API, DSN_INTERNAL, connecte
from _course import course
from _fabrique import Fabrique, Personne
from _suppression import en_tant_que, nombre
from psycopg import errors
from test_push_abonnements import enregistre
from test_signalements import ajoute, ecrit_un_mot, signale

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "ops"))

import designe_le_proprietaire as designe
import signalements as script

pytestmark = [
    pytest.mark.integration,
    pytest.mark.serie("le propriétaire est une ligne unique de toute la base"),
]

Admin = psycopg.Connection[tuple[object, ...]]

LISTE = "select * from private.owner_liste(%s, %s)"
LIT = "select * from private.owner_lit(%s, %s)"
PASSE = "select o_status, o_version from private.owner_passe(%s, %s, %s, %s)"
REPOND = "select o_status from private.owner_repond(%s, %s, %s, %s)"
FONCTIONS = {
    "owner_liste": "private.owner_liste(uuid, boolean)",
    "owner_lit": "private.owner_lit(uuid, uuid)",
    "owner_passe": "private.owner_passe(uuid, uuid, text, integer)",
    "owner_repond": "private.owner_repond(uuid, uuid, uuid, text)",
}
APPELS = {
    "owner_liste": "select private.owner_liste(%s, false)",
    "owner_lit": "select private.owner_lit(%s, gen_random_uuid())",
    "owner_passe": "select private.owner_passe(%s, gen_random_uuid(), 'seen', 1)",
    "owner_repond": "select private.owner_repond(%s, gen_random_uuid(), gen_random_uuid(), 'Mot.')",
}
# Ce que les fonctions du propriétaire ont le droit de nommer : les signalements, le journal, la file push.
PERMIS = {
    "public.bug_report",
    "public.bug_report_message",
    "public.bug_report_image",
    "public.maintenant",
    "private.verifie_le_proprietaire",
    "private.nettoie_le_texte",
    "private.ecrit_evenement",
    "private.met_en_file_push",
}


def en_proprietaire(texte: str, *parametres: Any) -> list[tuple[Any, ...]]:
    """Comme le script : `popote_internal`, rôle courant, sans rien emprunter."""
    with connecte(DSN_INTERNAL) as cx:
        lignes = cx.execute(texte, parametres).fetchall()
        cx.commit()
    return lignes


@pytest.fixture
def proprietaire(fabrique: Fabrique) -> Iterator[UUID]:
    """Un compte désigné le temps du test ; la désignation d'avant revient ensuite."""
    admin = fabrique.admin
    avant = admin.execute("select person_id from private.proprietaire").fetchone()
    compte = fabrique.compte()
    admin.execute(
        "insert into private.proprietaire (person_id) values (%s)"
        " on conflict (singleton) do update set person_id = excluded.person_id",
        (compte,),
    )
    yield compte
    if avant is None:
        admin.execute("delete from private.proprietaire")
    else:
        admin.execute("update private.proprietaire set person_id = %s", avant)


@pytest.fixture
def sam(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


@pytest.fixture
def session(fabrique: Fabrique, sam: Personne) -> UUID:
    return fabrique.session(sam.id).id


@pytest.fixture
def rapport(sam: Personne, session: UUID) -> UUID:
    identifiant = uuid4()
    signale(sam.id, session, identifiant=identifiant, texte="Le minuteur n'a pas sonné.")
    return identifiant


def passe(proprietaire: UUID, rapport: UUID, etat: str, version: int) -> tuple[str, int | None]:
    ((statut, nouvelle),) = en_proprietaire(PASSE, proprietaire, rapport, etat, version)
    return statut, nouvelle


def repond(
    proprietaire: UUID, rapport: UUID, corps: str = "Merci, je regarde.", mot: UUID | None = None
) -> str:
    ((statut,),) = en_proprietaire(REPOND, proprietaire, rapport, mot or uuid4(), corps)
    return str(statut)


def pushs(admin: Admin, personne: UUID) -> list[tuple[Any, ...]]:
    return admin.execute(
        "select kind, dedupe_key from public.push_outbox where person_id = %s order by created_at",
        (personne,),
    ).fetchall()


def lectures(admin: Admin, proprietaire: UUID) -> list[tuple[Any, ...]]:
    return admin.execute(
        "select person_id, target_id, session_id, invitation_id from public.security_event"
        " where kind = 'signalement_lu_par_proprietaire' and person_id = %s order by id",
        (proprietaire,),
    ).fetchall()


def joint_une_image(admin: Admin, rapport: UUID) -> None:
    admin.execute(
        "insert into public.bug_report_image (report_id, content_type, received_sha256, data)"
        " values (%s, 'image/png', sha256('x'::bytea), 'png'::bytea)",
        (rapport,),
    )


# ── Les droits ──────────────────────────────────────────────────────────────


def test_seul_popote_internal_execute_les_fonctions_du_proprietaire(fabrique: Fabrique) -> None:
    roles = ["anon", "authenticated", "service_role", "popote_api", "popote_internal"]
    droits = {
        (nom, role)
        for nom, signature in FONCTIONS.items()
        for role in roles
        if fabrique.admin.execute(
            "select has_function_privilege(%s, %s::regprocedure, 'execute')", (role, signature)
        ).fetchone()
        == (True,)
    }
    assert droits == {(nom, "popote_internal") for nom in FONCTIONS}


@pytest.mark.parametrize("fonction", sorted(FONCTIONS))
def test_l_api_et_une_personne_sont_refusees_a_l_appel(
    proprietaire: UUID, sam: Personne, fonction: str
) -> None:
    appel = APPELS[fonction]
    with connecte(DSN_API) as cx, pytest.raises(errors.InsufficientPrivilege):
        cx.execute(appel, (proprietaire,))
    with connecte(DSN_API) as cx, pytest.raises(errors.InsufficientPrivilege):
        en_tant_que(cx, sam.id)
        cx.execute(appel, (proprietaire,))


@pytest.mark.parametrize("fonction", sorted(FONCTIONS))
def test_un_autre_compte_que_le_proprietaire_est_refuse(
    fabrique: Fabrique, proprietaire: UUID, sam: Personne, rapport: UUID, fonction: str
) -> None:
    appel = APPELS[fonction]
    for intrus in (sam.id, uuid4()):
        with pytest.raises(errors.InsufficientPrivilege):
            en_proprietaire(appel, intrus)
    assert lectures(fabrique.admin, sam.id) == []


def test_sans_proprietaire_designe_tout_est_refuse(fabrique: Fabrique, proprietaire: UUID) -> None:
    fabrique.admin.execute("delete from private.proprietaire")
    for appel in APPELS.values():
        with pytest.raises(errors.InsufficientPrivilege):
            en_proprietaire(appel, proprietaire)


def test_le_proprietaire_est_un_seul_compte_qui_part_avec_lui(fabrique: Fabrique, proprietaire: UUID) -> None:
    admin = fabrique.admin
    with pytest.raises(errors.UniqueViolation), admin.transaction():
        admin.execute("insert into private.proprietaire (person_id) values (%s)", (fabrique.compte(),))
    with pytest.raises(errors.CheckViolation), admin.transaction():
        admin.execute(
            "insert into private.proprietaire (singleton, person_id) values (false, %s)", (proprietaire,)
        )
    admin.execute("delete from auth.users where id = %s", (proprietaire,))
    assert nombre(admin, "select count(*) from private.proprietaire") == 0


def test_la_designation_est_inscrite_a_l_effacement(fabrique: Fabrique) -> None:
    assert (
        nombre(
            fabrique.admin,
            "select count(*) from private.efface_registre where tab = 'private.proprietaire'::regclass"
            " and col = 'person_id'",
        )
        == 1
    )


def corps_des_fonctions(admin: Admin) -> dict[str, str]:
    lignes = admin.execute(
        "select f.nom, pg_get_functiondef(f.signature::regprocedure)"
        " from jsonb_each_text(%s::jsonb) as f (nom, signature)",
        (json.dumps(FONCTIONS),),
    ).fetchall()
    return {str(nom): str(corps) for nom, corps in lignes}


def noms(corps: str) -> set[str]:
    """Les objets `public.` ou `private.` que le corps nomme, la fonction elle-même exceptée."""
    soi = re.search(r"FUNCTION (private\.[a-z_]+)\(", corps)
    return {f"{schema}.{nom}" for schema, nom in re.findall(r"\b(public|private)\.([a-z_]+)\b", corps)} - (
        {soi.group(1)} if soi else set()
    )


def test_le_proprietaire_ne_touche_que_les_signalements_le_journal_et_la_file(fabrique: Fabrique) -> None:
    nommes = {nom: noms(corps) for nom, corps in corps_des_fonctions(fabrique.admin).items()}

    assert {nom: objets - PERMIS for nom, objets in nommes.items()} == {nom: set() for nom in FONCTIONS}
    # Chaque permis sert : la lecture des corps n'est pas vide.
    assert set().union(*nommes.values()) == PERMIS


def test_le_controle_attrape_une_table_de_plus() -> None:
    assert noms("select 1 from public.bug_report r join public.household h on true") - PERMIS == {
        "public.household"
    }


# ── La liste ────────────────────────────────────────────────────────────────


def test_la_liste_montre_les_ouverts_de_tous_sans_leur_texte(
    fabrique: Fabrique, proprietaire: UUID, sam: Personne, session: UUID, rapport: UUID
) -> None:
    lea = fabrique.personne(fabrique.foyer())
    autre = uuid4()
    signale(lea.id, fabrique.session(lea.id).id, identifiant=autre, texte="Le frigo est vide.")
    clos = uuid4()
    signale(sam.id, session, identifiant=clos)
    fabrique.admin.execute("update public.bug_report set state = 'closed' where id = %s", (clos,))
    joint_une_image(fabrique.admin, rapport)
    ecrit_un_mot(fabrique.admin, rapport, sam.id, "person", "Encore.")
    ecrit_un_mot(fabrique.admin, rapport, sam.id, "owner", "Je regarde.")

    lignes = {ligne[0]: ligne for ligne in en_proprietaire(LISTE, proprietaire, False)}

    assert {rapport, autre} <= set(lignes)
    assert clos not in lignes
    (_, etat, version, ecran, _, _, _, image, mots, reponses) = lignes[rapport]
    assert (etat, version, ecran, image, mots, reponses) == ("received", 1, "cuisine/minuteur", True, 1, 1)
    assert all("minuteur n'a pas" not in str(valeur) for valeur in lignes[rapport])
    assert lectures(fabrique.admin, proprietaire) == []


def test_la_liste_complete_montre_aussi_les_clos(
    fabrique: Fabrique, proprietaire: UUID, sam: Personne, session: UUID
) -> None:
    clos = uuid4()
    signale(sam.id, session, identifiant=clos)
    fabrique.admin.execute("update public.bug_report set state = 'fixed' where id = %s", (clos,))

    assert clos in {ligne[0] for ligne in en_proprietaire(LISTE, proprietaire, True)}


# ── La lecture ──────────────────────────────────────────────────────────────


def test_lire_rend_l_envoi_ses_mots_et_son_image_et_laisse_une_trace(
    fabrique: Fabrique, proprietaire: UUID, sam: Personne, rapport: UUID
) -> None:
    joint_une_image(fabrique.admin, rapport)
    ecrit_un_mot(fabrique.admin, rapport, sam.id, "person", "Encore.")

    ((identifiant, etat, version, texte, ecran, _, refs, os, _, _, _, mots, type_, image),) = en_proprietaire(
        LIT, proprietaire, rapport
    )

    assert (identifiant, etat, version, texte, ecran, refs) == (
        rapport,
        "received",
        1,
        "Le minuteur n'a pas sonné.",
        "cuisine/minuteur",
        [],
    )
    assert os
    assert [(mot["author"], mot["body"]) for mot in mots] == [("person", "Encore.")]
    assert (type_, bytes(image)) == ("image/png", b"png")
    assert lectures(fabrique.admin, proprietaire) == [(proprietaire, rapport, None, None)]


def test_lire_un_inconnu_ne_rend_rien_et_ne_laisse_aucune_trace(
    fabrique: Fabrique, proprietaire: UUID
) -> None:
    assert en_proprietaire(LIT, proprietaire, uuid4()) == []
    assert lectures(fabrique.admin, proprietaire) == []


def test_la_trace_ne_porte_jamais_le_texte(fabrique: Fabrique, proprietaire: UUID, rapport: UUID) -> None:
    en_proprietaire(LIT, proprietaire, rapport)

    (ligne,) = fabrique.admin.execute(
        "select to_jsonb(e)::text from public.security_event e where target_id = %s", (rapport,)
    ).fetchall()
    assert "minuteur" not in str(ligne[0])


# ── Les passages ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("chemin", "pushs_attendus"),
    [
        (["seen"], []),
        (["fixed"], ["report_fixed"]),
        (["closed"], ["report_answered"]),
        (["seen", "fixed"], ["report_fixed"]),
        (["seen", "closed"], ["report_answered"]),
    ],
)
def test_chaque_passage_permis_compte_une_version_et_previent_l_auteur_a_la_cloture(
    fabrique: Fabrique,
    proprietaire: UUID,
    sam: Personne,
    session: UUID,
    rapport: UUID,
    chemin: list[str],
    pushs_attendus: list[str],
) -> None:
    enregistre(sam, session)
    version = 1
    for etat in chemin:
        statut, nouvelle = passe(proprietaire, rapport, etat, version)
        assert (statut, nouvelle) == ("done", version + 1)
        version += 1

    assert fabrique.admin.execute(
        "select state from public.bug_report where id = %s", (rapport,)
    ).fetchone() == (chemin[-1],)
    assert pushs(fabrique.admin, sam.id) == [(kind, f"signalement:{rapport}") for kind in pushs_attendus]


def test_une_version_perimee_est_refusee_sans_rien_changer(
    fabrique: Fabrique, proprietaire: UUID, rapport: UUID
) -> None:
    assert passe(proprietaire, rapport, "seen", 1) == ("done", 2)

    assert passe(proprietaire, rapport, "fixed", 1) == ("transition_refusee", 2)
    assert fabrique.admin.execute(
        "select state from public.bug_report where id = %s", (rapport,)
    ).fetchone() == ("seen",)


@pytest.mark.parametrize(("depuis", "vers"), [("fixed", "seen"), ("closed", "fixed"), ("seen", "seen")])
def test_un_passage_que_la_garde_refuse_rend_transition_refusee(
    fabrique: Fabrique,
    proprietaire: UUID,
    sam: Personne,
    session: UUID,
    rapport: UUID,
    depuis: str,
    vers: str,
) -> None:
    enregistre(sam, session)
    (statut, version) = passe(proprietaire, rapport, depuis, 1)
    assert statut == "done"

    assert passe(proprietaire, rapport, vers, version or 0) == (
        ("already_done", version) if depuis == vers else ("transition_refusee", version)
    )
    assert len(pushs(fabrique.admin, sam.id)) == (0 if depuis == "seen" else 1)


def test_rejouer_une_cloture_n_ecrit_rien_de_plus(
    fabrique: Fabrique, proprietaire: UUID, sam: Personne, session: UUID, rapport: UUID
) -> None:
    enregistre(sam, session)
    assert passe(proprietaire, rapport, "fixed", 1) == ("done", 2)

    assert passe(proprietaire, rapport, "fixed", 1) == ("already_done", 2)
    assert pushs(fabrique.admin, sam.id) == [("report_fixed", f"signalement:{rapport}")]


def test_passer_un_inconnu_rend_signalement_introuvable(proprietaire: UUID) -> None:
    assert passe(proprietaire, uuid4(), "seen", 1) == ("signalement_introuvable", None)


@pytest.mark.parametrize(("etat", "version"), [("received", 1), ("ouvert", 1), (None, 1), ("seen", None)])
def test_un_passage_sans_etat_cible_ou_sans_version_est_refuse(
    proprietaire: UUID, rapport: UUID, etat: str | None, version: int | None
) -> None:
    with pytest.raises(errors.InvalidParameterValue):
        en_proprietaire(PASSE, proprietaire, rapport, etat, version)


@pytest.mark.parametrize("etat", ["fixed", "closed"])
def test_la_cloture_efface_l_image_dans_la_meme_transaction(
    fabrique: Fabrique, proprietaire: UUID, rapport: UUID, etat: str
) -> None:
    joint_une_image(fabrique.admin, rapport)

    assert passe(proprietaire, rapport, etat, 1) == ("done", 2)
    assert (
        nombre(fabrique.admin, "select count(*) from public.bug_report_image where report_id = %s", rapport)
        == 0
    )


# ── Les réponses ────────────────────────────────────────────────────────────


def test_une_reponse_est_un_mot_du_proprietaire_nettoye(
    fabrique: Fabrique, proprietaire: UUID, rapport: UUID
) -> None:
    mot = uuid4()

    assert repond(proprietaire, rapport, "\x1b[2JC'est réparé\u202e.", mot) == "done"

    assert fabrique.admin.execute(
        "select author, body from public.bug_report_message where id = %s", (mot,)
    ).fetchone() == ("owner", "C'est réparé.")


def test_rejouer_une_reponse_n_ecrit_rien_de_plus(
    fabrique: Fabrique, proprietaire: UUID, rapport: UUID
) -> None:
    mot = uuid4()
    assert repond(proprietaire, rapport, "Vu.", mot) == "done"

    assert repond(proprietaire, rapport, "\x1b[1mVu.", mot) == "already_done"
    assert repond(proprietaire, rapport, "Autre chose.", mot) == "identifiant_deja_utilise"
    assert (
        nombre(fabrique.admin, "select count(*) from public.bug_report_message where report_id = %s", rapport)
        == 1
    )


def test_l_identifiant_d_un_mot_de_la_personne_est_refuse(
    fabrique: Fabrique, proprietaire: UUID, sam: Personne, rapport: UUID
) -> None:
    mot = uuid4()
    assert ajoute(sam.id, rapport, "Vu.", mot) == "done"

    assert repond(proprietaire, rapport, "Vu.", mot) == "identifiant_deja_utilise"


def test_on_ne_repond_ni_a_un_inconnu_ni_a_un_clos(
    fabrique: Fabrique, proprietaire: UUID, rapport: UUID
) -> None:
    assert repond(proprietaire, uuid4()) == "signalement_introuvable"
    assert passe(proprietaire, rapport, "closed", 1) == ("done", 2)

    assert repond(proprietaire, rapport) == "signalement_clos"


def test_vingt_reponses_au_plus_et_elles_ne_comptent_pas_pour_la_personne(
    fabrique: Fabrique, proprietaire: UUID, sam: Personne, rapport: UUID
) -> None:
    for _ in range(20):
        ecrit_un_mot(fabrique.admin, rapport, sam.id, "owner", "Encore un mot.")

    assert repond(proprietaire, rapport) == "trop_de_mots"
    assert ajoute(sam.id, rapport) == "done"


@pytest.mark.parametrize("corps", ["", "\x1b[2J\u200b", "x" * 1001])
def test_une_reponse_hors_bornes_apres_nettoyage_est_refusee(
    proprietaire: UUID, rapport: UUID, corps: str
) -> None:
    with pytest.raises(errors.CheckViolation):
        repond(proprietaire, rapport, corps)


async def test_une_reponse_attend_le_passage_qui_clot_le_signalement(
    fabrique: Fabrique, proprietaire: UUID, rapport: UUID
) -> None:
    def clot(a: Admin) -> None:
        a.execute("update public.bug_report set state = 'closed' where id = %s", (rapport,))

    async def reponse() -> str:
        return await asyncio.to_thread(repond, proprietaire, rapport)

    assert (
        await course(fabrique.admin, clot, reponse, "owner_repond", dsn_de_a=DSN_ADMIN) == "signalement_clos"
    )
    assert (
        nombre(fabrique.admin, "select count(*) from public.bug_report_message where report_id = %s", rapport)
        == 0
    )


# ── Les scripts, de bout en bout ────────────────────────────────────────────


def test_le_script_lit_ferme_et_se_rejoue_sans_rien_ecrire_de_plus(
    fabrique: Fabrique,
    proprietaire: UUID,
    sam: Personne,
    session: UUID,
    rapport: UUID,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    enregistre(sam, session)
    joint_une_image(fabrique.admin, rapport)
    env = {script.VARIABLE_DSN: DSN_INTERNAL, script.VARIABLE_PROPRIETAIRE: str(proprietaire)}

    assert script.main(["liste"], env) == 0
    assert f"{rapport}  received  v1" in capsys.readouterr().out
    assert script.main(["lit", str(rapport), "--dossier", str(tmp_path)], env) == 0
    assert "| Le minuteur n'a pas sonné." in capsys.readouterr().out
    assert (tmp_path / f"signalement-{rapport}.png").read_bytes() == b"png"
    assert lectures(fabrique.admin, proprietaire) == [(proprietaire, rapport, None, None)]

    fermeture = ["ferme", str(rapport), "--version", "1", "--mot", "Réparé dans la prochaine version."]
    assert script.main(fermeture, env) == 0
    assert script.main(fermeture, env) == 0
    assert "Déjà" in capsys.readouterr().out
    assert fabrique.admin.execute(
        "select r.state, r.version, count(m.id) from public.bug_report r"
        " left join public.bug_report_message m on m.report_id = r.id and m.author = 'owner'"
        " where r.id = %s group by r.id",
        (rapport,),
    ).fetchone() == ("closed", 2, 1)
    assert pushs(fabrique.admin, sam.id) == [("report_answered", f"signalement:{rapport}")]


def test_le_script_refuse_un_autre_compte_que_le_proprietaire(
    proprietaire: UUID, sam: Personne, capsys: pytest.CaptureFixture[str]
) -> None:
    env = {script.VARIABLE_DSN: DSN_INTERNAL, script.VARIABLE_PROPRIETAIRE: str(sam.id)}
    assert script.main(["liste"], env) == 1
    assert "pas le propriétaire désigné" in capsys.readouterr().err


def test_designer_remplace_le_proprietaire_et_refuse_un_compte_inconnu(
    fabrique: Fabrique, proprietaire: UUID
) -> None:
    autre = fabrique.compte()
    env = {designe.VARIABLE_DSN: DSN_ADMIN}

    assert designe.main([str(autre)], env) == 0
    assert designe.main([str(uuid4())], env) == 1
    assert fabrique.admin.execute("select person_id from private.proprietaire").fetchall() == [(autre,)]
