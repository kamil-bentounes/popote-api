"""La passe d'envoi : une fausse file en mémoire, un faux service local, jamais le réseau ni la base."""

import asyncio
import base64
import dataclasses
import json
import logging
import time
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import psycopg
import pytest
from _abonne import Abonne
from _vapid import paire_vapid
from faux_service_push import FauxService
from py_vapid import Vapid02

from popote_api.infra.push_file import EtatVoulu, LigneDue
from popote_api.push import passe
from popote_api.push.envoi import nouveau_client
from popote_api.push.passe import Bilan, Expediteur, vide_la_file
from popote_api.push.types import DEFINITIONS, MONDE_ACTIF_PAR_DEFAUT, Monde, TypeDePush

SUJET = "mailto:essai@notre-popote.test"
ORIGINE = "https://notre-popote.fr"
# Midi à Paris, hors des heures calmes.
MIDI = datetime(2026, 11, 16, 11, 0, tzinfo=UTC)
# 23 h à Paris, dans les heures calmes.
NUIT = datetime(2026, 11, 16, 22, 0, tzinfo=UTC)
# La borne externe d'une passe : le budget, plus une marge pour l'ordonnancement.
MARGE_S = 1.5


@dataclass
class FausseFile:
    """La file telle que la passe la voit, réglable : lenteurs, refus de report, panne de la base."""

    lignes: list[LigneDue]
    prend_dort_s: float = 0.0
    differe_dort_s: float = 0.0
    differe_accepte: bool = True
    # Une durée par appel de `rend`, dans l'ordre ; au-delà, aucune attente.
    rend_dort_s: list[float] = field(default_factory=list)
    classe_leve: Exception | None = None
    # La condition de chaque ligne à l'envoi ; une ligne absente n'a pas à être interrogée.
    conditions: dict[UUID, bool] = field(default_factory=dict)
    conditions_lues: list[UUID] = field(default_factory=list)
    # Ce que `public.push_parametres` rendrait pour chaque ligne ; une ligne absente n'a pas à être lue.
    parametres_rendus: dict[UUID, dict[str, object]] = field(default_factory=dict)
    parametres_lus: list[UUID] = field(default_factory=list)
    etats: dict[UUID, str] = field(init=False)
    # En file mais pas encore échues : reprise ou report, comme `next_attempt_at` dans la base.
    plus_tard: set[UUID] = field(default_factory=set)
    limites: set[int] = field(default_factory=set)
    prises: int = 0
    classements: dict[UUID, tuple[EtatVoulu, int | None, int | None]] = field(default_factory=dict)
    rendues: list[UUID] = field(default_factory=list)
    differees: dict[UUID, datetime] = field(default_factory=dict)
    abonnements_effaces: list[UUID] = field(default_factory=list)
    rends_en_cours: int = 0
    rends_finis: int = 0

    def __post_init__(self) -> None:
        self.etats = {ligne.id: "queued" for ligne in self.lignes}

    async def prend(self, limite: int) -> list[LigneDue]:
        self.limites.add(limite)
        await asyncio.sleep(self.prend_dort_s)
        dues = [ligne for ligne in self.lignes if ligne.id not in self.plus_tard]
        prises = [ligne for ligne in dues if self.etats.get(ligne.id) == "queued"][:limite]
        for ligne in prises:
            self.etats[ligne.id] = "sending"
        self.prises += len(prises)
        return prises

    async def classe(
        self,
        ligne: LigneDue,
        etat: EtatVoulu,
        statut: int | None = None,
        reessayer_apres_s: int | None = None,
    ) -> str:
        if self.classe_leve is not None:
            raise self.classe_leve
        actuel = self.etats.get(ligne.id)
        if actuel is None:
            return "inconnue"
        if actuel != "sending":
            return actuel
        self.classements[ligne.id] = (etat, statut, reessayer_apres_s)
        self.etats[ligne.id] = "queued" if etat == "retry" else etat
        if etat == "retry":
            self.plus_tard.add(ligne.id)
        return self.etats[ligne.id]

    async def rend(self, ligne: LigneDue) -> bool:
        self.rends_en_cours += 1
        try:
            await asyncio.sleep(self.rend_dort_s.pop(0) if self.rend_dort_s else 0.0)
            self.etats[ligne.id] = "queued"
            self.rendues.append(ligne.id)
            self.rends_finis += 1
            return True
        finally:
            self.rends_en_cours -= 1

    async def differe(self, ligne: LigneDue, jusqua: datetime) -> bool:
        await asyncio.sleep(self.differe_dort_s)
        if not self.differe_accepte:
            return False
        self.etats[ligne.id] = "queued"
        self.plus_tard.add(ligne.id)
        self.differees[ligne.id] = jusqua
        return True

    async def condition_vraie(self, ligne: LigneDue) -> bool:
        self.conditions_lues.append(ligne.id)
        return self.conditions[ligne.id]

    async def parametres(self, ligne: LigneDue) -> Mapping[str, object]:
        self.parametres_lus.append(ligne.id)
        return self.parametres_rendus[ligne.id]

    async def efface_l_abonnement(self, abonnement: UUID) -> bool:
        siennes = [ligne.id for ligne in self.lignes if ligne.subscription_id == abonnement]
        existait = any(identifiant in self.etats for identifiant in siennes)
        for identifiant in siennes:
            self.etats.pop(identifiant, None)
        self.abonnements_effaces.append(abonnement)
        return existait

    def dans_l_etat(self, etat: str) -> list[UUID]:
        return [identifiant for identifiant, actuel in self.etats.items() if actuel == etat]


def ligne_due(
    service: FauxService,
    abonne: Abonne,
    *,
    kind: str = "test",
    reglages: dict[str, bool] | None = None,
    ttl_restant_s: int = 300,
    p256dh: str | None = None,
) -> LigneDue:
    identifiant = uuid4()
    return LigneDue(
        id=identifiant,
        kind=kind,
        subscription_id=uuid4(),
        essai=1,
        reglages=reglages or {},
        ttl_restant_s=ttl_restant_s,
        endpoint=service.adresse(f"/push/{identifiant.hex}"),
        p256dh=p256dh or abonne.p256dh,
        auth=abonne.auth,
    )


def lignes_dues(service: FauxService, nombre: int, **reglages: Any) -> list[LigneDue]:
    return [ligne_due(service, Abonne(), **reglages) for _ in range(nombre)]


def chemin(ligne: LigneDue) -> str:
    return f"/push/{ligne.id.hex}"


@pytest.fixture
def vapid() -> Vapid02:
    return Vapid02.from_raw(paire_vapid()[0].encode())


@pytest.fixture
def service() -> Iterator[FauxService]:
    with FauxService() as faux:
        yield faux


@pytest.fixture
def abonne() -> Abonne:
    return Abonne()


@pytest.fixture
def budget_court(monkeypatch: pytest.MonkeyPatch) -> None:
    """Un budget de 4 s, dont 1,5 s de nettoyage : les mêmes règles, des tests plus courts."""
    monkeypatch.setattr(passe, "BUDGET_S", 4.0)
    monkeypatch.setattr(passe, "NETTOYAGE_S", 1.5)


def regle_l_essai(monkeypatch: pytest.MonkeyPatch, **champs: Any) -> None:
    """On prête à l'essai un monde, une conduite aux heures calmes ou une condition le temps d'un test."""
    essai = DEFINITIONS[TypeDePush.ESSAI]
    monkeypatch.setitem(DEFINITIONS, TypeDePush.ESSAI, dataclasses.replace(essai, **champs))


async def vide(
    file: FausseFile,
    vapid: Vapid02,
    *services: FauxService,
    maintenant: datetime = MIDI,
) -> Bilan:
    expediteur = Expediteur(
        vapid=vapid,
        sujet=SUJET,
        origine=ORIGINE,
        hotes_de_test=tuple(service.hote() for service in services),
    )
    async with nouveau_client() as client:
        return await vide_la_file(file, client, expediteur, maintenant=lambda: maintenant)


async def lance_puis_annule(
    file: FausseFile,
    vapid: Vapid02,
    service: FauxService,
    *,
    apres_s: float,
    fois: int = 1,
    maintenant: datetime = MIDI,
) -> None:
    """Annule la passe `fois` fois, à 0,2 s d'écart ; elle rend la main en propageant l'annulation."""
    tache = asyncio.create_task(vide(file, vapid, service, maintenant=maintenant))
    await asyncio.sleep(apres_s)
    for _ in range(fois):
        tache.cancel()
        await asyncio.sleep(0.2)
    with pytest.raises(asyncio.CancelledError):
        await tache


class TestClassement:
    async def test_une_ligne_envoyee_est_sent_avec_le_temps_restant_comme_ttl(
        self, service: FauxService, vapid: Vapid02, abonne: Abonne
    ) -> None:
        ligne = ligne_due(service, abonne, ttl_restant_s=123)
        file = FausseFile([ligne])

        bilan = await vide(file, vapid, service)

        assert bilan == Bilan(sent=1)
        assert file.classements == {ligne.id: ("sent", 201, None)}
        [requete] = service.requetes
        assert requete.chemin == chemin(ligne)
        assert requete.en_tetes["ttl"] == "123"
        assert abonne.dechiffre(requete.corps)

    async def test_un_abonnement_disparu_est_efface_et_aucun_autre(
        self, vapid: Vapid02, abonne: Abonne
    ) -> None:
        with FauxService(statut=410) as disparu, FauxService() as present:
            perdue, gardee = ligne_due(disparu, abonne), ligne_due(present, Abonne())
            file = FausseFile([perdue, gardee])

            bilan = await vide(file, vapid, disparu, present)

        assert bilan == Bilan(sent=1, expired=1)
        assert file.abonnements_effaces == [perdue.subscription_id]
        assert file.etats == {gardee.id: "sent"}

    @pytest.mark.parametrize(
        ("statut", "en_tetes", "attendu"),
        [(429, {"Retry-After": "120"}, ("retry", 429, 120)), (500, {}, ("retry", 500, None))],
    )
    async def test_un_service_qui_demande_d_attendre_remet_la_ligne_en_reprise(
        self,
        vapid: Vapid02,
        abonne: Abonne,
        statut: int,
        en_tetes: dict[str, str],
        attendu: tuple[str, int, int | None],
    ) -> None:
        with FauxService(statut=statut, en_tetes_de_reponse=en_tetes) as service:
            ligne = ligne_due(service, abonne)
            file = FausseFile([ligne])

            bilan = await vide(file, vapid, service)

        assert bilan == Bilan(retrying=1)
        assert file.classements[ligne.id] == attendu
        assert file.abonnements_effaces == []

    async def test_une_redirection_est_un_refus_definitif(self, vapid: Vapid02, abonne: Abonne) -> None:
        with FauxService() as ailleurs, FauxService(redirige_vers=ailleurs) as service:
            ligne = ligne_due(service, abonne)
            file = FausseFile([ligne])

            bilan = await vide(file, vapid, service)

        assert bilan == Bilan(refused=1)
        assert file.classements[ligne.id] == ("abandoned", 302, None)
        assert ailleurs.requetes == []

    async def test_un_type_inconnu_du_registre_est_abandonne_sans_envoi(
        self, service: FauxService, vapid: Vapid02, abonne: Abonne
    ) -> None:
        ligne = ligne_due(service, abonne, kind="disparu_du_registre")
        file = FausseFile([ligne])

        bilan = await vide(file, vapid, service)

        assert bilan == Bilan(abandoned=1)
        assert file.classements[ligne.id] == ("abandoned", None, None)
        assert service.requetes == []

    async def test_une_signature_vapid_qui_echoue_remet_en_reprise_sans_effacer(
        self, service: FauxService, vapid: Vapid02, abonne: Abonne, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def signature_en_panne(*_: object, **__: object) -> dict[str, str]:
            raise RuntimeError("clé VAPID illisible")

        monkeypatch.setattr(vapid, "sign", signature_en_panne)
        ligne = ligne_due(service, abonne)
        file = FausseFile([ligne])

        bilan = await vide(file, vapid, service)

        assert bilan == Bilan(retrying=1)
        assert file.classements[ligne.id] == ("retry", None, None)
        assert file.abonnements_effaces == []
        assert service.requetes == []

    async def test_un_abonnement_empoisonne_est_efface_et_la_passe_va_au_bout(
        self, service: FauxService, vapid: Vapid02, abonne: Abonne
    ) -> None:
        hors_courbe = base64.urlsafe_b64encode(b"\x04" + b"\x01" * 64).decode().rstrip("=")
        empoisonnee = ligne_due(service, abonne, p256dh=hors_courbe)
        saine = ligne_due(service, Abonne())
        file = FausseFile([empoisonnee, saine])

        bilan = await vide(file, vapid, service)

        assert bilan == Bilan(sent=1, expired=1)
        assert file.abonnements_effaces == [empoisonnee.subscription_id]
        assert [requete.chemin for requete in service.requetes] == [chemin(saine)]


class TestReglagesEtHeuresCalmes:
    async def test_un_monde_coupe_ecarte_la_ligne_sans_envoi(
        self, service: FauxService, vapid: Vapid02, abonne: Abonne, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        regle_l_essai(monkeypatch, monde=Monde.BUDGET)
        ligne = ligne_due(service, abonne, reglages={"budget": False, "fridge": True})
        file = FausseFile([ligne])

        bilan = await vide(file, vapid, service)

        assert bilan == Bilan(dropped=1)
        assert file.classements[ligne.id] == ("dropped", None, None)
        assert service.requetes == []

    @pytest.mark.parametrize(("par_defaut", "attendu"), [(True, Bilan(sent=1)), (False, Bilan(dropped=1))])
    async def test_un_monde_sans_reglage_suit_sa_valeur_par_defaut(
        self,
        service: FauxService,
        vapid: Vapid02,
        abonne: Abonne,
        monkeypatch: pytest.MonkeyPatch,
        par_defaut: bool,
        attendu: Bilan,
    ) -> None:
        regle_l_essai(monkeypatch, monde=Monde.BUDGET)
        monkeypatch.setitem(MONDE_ACTIF_PAR_DEFAUT, Monde.BUDGET, par_defaut)
        file = FausseFile([ligne_due(service, abonne, reglages={"fridge": False})])

        assert await vide(file, vapid, service) == attendu

    async def test_un_type_sans_monde_part_meme_si_tous_les_mondes_sont_coupes(
        self, service: FauxService, vapid: Vapid02, abonne: Abonne
    ) -> None:
        tout_coupe = {monde.value: False for monde in Monde}
        file = FausseFile([ligne_due(service, abonne, reglages=tout_coupe)])

        assert await vide(file, vapid, service) == Bilan(sent=1)

    async def test_a_23_h_de_paris_une_ligne_a_differer_l_est_a_8_h(
        self, service: FauxService, vapid: Vapid02, abonne: Abonne, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        regle_l_essai(monkeypatch, monde=Monde.BUDGET, aux_heures_calmes="differer")
        ligne = ligne_due(service, abonne)
        file = FausseFile([ligne])

        bilan = await vide(file, vapid, service, maintenant=NUIT)

        assert bilan == Bilan(deferred=1)
        assert file.differees == {ligne.id: datetime(2026, 11, 17, 7, 0, tzinfo=UTC)}
        assert service.requetes == []

    async def test_a_8_h_pile_elle_part(
        self, service: FauxService, vapid: Vapid02, abonne: Abonne, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        regle_l_essai(monkeypatch, monde=Monde.BUDGET, aux_heures_calmes="differer")
        file = FausseFile([ligne_due(service, abonne)])

        bilan = await vide(file, vapid, service, maintenant=datetime(2026, 11, 17, 7, 0, tzinfo=UTC))

        assert bilan == Bilan(sent=1)

    async def test_un_type_qui_passe_part_a_3_h_du_matin(
        self, service: FauxService, vapid: Vapid02, abonne: Abonne, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        regle_l_essai(monkeypatch, monde=Monde.BUDGET, aux_heures_calmes="passer")
        file = FausseFile([ligne_due(service, abonne)])

        bilan = await vide(file, vapid, service, maintenant=datetime(2026, 11, 17, 2, 0, tzinfo=UTC))

        assert bilan == Bilan(sent=1)

    async def test_un_report_imminent_est_pousse_d_une_minute_pour_rester_futur_pour_la_base(
        self, service: FauxService, vapid: Vapid02, abonne: Abonne, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        regle_l_essai(monkeypatch, monde=Monde.BUDGET, aux_heures_calmes="differer")
        ligne = ligne_due(service, abonne)
        file = FausseFile([ligne])
        juste_avant_8_h = datetime(2026, 11, 17, 6, 59, 59, 900_000, tzinfo=UTC)

        await vide(file, vapid, service, maintenant=juste_avant_8_h)

        assert file.differees == {ligne.id: juste_avant_8_h + timedelta(minutes=1)}

    async def test_une_ligne_que_la_base_ne_peut_plus_differer_est_abandonnee(
        self, service: FauxService, vapid: Vapid02, abonne: Abonne, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        regle_l_essai(monkeypatch, monde=Monde.BUDGET, aux_heures_calmes="differer")
        ligne = ligne_due(service, abonne)
        file = FausseFile([ligne], differe_accepte=False)

        bilan = await vide(file, vapid, service, maintenant=NUIT)

        assert bilan == Bilan(abandoned=1)
        assert file.classements[ligne.id] == ("abandoned", None, None)
        assert service.requetes == []


class TestAbandonLaNuit:
    @pytest.mark.parametrize(
        "instant",
        [datetime(2026, 11, 16, 21, 0, tzinfo=UTC), datetime(2026, 11, 17, 6, 59, tzinfo=UTC)],
        ids=["paris_22_h_00", "paris_7_h_59"],
    )
    async def test_aux_heures_calmes_la_ligne_est_abandonnee_sans_envoi(
        self,
        instant: datetime,
        service: FauxService,
        vapid: Vapid02,
        abonne: Abonne,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        regle_l_essai(monkeypatch, monde=Monde.FRIGO, aux_heures_calmes="abandonner")
        ligne = ligne_due(service, abonne)
        file = FausseFile([ligne])

        bilan = await vide(file, vapid, service, maintenant=instant)

        assert bilan == Bilan(abandoned_night=1)
        assert file.classements[ligne.id] == ("abandoned", None, None)
        assert file.differees == {}
        assert service.requetes == []

    @pytest.mark.parametrize(
        "instant",
        [datetime(2026, 11, 16, 20, 59, tzinfo=UTC), datetime(2026, 11, 17, 7, 0, tzinfo=UTC)],
        ids=["paris_21_h_59", "paris_8_h_00"],
    )
    async def test_hors_des_heures_calmes_la_ligne_part(
        self,
        instant: datetime,
        service: FauxService,
        vapid: Vapid02,
        abonne: Abonne,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        regle_l_essai(monkeypatch, monde=Monde.FRIGO, aux_heures_calmes="abandonner")
        file = FausseFile([ligne_due(service, abonne)])

        assert await vide(file, vapid, service, maintenant=instant) == Bilan(sent=1)


class TestCondition:
    async def test_une_condition_fausse_a_l_envoi_ecarte_la_ligne_sans_envoi(
        self, service: FauxService, vapid: Vapid02, abonne: Abonne, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        regle_l_essai(monkeypatch, condition="essai")
        ligne = ligne_due(service, abonne)
        file = FausseFile([ligne], conditions={ligne.id: False})

        bilan = await vide(file, vapid, service)

        assert bilan == Bilan(dropped=1)
        assert file.classements[ligne.id] == ("dropped", None, None)
        assert service.requetes == []

    async def test_une_condition_vraie_a_l_envoi_laisse_partir_la_ligne(
        self, service: FauxService, vapid: Vapid02, abonne: Abonne, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        regle_l_essai(monkeypatch, condition="essai")
        ligne = ligne_due(service, abonne)
        file = FausseFile([ligne], conditions={ligne.id: True})

        assert await vide(file, vapid, service) == Bilan(sent=1)
        assert file.conditions_lues == [ligne.id]

    async def test_un_type_sans_condition_ne_l_interroge_jamais(
        self, service: FauxService, vapid: Vapid02, abonne: Abonne
    ) -> None:
        file = FausseFile([ligne_due(service, abonne)])

        assert await vide(file, vapid, service) == Bilan(sent=1)
        assert file.conditions_lues == []

    async def test_la_condition_n_est_pas_lue_pour_une_ligne_differee(
        self, service: FauxService, vapid: Vapid02, abonne: Abonne, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # Elle le sera à 8 h, quand la ligne partira : c'est alors qu'elle compte.
        regle_l_essai(monkeypatch, aux_heures_calmes="differer", condition="essai")
        file = FausseFile([ligne_due(service, abonne)])

        assert await vide(file, vapid, service, maintenant=NUIT) == Bilan(deferred=1)
        assert file.conditions_lues == []


class TestTexte:
    async def test_le_texte_est_forme_avec_les_parametres_lus_a_l_envoi(
        self, service: FauxService, vapid: Vapid02, abonne: Abonne, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        regle_l_essai(monkeypatch, texte="{prenom}, ton essai est là.")
        ligne = ligne_due(service, abonne)
        file = FausseFile([ligne], parametres_rendus={ligne.id: {"prenom": "Sam", "montant": "1 250 €"}})

        assert await vide(file, vapid, service) == Bilan(sent=1)
        [requete] = service.requetes
        assert json.loads(abonne.dechiffre(requete.corps))["notification"]["body"] == "Sam, ton essai est là."

    async def test_un_texte_sans_parametre_ne_les_lit_jamais(
        self, service: FauxService, vapid: Vapid02, abonne: Abonne
    ) -> None:
        file = FausseFile([ligne_due(service, abonne)])

        assert await vide(file, vapid, service) == Bilan(sent=1)
        assert file.parametres_lus == []

    @pytest.mark.parametrize("rendus", [{"prenom": "Le 1 250 €"}, {}], ids=["montant", "parametre_absent"])
    async def test_un_texte_refuse_abandonne_la_ligne_sans_envoi(
        self,
        rendus: dict[str, object],
        service: FauxService,
        vapid: Vapid02,
        abonne: Abonne,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        regle_l_essai(monkeypatch, texte="{prenom}, ton essai est là.")
        ligne = ligne_due(service, abonne)
        file = FausseFile([ligne], parametres_rendus={ligne.id: rendus})

        bilan = await vide(file, vapid, service)

        assert bilan == Bilan(refused_text=1)
        assert file.classements[ligne.id] == ("abandoned", None, None)
        assert service.requetes == []

    async def test_les_parametres_ne_sont_pas_lus_quand_la_condition_est_fausse(
        self, service: FauxService, vapid: Vapid02, abonne: Abonne, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        regle_l_essai(monkeypatch, texte="{prenom}, ton essai est là.", condition="essai")
        ligne = ligne_due(service, abonne)
        file = FausseFile([ligne], conditions={ligne.id: False})

        assert await vide(file, vapid, service) == Bilan(dropped=1)
        assert file.parametres_lus == []

    async def test_ni_le_prenom_ni_le_plat_ne_sont_journalises(
        self,
        service: FauxService,
        vapid: Vapid02,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        regle_l_essai(monkeypatch, texte="{prenom}, sors {plat} ce soir.")
        envoyee, refusee = ligne_due(service, Abonne()), ligne_due(service, Abonne())
        rendus = {
            envoyee.id: {"prenom": "Zébulon", "plat": "la tartiflette"},
            refusee.id: {"prenom": "Philomène", "plat": "le gratin à 12 €"},
        }
        file = FausseFile([envoyee, refusee], parametres_rendus=rendus)
        caplog.set_level(logging.DEBUG)

        assert await vide(file, vapid, service) == Bilan(sent=1, refused_text=1)
        assert "Texte push refusé (test) : montant" in caplog.messages
        for interdit in ("Zébulon", "tartiflette", "Philomène", "gratin", "12 €"):
            assert interdit not in caplog.text


class TestRelanceDesJournees:
    async def test_plusieurs_jours_vides_partent_en_toutes_lettres_vers_la_semaine(
        self, service: FauxService, vapid: Vapid02, abonne: Abonne
    ) -> None:
        ligne = ligne_due(service, abonne, kind="day_reminder")
        file = FausseFile(
            [ligne],
            conditions={ligne.id: True},
            parametres_rendus={ligne.id: {"forme": "plusieurs", "prenom": "Sam", "jours": 4}},
        )

        assert await vide(file, vapid, service) == Bilan(sent=1)
        [requete] = service.requetes
        notification = json.loads(abonne.dechiffre(requete.corps))["notification"]
        assert (
            notification["body"]
            == "Quatre journées sont vides dans ton carnet, Sam : on les remplit ensemble ?"
        )
        assert notification["navigate"] == f"{ORIGINE}/semaine"

    async def test_a_22_h_de_paris_elle_est_abandonnee_sans_rien_relire(
        self, service: FauxService, vapid: Vapid02, abonne: Abonne
    ) -> None:
        ligne = ligne_due(service, abonne, kind="day_reminder")
        file = FausseFile([ligne])

        bilan = await vide(file, vapid, service, maintenant=datetime(2026, 11, 16, 21, 0, tzinfo=UTC))

        assert bilan == Bilan(abandoned_night=1)
        assert (file.conditions_lues, file.parametres_lus, service.requetes) == ([], [], [])

    async def test_les_journees_remplies_depuis_la_mise_en_file_l_ecartent(
        self, service: FauxService, vapid: Vapid02, abonne: Abonne
    ) -> None:
        ligne = ligne_due(service, abonne, kind="day_reminder")
        file = FausseFile([ligne], conditions={ligne.id: False})

        assert await vide(file, vapid, service) == Bilan(dropped=1)
        assert (file.parametres_lus, service.requetes) == ([], [])

    async def test_la_semaine_coupee_l_ecarte(
        self, service: FauxService, vapid: Vapid02, abonne: Abonne
    ) -> None:
        file = FausseFile([ligne_due(service, abonne, kind="day_reminder", reglages={"week": False})])

        assert await vide(file, vapid, service) == Bilan(dropped=1)
        assert service.requetes == []

    async def test_une_forme_inconnue_est_abandonnee_sans_envoi(
        self, service: FauxService, vapid: Vapid02, abonne: Abonne
    ) -> None:
        ligne = ligne_due(service, abonne, kind="day_reminder")
        file = FausseFile(
            [ligne],
            conditions={ligne.id: True},
            parametres_rendus={ligne.id: {"forme": "demain", "prenom": "Sam", "jours": 4}},
        )

        assert await vide(file, vapid, service) == Bilan(refused_text=1)
        assert service.requetes == []


@pytest.mark.parametrize(
    ("kind", "monde", "parametres", "corps", "chemin"),
    [
        pytest.param(
            "fridge_take_out",
            "fridge",
            {"prenom": "Sam", "plat": "curry"},
            "Sam, le curry dort au congélateur. Réveille-le ce soir pour demain !",
            "/frigo?arrivee=sortir",
            id="a_sortir",
        ),
        pytest.param(
            "fridge_last_day",
            "fridge",
            {"prenom": "Sam", "plat": "Gratin"},
            "Gratin fête son dernier jour au frigo. Un dernier repas, Sam ?",
            "/frigo",
            id="dernier_jour",
        ),
        pytest.param(
            "week_empty",
            "week",
            {"prenom": "Sam"},
            "Sam, ta semaine est encore blanche. Il reste des parts à placer !",
            "/semaine",
            id="semaine_vide",
        ),
    ],
)
class TestRappelsDuFrigoEtDeLaSemaine:
    async def test_le_rappel_part_avec_le_prenom_et_le_plat_vers_son_ecran(
        self,
        service: FauxService,
        vapid: Vapid02,
        abonne: Abonne,
        kind: str,
        monde: str,
        parametres: dict[str, object],
        corps: str,
        chemin: str,
    ) -> None:
        ligne = ligne_due(service, abonne, kind=kind)
        file = FausseFile([ligne], conditions={ligne.id: True}, parametres_rendus={ligne.id: parametres})

        assert await vide(file, vapid, service) == Bilan(sent=1)
        [requete] = service.requetes
        notification = json.loads(abonne.dechiffre(requete.corps))["notification"]
        assert (notification["body"], notification["navigate"]) == (corps, f"{ORIGINE}{chemin}")

    async def test_a_22_h_de_paris_il_est_abandonne_jamais_reporte(
        self,
        service: FauxService,
        vapid: Vapid02,
        abonne: Abonne,
        kind: str,
        monde: str,
        parametres: dict[str, object],
        corps: str,
        chemin: str,
    ) -> None:
        ligne = ligne_due(service, abonne, kind=kind)
        file = FausseFile([ligne], conditions={ligne.id: True})

        bilan = await vide(file, vapid, service, maintenant=datetime(2026, 11, 16, 21, 0, tzinfo=UTC))

        assert bilan == Bilan(abandoned_night=1)
        assert (file.conditions_lues, file.parametres_lus, service.requetes) == ([], [], [])

    async def test_l_etat_relu_a_l_envoi_qui_ne_le_demande_plus_l_ecarte(
        self,
        service: FauxService,
        vapid: Vapid02,
        abonne: Abonne,
        kind: str,
        monde: str,
        parametres: dict[str, object],
        corps: str,
        chemin: str,
    ) -> None:
        ligne = ligne_due(service, abonne, kind=kind)
        file = FausseFile([ligne], conditions={ligne.id: False})

        assert await vide(file, vapid, service) == Bilan(dropped=1)
        assert (file.parametres_lus, service.requetes) == ([], [])

    async def test_son_monde_coupe_l_ecarte(
        self,
        service: FauxService,
        vapid: Vapid02,
        abonne: Abonne,
        kind: str,
        monde: str,
        parametres: dict[str, object],
        corps: str,
        chemin: str,
    ) -> None:
        file = FausseFile([ligne_due(service, abonne, kind=kind, reglages={monde: False})])

        assert await vide(file, vapid, service) == Bilan(dropped=1)
        assert service.requetes == []


class TestBudget:
    async def test_cinquante_reponses_lentes_la_passe_tient_son_budget_sans_rien_perdre_ni_doubler(
        self, vapid: Vapid02
    ) -> None:
        # 2,5 s par réponse : chaque travailleur en finit quatre, la cinquième est en vol à l'échéance (12 s).
        with FauxService(dort_s=2.5) as service:
            file = FausseFile(lignes_dues(service, 50))
            debut = time.monotonic()

            bilan = await vide(file, vapid, service)

            duree = time.monotonic() - debut
        print(f"passe de 50 réponses lentes : {duree:.2f} s")  # la marge mesurée, pour la voir dériver

        assert duree < passe.BUDGET_S + MARGE_S
        assert service.simultanees_max <= passe.TRAVAILLEURS
        chemins = [requete.chemin for requete in service.requetes]
        assert len(chemins) == len(set(chemins))
        # Envoyée sans réponse : l'essai est consommé, la ligne repart en reprise, jamais rendue comme neuve.
        assert bilan == Bilan(sent=20, retrying=5)
        assert file.rendues == []
        assert file.dans_l_etat("sending") == []
        assert len(file.dans_l_etat("queued")) == 30
        assert file.limites == {1}

    async def test_jamais_plus_de_cinquante_lignes_prises_par_passe(
        self, service: FauxService, vapid: Vapid02
    ) -> None:
        file = FausseFile(lignes_dues(service, 200))

        bilan = await vide(file, vapid, service)

        assert file.prises == passe.LIGNES_MAX
        assert bilan == Bilan(sent=passe.LIGNES_MAX)
        assert service.simultanees_max <= passe.TRAVAILLEURS

    @pytest.mark.usefixtures("budget_court")
    async def test_une_prise_lente_est_coupee_a_l_echeance(
        self, service: FauxService, vapid: Vapid02
    ) -> None:
        file = FausseFile(lignes_dues(service, 3), prend_dort_s=20)
        debut = time.monotonic()

        bilan = await vide(file, vapid, service)

        assert time.monotonic() - debut < passe.BUDGET_S + MARGE_S
        assert bilan == Bilan()
        assert service.requetes == []

    @pytest.mark.usefixtures("budget_court")
    async def test_une_ligne_coupee_avant_l_envoi_est_rendue_et_un_rendu_lent_est_borne(
        self, service: FauxService, vapid: Vapid02, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        regle_l_essai(monkeypatch, monde=Monde.BUDGET, aux_heures_calmes="differer")
        file = FausseFile(lignes_dues(service, 1), differe_dort_s=60, rend_dort_s=[4.0])
        debut = time.monotonic()

        await vide(file, vapid, service, maintenant=NUIT)

        duree = time.monotonic() - debut
        assert passe.BUDGET_S - 0.2 < duree < passe.BUDGET_S + MARGE_S
        # Coupé au bout de `NETTOYAGE_S` : la ligne reste prise, la base la reprendra.
        assert file.rends_finis == 0
        assert file.rends_en_cours == 0

    @pytest.mark.usefixtures("budget_court")
    async def test_la_passe_attend_ses_cinq_nettoyages_sans_depasser_le_budget(
        self, service: FauxService, vapid: Vapid02, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        regle_l_essai(monkeypatch, monde=Monde.BUDGET, aux_heures_calmes="differer")
        file = FausseFile(lignes_dues(service, 5), differe_dort_s=60, rend_dort_s=[0.1, 0.5, 1.0, 1.2, 4.0])
        debut = time.monotonic()

        await vide(file, vapid, service, maintenant=NUIT)

        assert time.monotonic() - debut < passe.BUDGET_S + MARGE_S
        assert file.rends_finis == 4
        assert file.rends_en_cours == 0
        assert len(file.dans_l_etat("queued")) == 4


class TestAnnulationEtPanne:
    async def test_une_annulation_avant_l_envoi_rend_la_ligne(
        self, service: FauxService, vapid: Vapid02, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        regle_l_essai(monkeypatch, monde=Monde.BUDGET, aux_heures_calmes="differer")
        [ligne] = lignes_dues(service, 1)
        file = FausseFile([ligne], differe_dort_s=60)

        await lance_puis_annule(file, vapid, service, apres_s=0.3, maintenant=NUIT)

        assert file.rendues == [ligne.id]
        assert file.etats[ligne.id] == "queued"

    async def test_une_annulation_pendant_l_envoi_remet_la_ligne_en_reprise(self, vapid: Vapid02) -> None:
        with FauxService(dort_s=2) as service:
            [ligne] = lignes_dues(service, 1)
            file = FausseFile([ligne])

            await lance_puis_annule(file, vapid, service, apres_s=0.5)

        assert file.classements[ligne.id] == ("retry", None, None)
        assert file.rendues == []

    @pytest.mark.usefixtures("budget_court")
    async def test_une_annulation_pendant_les_nettoyages_attend_le_dernier(
        self, service: FauxService, vapid: Vapid02, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        regle_l_essai(monkeypatch, monde=Monde.BUDGET, aux_heures_calmes="differer")
        file = FausseFile(lignes_dues(service, 5), differe_dort_s=60, rend_dort_s=[1.0] * 5)
        # L'échéance lance cinq nettoyages d'une seconde ; les annulations tombent en plein milieu.
        pendant_les_nettoyages_s = passe.BUDGET_S - passe.NETTOYAGE_S + 0.3

        await lance_puis_annule(
            file, vapid, service, apres_s=pendant_les_nettoyages_s, fois=2, maintenant=NUIT
        )

        assert file.rends_en_cours == 0
        assert file.rends_finis == 5

    async def test_une_panne_de_la_base_arrete_la_passe_et_remonte_telle_quelle(
        self, service: FauxService, vapid: Vapid02
    ) -> None:
        panne = psycopg.OperationalError("la base ne répond plus")
        file = FausseFile(lignes_dues(service, 20), classe_leve=panne)

        with pytest.raises(psycopg.OperationalError) as erreur:
            await vide(file, vapid, service)

        assert erreur.value is panne
        # Chaque travailleur s'arrête à sa première panne : aucune ligne n'est prise après.
        assert file.prises <= passe.TRAVAILLEURS
        assert len(file.dans_l_etat("queued")) >= 20 - passe.TRAVAILLEURS
