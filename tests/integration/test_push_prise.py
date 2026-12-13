"""La prise, le classement et la purge de la file d'envoi push (0191), comme `popote_api` les appelle."""

import json
from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from _connexions import ADMIN_LOCAL, DSN_API, connecte
from _fabrique import Fabrique, Personne
from psycopg import errors

pytestmark = [pytest.mark.integration, pytest.mark.serie("prend et purge les pushs de toute la base")]

LOT = "Z" * 87
AUTH = "A" * 22
ROLES = ("anon", "authenticated", "service_role", "popote_api", "popote_internal")
COLONNES_DE_LA_PRISE = (
    "id", "kind", "subscription_id", "person_id", "attempts", "endpoint", "p256dh", "auth", "reglages",
    "ttl_restant_s",
)  # fmt: skip


def comme_api(texte: str, *parametres: Any) -> list[tuple[Any, ...]]:
    with connecte(DSN_API) as cx:
        lignes = cx.execute(texte, parametres).fetchall()
        cx.commit()
    return lignes


def prend(limite: int = 50) -> list[dict[str, Any]]:
    with connecte(DSN_API) as cx:
        curseur = cx.execute("select * from public.prend_les_pushs(%s)", (limite,))
        noms = [colonne.name for colonne in curseur.description or []]
        lignes = [dict(zip(noms, ligne, strict=True)) for ligne in curseur.fetchall()]
        cx.commit()
    return lignes


def essai_courant(identifiant: UUID) -> int:
    """Le numéro d'essai que `prend_les_pushs` a rendu pour cette ligne (celui que le travailleur garde)."""
    with connecte(ADMIN_LOCAL) as cx:
        ligne = cx.execute("select attempts from public.push_outbox where id = %s", (identifiant,)).fetchone()
    return int(ligne[0]) if ligne else 1


def classe(
    identifiant: UUID,
    etat: str,
    statut: int | None = None,
    attente: int | None = None,
    essai: int | None = None,
) -> str:
    return str(
        comme_api(
            "select public.classe_le_push(%s, %s::smallint, %s, %s, %s)",
            identifiant,
            essai_courant(identifiant) if essai is None else essai,
            etat,
            statut,
            attente,
        )[0][0]
    )


def abonne(fabrique: Fabrique, personne: Personne) -> UUID:
    session = fabrique.session(personne.id)
    with connecte(DSN_API) as cx:
        cx.execute("set local role authenticated")
        cx.execute(
            "select set_config('request.jwt.claims', %s, true)",
            (json.dumps({"sub": str(personne.id), "role": "authenticated"}),),
        )
        ligne = cx.execute(
            "select id from public.enregistre_mon_abonnement_push(%s, %s, %s, %s)",
            (f"https://push.example.test/send/{uuid4().hex}", LOT, AUTH, session.id),
        ).fetchone()
        cx.commit()
    assert ligne is not None
    return UUID(str(ligne[0]))


def met_en_file(fabrique: Fabrique, personne: Personne, kind: str = "test", ttl: int = 300) -> UUID:
    ligne = fabrique.admin.execute(
        "select private.met_en_file_push(%s, %s, null, now(), %s, null)", (kind, personne.id, ttl)
    ).fetchone()
    assert ligne == (1,)
    cree = fabrique.admin.execute(
        "select id from public.push_outbox where person_id = %s and kind = %s"
        " order by created_at desc, id limit 1",
        (personne.id, kind),
    ).fetchone()
    assert cree is not None
    return UUID(str(cree[0]))


def regle(fabrique: Fabrique, identifiant: UUID, **colonnes: str) -> None:
    """Pose des colonnes (SQL brut, écrit par le test) sur une ligne de la file."""
    affectations = ", ".join(f"{nom} = {valeur}" for nom, valeur in colonnes.items())
    fabrique.admin.execute(f"update public.push_outbox set {affectations} where id = %s", (identifiant,))  # noqa: S608


def etat(fabrique: Fabrique, identifiant: UUID) -> dict[str, Any]:
    curseur = fabrique.admin.execute(
        "select state, attempts, next_attempt_at, claimed_until, deadline_at, send_at, sent_at, ended_at,"
        " provider_status, next_attempt_at - now() as attente, claimed_until - now() as prise,"
        " deadline_at - now() as vie from public.push_outbox where id = %s",
        (identifiant,),
    )
    noms = [colonne.name for colonne in curseur.description or []]
    ligne = curseur.fetchone()
    assert ligne is not None
    return dict(zip(noms, ligne, strict=True))


def fait_echoir_la_session(fabrique: Fabrique, abonnement: UUID) -> None:
    fabrique.admin.execute(
        "update public.login_session set created_at = now() - interval '2 days',"
        " expires_at = now() - interval '1 minute'"
        " where id = (select session_id from public.push_subscription where id = %s)",
        (abonnement,),
    )


@pytest.fixture
def sam(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


@pytest.fixture
def lea(fabrique: Fabrique) -> Personne:
    return fabrique.personne(fabrique.foyer())


def mes_lignes(rendues: list[dict[str, Any]], *identifiants: UUID) -> list[dict[str, Any]]:
    return [ligne for ligne in rendues if ligne["id"] in identifiants]


class TestPrise:
    def test_elle_rend_les_lignes_echues_avec_l_adresse_et_les_cles(
        self, fabrique: Fabrique, sam: Personne
    ) -> None:
        abonnement = abonne(fabrique, sam)
        ligne = met_en_file(fabrique, sam)
        rendue = mes_lignes(prend(), ligne)
        assert len(rendue) == 1
        assert set(rendue[0]) == set(COLONNES_DE_LA_PRISE)
        assert rendue[0]["subscription_id"] == abonnement and rendue[0]["person_id"] == sam.id
        assert rendue[0]["endpoint"].startswith("https://push.example.test/send/")
        assert (rendue[0]["p256dh"], rendue[0]["auth"], rendue[0]["attempts"]) == (LOT, AUTH, 1)

    def test_elle_passe_la_ligne_a_sending_avec_deux_minutes_pour_repondre(
        self, fabrique: Fabrique, sam: Personne
    ) -> None:
        abonne(fabrique, sam)
        ligne = met_en_file(fabrique, sam)
        prend()
        pris = etat(fabrique, ligne)
        assert (pris["state"], pris["attempts"]) == ("sending", 1)
        assert timedelta(seconds=118) < pris["prise"] <= timedelta(minutes=2)

    def test_une_ligne_future_n_est_pas_rendue(self, fabrique: Fabrique, sam: Personne) -> None:
        abonne(fabrique, sam)
        ligne = met_en_file(fabrique, sam)
        regle(fabrique, ligne, next_attempt_at="now() + interval '1 hour'")
        assert mes_lignes(prend(), ligne) == []
        assert etat(fabrique, ligne)["state"] == "queued"

    def test_une_ligne_deja_prise_n_est_pas_rendue_deux_fois(self, fabrique: Fabrique, sam: Personne) -> None:
        abonne(fabrique, sam)
        ligne = met_en_file(fabrique, sam)
        assert len(mes_lignes(prend(), ligne)) == 1
        assert mes_lignes(prend(), ligne) == []

    def test_deux_travailleurs_ne_prennent_jamais_la_meme_ligne(
        self, fabrique: Fabrique, sam: Personne
    ) -> None:
        abonne(fabrique, sam)
        voulues = {met_en_file(fabrique, sam, kind=f"lot{n:02d}") for n in range(20)}
        with connecte(DSN_API) as a, connecte(DSN_API) as b:
            premiere = a.execute("select id from public.prend_les_pushs(12)").fetchall()
            seconde = b.execute(
                "select id from public.prend_les_pushs(12)"
            ).fetchall()  # la première n'a pas validé
            a.commit()
            b.commit()
        ids_a, ids_b = {ligne[0] for ligne in premiere}, {ligne[0] for ligne in seconde}
        assert not ids_a & ids_b
        assert voulues <= ids_a | ids_b

    def test_la_limite_borne_la_prise_et_une_valeur_absurde_est_refusee(
        self, fabrique: Fabrique, sam: Personne
    ) -> None:
        abonne(fabrique, sam)
        for n in range(3):
            met_en_file(fabrique, sam, kind=f"lim{n}x")
        assert len([ligne for ligne in prend(2) if ligne["person_id"] == sam.id]) == 2
        for limite in (0, 501, None):
            with pytest.raises(errors.InvalidParameterValue):
                comme_api("select * from public.prend_les_pushs(%s)", limite)

    def test_une_echeance_passee_est_abandonnee_avant_d_etre_rendue(
        self, fabrique: Fabrique, sam: Personne
    ) -> None:
        abonne(fabrique, sam)
        ligne = met_en_file(fabrique, sam)
        regle(
            fabrique,
            ligne,
            send_at="now() - interval '2 hours'",
            next_attempt_at="now() - interval '1 hour'",
            deadline_at="now() - interval '1 minute'",
        )
        assert mes_lignes(prend(), ligne) == []
        abandonnee = etat(fabrique, ligne)
        assert abandonnee["state"] == "abandoned" and abandonnee["ended_at"] is not None

    def test_une_prise_expiree_est_reprise_et_une_prise_en_cours_ne_l_est_pas(
        self, fabrique: Fabrique, sam: Personne
    ) -> None:
        abonne(fabrique, sam)
        ligne = met_en_file(fabrique, sam)
        prend()
        assert mes_lignes(prend(), ligne) == []
        regle(fabrique, ligne, claimed_until="now() - interval '1 second'")
        reprise = mes_lignes(prend(), ligne)
        assert len(reprise) == 1 and reprise[0]["attempts"] == 2

    def test_une_ligne_prise_douze_fois_est_abandonnee_sans_etre_rendue(
        self, fabrique: Fabrique, sam: Personne
    ) -> None:
        abonne(fabrique, sam)
        ligne = met_en_file(fabrique, sam)
        regle(fabrique, ligne, attempts="12")
        assert mes_lignes(prend(), ligne) == []
        assert etat(fabrique, ligne)["state"] == "abandoned"

    def test_une_session_echue_ecarte_la_ligne(self, fabrique: Fabrique, sam: Personne) -> None:
        abonnement = abonne(fabrique, sam)
        ligne = met_en_file(fabrique, sam)
        fait_echoir_la_session(fabrique, abonnement)
        assert mes_lignes(prend(), ligne) == []
        ecartee = etat(fabrique, ligne)
        assert ecartee["state"] == "dropped" and ecartee["ended_at"] is not None

    def test_les_reglages_de_la_personne_accompagnent_la_ligne(
        self, fabrique: Fabrique, sam: Personne, lea: Personne
    ) -> None:
        abonne(fabrique, sam), abonne(fabrique, lea)
        fabrique.admin.execute(
            "insert into public.push_setting (person_id, world, enabled)"
            " values (%s, 'budget', false), (%s, 'frigo', true)",
            (sam.id, sam.id),
        )
        celle_de_sam, celle_de_lea = met_en_file(fabrique, sam), met_en_file(fabrique, lea)
        rendues = prend()
        assert mes_lignes(rendues, celle_de_sam)[0]["reglages"] == {"budget": False, "frigo": True}
        assert mes_lignes(rendues, celle_de_lea)[0]["reglages"] == {}

    def test_le_temps_restant_est_celui_de_l_echeance_arrondi_a_la_seconde_au_dessus(
        self, fabrique: Fabrique, sam: Personne
    ) -> None:
        abonne(fabrique, sam)
        ligne = met_en_file(fabrique, sam, ttl=1000)
        premier = mes_lignes(prend(), ligne)[0]["ttl_restant_s"]
        assert 990 <= premier <= 1000
        regle(
            fabrique,
            ligne,
            claimed_until="now() - interval '1 second'",
            deadline_at="now() + interval '5 seconds'",
        )
        regle(fabrique, ligne, send_at="now() - interval '1 hour'")
        assert 1 <= mes_lignes(prend(), ligne)[0]["ttl_restant_s"] <= 5
        regle(
            fabrique,
            ligne,
            claimed_until="now() - interval '1 second'",
            deadline_at="now() + interval '100 seconds'",
        )
        assert 95 <= mes_lignes(prend(), ligne)[0]["ttl_restant_s"] <= 100


class TestClassement:
    def prise(self, fabrique: Fabrique, personne: Personne) -> UUID:
        ligne = met_en_file(fabrique, personne)
        prend()
        return ligne

    def test_sent_termine_la_ligne_et_garde_le_statut(self, fabrique: Fabrique, sam: Personne) -> None:
        abonne(fabrique, sam)
        ligne = self.prise(fabrique, sam)
        assert classe(ligne, "sent", 201) == "sent"
        fini = etat(fabrique, ligne)
        assert (fini["state"], fini["provider_status"]) == ("sent", 201)
        assert fini["sent_at"] is not None and fini["ended_at"] is not None and fini["claimed_until"] is None

    @pytest.mark.parametrize(
        ("essai", "delai"), [(1, 60), (2, 300), (3, 1800), (4, 7200), (5, 7200), (9, 7200)]
    )
    def test_un_retry_attend_60_300_1800_7200_secondes_selon_l_essai(
        self, fabrique: Fabrique, sam: Personne, essai: int, delai: int
    ) -> None:
        abonne(fabrique, sam)
        ligne = met_en_file(fabrique, sam, ttl=86400)
        regle(
            fabrique,
            ligne,
            state="'sending'",
            attempts=str(essai),
            claimed_until="now() + interval '1 minute'",
        )
        assert classe(ligne, "retry", 503) == "queued"
        suite = etat(fabrique, ligne)
        assert (
            suite["state"] == "queued" and suite["claimed_until"] is None and suite["provider_status"] == 503
        )
        assert timedelta(seconds=delai - 3) < suite["attente"] <= timedelta(seconds=delai)

    def test_le_delai_du_service_allonge_jamais_ne_raccourcit_et_plafonne_a_un_jour(
        self, fabrique: Fabrique, sam: Personne
    ) -> None:
        abonne(fabrique, sam)
        cas = [(900, 900), (10, 60), (None, 60), (-5, 60), (999999, 86400)]
        for rang, (demande, attendu) in enumerate(cas):
            ligne = met_en_file(fabrique, sam, kind=f"att{rang:02d}", ttl=86400)
            regle(
                fabrique,
                ligne,
                state="'sending'",
                attempts="1",
                claimed_until="now() + interval '1 minute'",
                deadline_at="now() + interval '3 days'",
            )
            assert classe(ligne, "retry", None, demande) == "queued"
            assert (
                timedelta(seconds=attendu - 3)
                < etat(fabrique, ligne)["attente"]
                <= timedelta(seconds=attendu)
            )

    def test_un_retry_qui_depasse_l_echeance_abandonne(self, fabrique: Fabrique, sam: Personne) -> None:
        abonne(fabrique, sam)
        ligne = met_en_file(fabrique, sam, ttl=300)
        regle(fabrique, ligne, state="'sending'", attempts="2", claimed_until="now() + interval '1 minute'")
        assert classe(ligne, "retry") == "abandoned"  # 300 s de délai, 300 s de vie : il ne reste rien après
        assert etat(fabrique, ligne)["ended_at"] is not None
        ligne = met_en_file(fabrique, sam, kind="court", ttl=300)
        regle(fabrique, ligne, state="'sending'", attempts="1", claimed_until="now() + interval '1 minute'")
        assert classe(ligne, "retry", None, 3600) == "abandoned"

    @pytest.mark.parametrize("terminal", ["abandoned", "dropped"])
    def test_abandoned_et_dropped_sont_terminaux(
        self, fabrique: Fabrique, sam: Personne, terminal: str
    ) -> None:
        abonne(fabrique, sam)
        ligne = self.prise(fabrique, sam)
        assert classe(ligne, terminal, 410) == terminal
        fini = etat(fabrique, ligne)
        assert (fini["state"], fini["provider_status"]) == (terminal, 410) and fini["ended_at"] is not None

    @pytest.mark.parametrize("inconnu", ["envoye", "", "queued", "sending", None])
    def test_un_etat_inconnu_est_une_erreur(
        self, fabrique: Fabrique, sam: Personne, inconnu: str | None
    ) -> None:
        abonne(fabrique, sam)
        ligne = self.prise(fabrique, sam)
        with pytest.raises(errors.InvalidParameterValue):
            classe(ligne, inconnu)  # type: ignore[arg-type]
        assert etat(fabrique, ligne)["state"] == "sending"

    def test_une_ligne_disparue_est_inconnue(self) -> None:
        assert classe(uuid4(), "sent") == "inconnue"

    def test_une_ligne_deja_classee_ne_change_plus(self, fabrique: Fabrique, sam: Personne) -> None:
        abonne(fabrique, sam)
        ligne = self.prise(fabrique, sam)
        classe(ligne, "sent", 201)
        assert classe(ligne, "abandoned", 500) == "sent"
        assert (etat(fabrique, ligne)["state"], etat(fabrique, ligne)["provider_status"]) == ("sent", 201)


class TestPriseObsolete:
    """Le classement d'une prise qu'une autre a reprise depuis ne touche rien."""

    def reprise(self, fabrique: Fabrique, sam: Personne) -> UUID:
        abonne(fabrique, sam)
        ligne = met_en_file(fabrique, sam)
        prend()
        regle(fabrique, ligne, claimed_until="now() - interval '1 second'")
        assert len(mes_lignes(prend(), ligne)) == 1
        assert essai_courant(ligne) == 2
        return ligne

    def test_classer_avec_l_ancien_essai_est_perime(self, fabrique: Fabrique, sam: Personne) -> None:
        ligne = self.reprise(fabrique, sam)
        assert classe(ligne, "sent", 201, essai=1) == "perimee"
        assert etat(fabrique, ligne)["state"] == "sending"
        assert classe(ligne, "sent", 201, essai=2) == "sent"

    def test_rendre_ou_differer_avec_l_ancien_essai_ne_fait_rien(
        self, fabrique: Fabrique, sam: Personne
    ) -> None:
        ligne = self.reprise(fabrique, sam)
        assert comme_api("select public.rend_le_push(%s, 1::smallint)", ligne) == [(False,)]
        assert comme_api(
            "select public.differe_le_push(%s, 1::smallint, now() + interval '1 hour')", ligne
        ) == [(False,)]
        assert (etat(fabrique, ligne)["state"], etat(fabrique, ligne)["attempts"]) == ("sending", 2)


class TestRendreEtDifferer:
    def test_rendre_une_ligne_rend_l_essai_consomme(self, fabrique: Fabrique, sam: Personne) -> None:
        abonne(fabrique, sam)
        ligne = met_en_file(fabrique, sam)
        prend()
        assert comme_api("select public.rend_le_push(%s, 1::smallint)", ligne) == [(True,)]
        rendue = etat(fabrique, ligne)
        assert (rendue["state"], rendue["attempts"], rendue["claimed_until"]) == ("queued", 0, None)
        assert len(mes_lignes(prend(), ligne)) == 1
        assert comme_api("select public.rend_le_push(%s, 1::smallint)", uuid4()) == [(False,)]

    def test_rendre_une_ligne_non_prise_ne_fait_rien(self, fabrique: Fabrique, sam: Personne) -> None:
        abonne(fabrique, sam)
        ligne = met_en_file(fabrique, sam)
        assert comme_api("select public.rend_le_push(%s, 0::smallint)", ligne) == [(False,)]
        assert etat(fabrique, ligne)["attempts"] == 0

    def test_differer_decale_l_envoi_et_l_echeance_du_meme_temps(
        self, fabrique: Fabrique, sam: Personne
    ) -> None:
        abonne(fabrique, sam)
        ligne = met_en_file(fabrique, sam, ttl=600)
        prend()
        avant = etat(fabrique, ligne)
        assert comme_api(
            "select public.differe_le_push(%s, 1::smallint, now() + interval '8 hours')", ligne
        ) == [(True,)]
        apres = etat(fabrique, ligne)
        assert (apres["state"], apres["attempts"]) == ("queued", 0)
        assert apres["send_at"] == apres["next_attempt_at"]
        assert (
            apres["deadline_at"] - apres["send_at"]
            == avant["deadline_at"] - avant["send_at"]
            == timedelta(seconds=600)
        )
        assert timedelta(hours=7, minutes=59) < apres["attente"] <= timedelta(hours=8)
        assert mes_lignes(prend(), ligne) == []

    @pytest.mark.parametrize(
        "instant", ["now() - interval '1 minute'", "now()", "now() + interval '8 days'", "null"]
    )
    def test_differer_refuse_un_instant_passe_ou_trop_lointain(
        self, fabrique: Fabrique, sam: Personne, instant: str
    ) -> None:
        abonne(fabrique, sam)
        ligne = met_en_file(fabrique, sam)
        prend()
        with pytest.raises(errors.InvalidParameterValue):
            comme_api(f"select public.differe_le_push(%s, 1::smallint, {instant})", ligne)
        assert etat(fabrique, ligne)["state"] == "sending"

    def test_differer_ne_garde_pas_une_ligne_en_vie_sans_fin(self, fabrique: Fabrique, sam: Personne) -> None:
        abonne(fabrique, sam)
        ligne = met_en_file(fabrique, sam)
        prend()
        regle(fabrique, ligne, created_at="now() - interval '2 days'")
        assert comme_api(
            "select public.differe_le_push(%s, 1::smallint, now() + interval '4 days')", ligne
        ) == [(True,)]
        assert etat(fabrique, ligne)["state"] == "queued"
        regle(fabrique, ligne, state="'sending'", attempts="1", claimed_until="now() + interval '1 minute'")
        assert comme_api(
            "select public.differe_le_push(%s, 1::smallint, now() + interval '6 days')", ligne
        ) == [(False,)]
        assert etat(fabrique, ligne)["state"] == "sending"

    def test_differer_une_ligne_echue_ne_fait_rien(self, fabrique: Fabrique, sam: Personne) -> None:
        abonne(fabrique, sam)
        ligne = met_en_file(fabrique, sam)
        prend()
        regle(fabrique, ligne, deadline_at="now() - interval '1 second'", send_at="now() - interval '1 hour'")
        assert comme_api(
            "select public.differe_le_push(%s, 1::smallint, now() + interval '1 hour')", ligne
        ) == [(False,)]

    def test_differer_une_ligne_non_prise_ne_fait_rien(self, fabrique: Fabrique, sam: Personne) -> None:
        abonne(fabrique, sam)
        ligne = met_en_file(fabrique, sam)
        assert comme_api(
            "select public.differe_le_push(%s, 0::smallint, now() + interval '1 hour')", ligne
        ) == [(False,)]


class TestEtatTerminal:
    def test_une_ligne_terminee_a_une_fin_et_une_ligne_vivante_n_en_a_pas(
        self, fabrique: Fabrique, sam: Personne
    ) -> None:
        abonne(fabrique, sam)
        ligne = met_en_file(fabrique, sam)
        with pytest.raises(errors.CheckViolation):
            regle(fabrique, ligne, state="'sent'")
        regle(fabrique, ligne, state="'sent'", ended_at="now()")
        with pytest.raises(errors.CheckViolation):
            regle(fabrique, ligne, state="'queued'")


class TestAbonnementRefuse:
    def test_effacer_l_abonnement_emporte_ses_lignes(self, fabrique: Fabrique, sam: Personne) -> None:
        a, b = abonne(fabrique, sam), abonne(fabrique, sam)
        fabrique.admin.execute(
            "select private.met_en_file_push('deux', %s, null, now(), 300, null)", (sam.id,)
        )
        assert comme_api("select public.efface_l_abonnement_push(%s)", a) == [(True,)]
        assert comme_api("select public.efface_l_abonnement_push(%s)", a) == [(False,)]
        restantes = fabrique.admin.execute(
            "select subscription_id from public.push_outbox where person_id = %s", (sam.id,)
        ).fetchall()
        assert {r[0] for r in restantes} == {b}


class TestEtatDeLaFile:
    def test_les_comptes_d_une_file_en_retard(self, fabrique: Fabrique, sam: Personne) -> None:
        abonne(fabrique, sam)
        avant = comme_api("select * from public.push_en_retard()")[0]
        _echue, vieille, future, prise_perdue = (
            met_en_file(fabrique, sam, kind=k) for k in ("echue", "vieille", "future", "perdue")
        )
        regle(
            fabrique,
            vieille,
            next_attempt_at="now() - interval '6 minutes'",
            send_at="now() - interval '1 hour'",
        )
        regle(fabrique, future, next_attempt_at="now() + interval '1 hour'")
        regle(fabrique, prise_perdue, state="'sending'", claimed_until="now() - interval '10 minutes'")
        for kind, terminal in (("abandon", "abandoned"), ("ecarte", "dropped")):
            ligne = met_en_file(fabrique, sam, kind=kind)
            regle(fabrique, ligne, state=f"'{terminal}'", ended_at="now() - interval '1 hour'")
        vieux = met_en_file(fabrique, sam, kind="ancien")
        regle(fabrique, vieux, state="'abandoned'", ended_at="now() - interval '25 hours'")
        apres = comme_api("select * from public.push_en_retard()")[0]
        assert [a - b for a, b in zip(apres, avant, strict=True)] == [3, 2, 1, 1]


class TestPurge:
    def purge(self) -> int:
        return int(comme_api_admin("select private.purge_push_outbox()")[0][0])

    def test_elle_garde_ce_qui_doit_l_etre_et_efface_le_reste(
        self, fabrique: Fabrique, sam: Personne
    ) -> None:
        abonne(fabrique, sam)
        lignes = {
            kind: met_en_file(fabrique, sam, kind=kind)
            for kind in ("envoye", "recent", "abandon", "tenu", "attente")
        }
        regle(
            fabrique,
            lignes["envoye"],
            state="'sent'",
            sent_at="now() - interval '4 days'",
            ended_at="now() - interval '4 days'",
        )
        regle(
            fabrique,
            lignes["recent"],
            state="'sent'",
            sent_at="now() - interval '2 days'",
            ended_at="now() - interval '2 days'",
        )
        regle(fabrique, lignes["abandon"], state="'abandoned'", ended_at="now() - interval '31 days'")
        regle(fabrique, lignes["tenu"], state="'dropped'", ended_at="now() - interval '29 days'")
        regle(fabrique, lignes["attente"], created_at="now() - interval '60 days'")
        assert self.purge() == 2
        restantes = {
            r[0]
            for r in fabrique.admin.execute(
                "select id from public.push_outbox where person_id = %s", (sam.id,)
            ).fetchall()
        }
        assert restantes == {lignes["recent"], lignes["tenu"], lignes["attente"]}

    def test_elle_efface_les_essais_de_plus_d_un_jour_et_rien_d_autre(
        self, fabrique: Fabrique, sam: Personne
    ) -> None:
        fabrique.admin.execute(
            "insert into public.push_essai (person_id, essaye_le) values (%s, now() - interval '25 hours'),"
            " (%s, now() - interval '23 hours')",
            (sam.id, sam.id),
        )
        self.purge()
        assert fabrique.admin.execute(
            "select count(*) from public.push_essai where person_id = %s", (sam.id,)
        ).fetchone() == (1,)

    def test_elle_efface_l_abonnement_d_une_session_echue_et_garde_celui_d_une_session_presque_echue(
        self, fabrique: Fabrique, sam: Personne
    ) -> None:
        echue = fabrique.session(sam.id, echeance_dans=timedelta(seconds=-1))
        presque = fabrique.session(sam.id, echeance_dans=timedelta(hours=1), absolue_dans=timedelta(hours=1))
        absolue = fabrique.session(
            sam.id,
            vue_il_y_a=timedelta(days=2),
            echeance_dans=timedelta(seconds=-1),
            absolue_dans=timedelta(seconds=-1),
        )
        ids = {}
        for nom, session in (("echue", echue), ("presque", presque), ("absolue", absolue)):
            ligne = fabrique.admin.execute(
                "insert into public.push_subscription"
                " (person_id, session_id, endpoint, endpoint_sha256, p256dh, auth)"
                " values (%s, %s, %s, sha256(%s::bytea), %s, %s) returning id",
                (
                    sam.id,
                    session.id,
                    f"https://push.example.test/send/{nom}{uuid4().hex}",
                    nom.encode(),
                    LOT,
                    AUTH,
                ),
            ).fetchone()
            assert ligne is not None
            ids[nom] = ligne[0]
        self.purge()
        restants = {
            r[0]
            for r in fabrique.admin.execute(
                "select id from public.push_subscription where person_id = %s", (sam.id,)
            ).fetchall()
        }
        assert restants == {ids["presque"]}


def comme_api_admin(texte: str, *parametres: Any) -> list[tuple[Any, ...]]:
    """La purge est `private` : elle se lance en administrateur, comme `pg_cron`."""
    from _connexions import ADMIN_LOCAL

    with connecte(ADMIN_LOCAL) as cx:
        lignes = cx.execute(texte, parametres).fetchall()
        cx.commit()
    return lignes


class TestSurface:
    def test_les_droits_d_execution(self, fabrique: Fabrique) -> None:
        attendu = {
            "public.prend_les_pushs(integer)": {"popote_api"},
            "public.classe_le_push(uuid, smallint, text, smallint, integer)": {"popote_api"},
            "public.rend_le_push(uuid, smallint)": {"popote_api"},
            "public.differe_le_push(uuid, smallint, timestamptz)": {"popote_api"},
            "public.efface_l_abonnement_push(uuid)": {"popote_api"},
            "public.push_en_retard()": {"popote_api"},
            "private.purge_push_outbox()": set(),
        }
        obtenu = {
            fonction: {
                role
                for role in ROLES
                if fabrique.admin.execute(
                    "select has_function_privilege(%s, %s, 'execute')", (role, fonction)
                ).fetchone()
                == (True,)
            }
            for fonction in attendu
        }
        assert obtenu == attendu
