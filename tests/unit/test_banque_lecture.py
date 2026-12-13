"""La lecture d'un consentement contre une banque en mémoire : pages, requêtes comptées, issues, en-têtes."""

import asyncio
from datetime import date, timedelta
from typing import Any

import pytest

from popote_api.infra.banque import (
    AccesPerdu,
    BanqueIndisponible,
    EnTetesPsu,
    EnTetesPsuRefuses,
    LimiteDeLecture,
    OperationLue,
    PageDOperations,
    ReponseInattendue,
    SoldeLu,
)
from popote_api.infra.banque_lecture import (
    PAGES_MAX,
    CompteALire,
    Demande,
    en_tetes_fournissables,
    jour_de_depart,
    lit,
)

JOUR = date(2026, 12, 2)
CLE = b"k" * 32
PSU = EnTetesPsu(ip_address="203.0.113.7", user_agent="navigateur", accept_language="fr")
JOINT = CompteALire(id="c1", uid="uid-1", identite="aa" * 32, joint=True)
PERSO = CompteALire(id="c2", uid="uid-2", identite="bb" * 32, joint=False)


def operation(rang: int, reference: str | None = None, statut: str = "BOOK") -> OperationLue:
    return OperationLue(
        status=statut,
        date=JOUR - timedelta(days=rang),
        amount_cents=-100 * (rang + 1),
        label=f"OPERATION {rang}",
        entry_reference=reference if reference is not None else f"ref-{rang}",
    )


class BanqueEnMemoire:
    def __init__(self, pages: list[PageDOperations], *, panne: Exception | None = None) -> None:
        self.pages = pages
        self.panne = panne
        self.appels: list[tuple[str, Any]] = []
        self.refuse_psu = False

    async def soldes(self, uid: str, psu: EnTetesPsu | None) -> tuple[SoldeLu, ...]:
        self.appels.append(("soldes", psu))
        self._echoue(psu)
        return (SoldeLu("CLBD", 5000), SoldeLu("ITBD", 12345))

    async def operations(
        self, uid: str, date_from: date, continuation_key: str | None, psu: EnTetesPsu | None
    ) -> PageDOperations:
        self.appels.append(("operations", (uid, date_from, continuation_key, psu)))
        self._echoue(psu)
        return self.pages[int(continuation_key or 0)]

    def _echoue(self, psu: EnTetesPsu | None) -> None:
        if self.refuse_psu and psu is not None:
            raise EnTetesPsuRefuses("PSU_HEADER_NOT_PROVIDED", status=400, code="PSU_HEADER_NOT_PROVIDED")
        if self.panne is not None:
            raise self.panne

    def nombre(self, nom: str) -> int:
        return sum(1 for appel in self.appels if appel[0] == nom)


def page(operations: list[OperationLue], suite: str | None = None, en_attente: int = 0) -> PageDOperations:
    return PageDOperations(tuple(operations), en_attente, 0, suite)


def demande(
    *comptes: CompteALire,
    psu: EnTetesPsu | None = None,
    derniere: date | None = None,
    requetes_max: int | None = None,
) -> Demande:
    return Demande(
        session="session-1", comptes=comptes, psu=psu, jour=JOUR, derniere_lecture_complete=derniere,
        cle_de_dedoublonnage=CLE, requetes_max=requetes_max,
    )  # fmt: skip


@pytest.mark.asyncio
async def test_trois_pages_un_solde_et_les_requetes_comptees() -> None:
    banque = BanqueEnMemoire(
        [
            page([operation(0), operation(1)], "1", en_attente=1),
            page([operation(2)], "2", en_attente=2),
            page([operation(3)]),
        ]
    )
    resultat = await lit(banque, demande(JOINT))  # type: ignore[arg-type]
    assert resultat.issue == "ok" and (resultat.requetes, resultat.pages, resultat.chargements) == (4, 3, 1)
    compte = resultat.comptes[0]
    assert len(compte["operations"]) == 4 and compte["pending_count"] == 3
    assert compte["balance"] == {
        "balance_kind": "ITBD", "amount_cents": 12345, "pending_debit_cents": 0, "pending_charge_ids": [],
    }  # fmt: skip
    assert all(len(o["dedupe_key"]) == 64 for o in compte["operations"])


@pytest.mark.asyncio
async def test_un_compte_perso_n_a_pas_de_solde_et_coute_une_requete_par_page() -> None:
    banque = BanqueEnMemoire([page([operation(0)])])
    resultat = await lit(banque, demande(PERSO))  # type: ignore[arg-type]
    assert resultat.comptes[0]["balance"] is None and resultat.requetes == 1
    assert banque.nombre("soldes") == 0


@pytest.mark.asyncio
async def test_relire_donne_les_memes_cles_et_une_reference_absente_se_distingue_par_son_rang() -> None:
    doublon = operation(0, reference="")
    banque = BanqueEnMemoire([page([doublon, doublon])])
    premiere = await lit(banque, demande(PERSO))  # type: ignore[arg-type]
    seconde = await lit(banque, demande(PERSO))  # type: ignore[arg-type]
    cles = [o["dedupe_key"] for o in premiere.comptes[0]["operations"]]
    assert len(set(cles)) == 2
    assert cles == [o["dedupe_key"] for o in seconde.comptes[0]["operations"]]


@pytest.mark.asyncio
async def test_la_cle_suit_l_identite_du_compte_et_non_son_identifiant_local() -> None:
    banque = BanqueEnMemoire([page([operation(0)])])
    avant = await lit(banque, demande(PERSO))  # type: ignore[arg-type]
    autre_id = CompteALire(id="nouveau", uid="uid-9", identite=PERSO.identite, joint=False)
    apres = await lit(banque, demande(autre_id))  # type: ignore[arg-type]
    assert avant.comptes[0]["operations"][0]["dedupe_key"] == apres.comptes[0]["operations"][0]["dedupe_key"]


@pytest.mark.asyncio
async def test_une_page_coupee_a_huit_pages_est_partielle() -> None:
    pages = [page([operation(i)], str(i + 1)) for i in range(PAGES_MAX + 2)]
    banque = BanqueEnMemoire(pages)
    resultat = await lit(banque, demande(PERSO))  # type: ignore[arg-type]
    assert resultat.issue == "partial" and resultat.pages == PAGES_MAX == banque.nombre("operations")


@pytest.mark.asyncio
async def test_une_cle_de_suite_deja_vue_est_un_echec() -> None:
    banque = BanqueEnMemoire([page([operation(0)], "0")])
    resultat = await lit(banque, demande(PERSO))  # type: ignore[arg-type]
    assert resultat.issue == "failed" and resultat.comptes == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "panne, issue",
    [
        (LimiteDeLecture("trop", status=429, code="ASPSP_RATE_LIMIT_EXCEEDED"), "rate_limited"),
        (AccesPerdu("perdu", status=401, code="EXPIRED_SESSION"), "lost_access"),
        (BanqueIndisponible("loin"), "unreachable"),
        (ReponseInattendue("bizarre"), "failed"),
    ],
)
async def test_une_panne_devient_l_issue_sans_rien_ranger(panne: Exception, issue: str) -> None:
    banque = BanqueEnMemoire([page([operation(0)])], panne=panne)
    resultat = await lit(banque, demande(JOINT))  # type: ignore[arg-type]
    assert resultat.issue == issue and resultat.comptes == [] and resultat.requetes == 1


@pytest.mark.asyncio
async def test_les_en_tetes_refuses_ne_sont_repris_qu_une_fois_sans_eux() -> None:
    banque = BanqueEnMemoire([page([operation(0)])])
    banque.refuse_psu = True
    resultat = await lit(banque, demande(JOINT, psu=PSU))  # type: ignore[arg-type]
    assert resultat.issue == "ok" and resultat.avec_psu is False
    assert resultat.requetes == 3  # le solde refusé, puis le solde et la page sans en-têtes
    assert [appel[0] for appel in banque.appels] == ["soldes", "soldes", "operations"]
    assert banque.appels[0][1] is PSU and banque.appels[1][1] is None


@pytest.mark.asyncio
async def test_les_en_tetes_servent_quand_la_banque_les_accepte() -> None:
    banque = BanqueEnMemoire([page([operation(0)])])
    resultat = await lit(banque, demande(PERSO, psu=PSU))  # type: ignore[arg-type]
    assert resultat.avec_psu is True and banque.appels[0][1][3] is PSU


@pytest.mark.parametrize(
    "requises, attendu",
    [
        ((), True),
        (("PSU-IP-ADDRESS", "PSU-USER-AGENT"), True),
        (("Psu-Geo-Location",), False),
        (("PSU-IP-ADDRESS", "PSU-INCONNU"), False),
        (("PSU-REFERER",), False),
        (("PSU-ACCEPT-LANGUAGE",), True),
    ],
)
def test_les_en_tetes_ne_partent_que_si_toute_la_liste_est_fournissable(
    requises: tuple[str, ...], attendu: bool
) -> None:
    assert (en_tetes_fournissables(requises, PSU) is PSU) == attendu
    assert en_tetes_fournissables(requises, None) is None


def test_le_depart_est_inclusif_sur_quatre_vingt_dix_jours_et_recule_d_une_semaine() -> None:
    assert jour_de_depart(JOUR, None) == JOUR - timedelta(days=89)
    assert jour_de_depart(JOUR, JOUR - timedelta(days=3)) == JOUR - timedelta(days=10)
    assert jour_de_depart(JOUR, JOUR - timedelta(days=200)) == JOUR - timedelta(days=89)


@pytest.mark.asyncio
async def test_le_depart_envoye_a_la_banque_est_celui_de_la_relecture() -> None:
    banque = BanqueEnMemoire([page([operation(0)])])
    await lit(banque, demande(PERSO, derniere=JOUR - timedelta(days=3)))  # type: ignore[arg-type]
    assert banque.appels[0][1][1] == JOUR - timedelta(days=10)


@pytest.mark.asyncio
async def test_sans_la_personne_la_lecture_s_arrete_a_son_budget_de_requetes_et_garde_sa_page() -> None:
    suite = [page([operation(rang)], str(rang + 1)) for rang in range(7)] + [page([operation(7)])]
    banque = BanqueEnMemoire(suite)
    resultat = await lit(banque, demande(JOINT, requetes_max=2))  # type: ignore[arg-type]
    assert resultat.issue == "partial" and resultat.requetes == 2 and banque.nombre("operations") == 1
    assert [len(compte["operations"]) for compte in resultat.comptes] == [1]
    assert resultat.comptes[0]["balance"] is not None and resultat.chargements == 1


@pytest.mark.asyncio
async def test_une_banque_trop_lente_est_coupee_avant_le_delai_de_l_api(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("popote_api.infra.banque_lecture.DUREE_MAX_S", 0.05)

    class Lente(BanqueEnMemoire):
        async def operations(self, uid: str, date_from: date, continuation_key: str | None, psu: Any) -> Any:
            if uid == "uid-2":
                await asyncio.sleep(1)
            return await super().operations(uid, date_from, continuation_key, psu)

    rapide = CompteALire("c1", "uid-1", "aa" * 32, False)
    lent = CompteALire("c3", "uid-2", "cc" * 32, False)
    resultat = await lit(Lente([page([operation(0)])]), demande(rapide, lent))  # type: ignore[arg-type]
    assert resultat.issue == "partial" and [c["account_id"] for c in resultat.comptes] == ["c1"]
    seule = await lit(Lente([page([operation(0)])]), demande(lent))  # type: ignore[arg-type]
    assert seule.issue == "unreachable" and seule.comptes == []


def test_la_session_ne_se_lit_pas_dans_la_representation_de_la_demande() -> None:
    assert "session-1" not in repr(demande(PERSO))
