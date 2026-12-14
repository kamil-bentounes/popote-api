#!/usr/bin/env python3
"""Mesure le p95 de `public.budget_etat` (B1, la lecture de `GET /api/v1/me/budget`) sur un an de budget.

Plan Budget cœur, C5 et C14 : la borne est de 100 ms côté base, sur l'essai. `tests/integration/
test_budget_etat_perf.py` rejoue la même mesure en local, à chaque CI. Le script ne tourne pas en CI contre
l'essai.

Tout se passe dans une transaction, toujours annulée : rien ne reste, ni le foyer, ni ses personnes, ni
les statistiques de `analyze`.
1. Le chargement, comme l'appli l'aurait écrit : Sam pose le budget (2 600 et 1 400 €, les huit charges fixes
   du vecteur de la spec et deux postes) il y a treize mois, Léa dit « D'accord » ; douze mois sont préparés
   le 29 et ouverts le 1er, les virements des mois passés reçus. Le compte joint est branché et lu deux fois
   par jour. Un an d'opérations, chaque mois : les huit prélèvements, les deux virements, des dépenses sur les
   postes et des dépenses à ne pas partager, toutes validées, sauf les quatre dernières, à ranger. Les points
   des mois passés sont validés, sauf celui du mois dernier : B1 le calcule (le pire cas). La mesure se fait
   deux fois : un an d'environ 900 opérations, puis cinq fois plus de dépenses.
2. La mesure : 300 appels de `public.budget_etat`, sous le rôle `authenticated`, avec la revendication de Sam,
   à l'heure jouée de la mesure (`popote.maintenant`), chacun dans `explain (analyze, buffers)`. La durée d'un
   appel est mesurée par la base : planification plus exécution, sans le trajet réseau. La première lecture du
   mois l'a déjà ouvert : les 300 appels ne font que lire.
3. La sortie : p50, p95 et p99 (rang le plus proche) de chaque volume, puis le plan de l'appel le plus lent.
   Ce plan ne montre que l'appel (durée et pages lues) : une fonction `security definer` ne se déplie pas.

Usage :
    uv run python ops/mesure_budget.py      # la base locale
    set -a; . ~/.config/popote/secrets.env; set +a
    MESURE_BUDGET_DSN="$ESSAI_DSN" uv run python ops/mesure_budget.py   # l'essai

Environnement :
- `MESURE_BUDGET_DSN` : la base mesurée (la base locale si elle est vide). Elle n'est jamais affichée.
- `ESSAI_REF` ou `ESSAI_SUPABASE_URL` : la liste blanche d'une base distante.
Garde-fous : la prod est refusée, de même que toute base distante hors de la liste blanche, avant toute
connexion.
Codes de sortie : 0 p95 dans la borne pour les deux volumes, 1 p95 au-delà, 2 refus d'un garde-fou ou accès
impossible.
"""

import json
import math
import os
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any, Final, LiteralString
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import psycopg
from aligne_droits import (
    AlignmentError,
    allowed_refs_for_dsn,
    check_target_dsn,
    check_target_dsn_allowed,
)

BASE_LOCALE: Final = "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
APPELS: Final = 300
SEUIL_P95_MS: Final = 100.0
FACTEURS: Final = (1, 5)
MOIS_OUVERTS: Final = 12
# Par mois : 8 prélèvements, 2 virements, puis `facteur` fois 55 dépenses sur les postes et 10 à ne pas
# partager.
DEPENSES_SUR_LES_POSTES: Final = 55
DEPENSES_A_NE_PAS_PARTAGER: Final = 10
A_RANGER: Final = 4
PARIS: Final = ZoneInfo("Europe/Paris")
DUREE = re.compile(r"(Planning|Execution) Time: ([0-9.]+) ms")

# Le vecteur de la spec (1 062,40 € par mois) et deux postes ; le code d'un poste sert de clé de rangement.
CHARGES: Final = (
    ("Loyer", 1, "fixed", 60000, "month", None),
    ("Électricité", 1, "fixed", 12100, "month", None),
    ("Assurance habitation", 1, "fixed", 2640, "month", None),
    ("Internet", 2, "fixed", 3000, "month", None),
    ("Téléphone", 2, "fixed", 2500, "month", None),
    ("Eau", 1, "fixed", 6000, "month", None),
    ("Mutuelle", 5, "fixed", 12000, "month", None),
    ("Copropriété", 1, "fixed", 24000, "quarter", 1),
    ("Courses", 3, "post", 45000, "month", None),
    ("Sorties", 6, "post", 12000, "month", None),
)

REVENDIQUE: Final[LiteralString] = "select set_config('request.jwt.claims', %s, true)"
A_L_HEURE: Final[LiteralString] = "select set_config('popote.maintenant', %s, true)"
LIT_L_ETAT: Final[LiteralString] = "select public.budget_etat()"
EXPLIQUE_L_ETAT: Final[LiteralString] = "explain (analyze, buffers) select public.budget_etat()"

FOYER_ET_PERSONNES: Final[tuple[LiteralString, ...]] = (
    "insert into public.household (id, name) values (%(foyer)s, 'Mesure Budget')",
    """
    insert into auth.users (instance_id, id, aud, role, email, email_confirmed_at, created_at, updated_at)
    select '00000000-0000-0000-0000-000000000000', personne, 'authenticated', 'authenticated',
           'mesure-' || replace(personne::text, '-', '') || '@example.com', now(), now(), now()
      from unnest(array[%(sam)s, %(lea)s]::uuid[]) as personne
    """,
    """
    insert into public.user_profile (id, household_id, display_name)
    values (%(sam)s, %(foyer)s, 'Sam'), (%(lea)s, %(foyer)s, 'Léa')
    """,
)
REVENUS: Final[LiteralString] = """
    update public.budget_seat set income_cents = case person_id when %(sam)s then 260000 else 140000 end
     where household_id = %(foyer)s
"""
CHARGE: Final[LiteralString] = """
    insert into public.budget_charge (id, household_id, scope, label, natural_key, theme, nature,
                                      amount_cents, period, due_month)
    values (gen_random_uuid(), %(foyer)s, 'shared', %(label)s, lower(%(label)s), %(theme)s, %(nature)s,
            %(montant)s, %(periode)s, %(echeance)s)
"""
PREPARE: Final[LiteralString] = "select private.budget_prepare_les_virements(%s, %s, %s)"
OUVRE: Final[LiteralString] = "select private.budget_ouvre_le_mois(%s, %s, %s)"
OUVRE_LE_POINT: Final[LiteralString] = "select private.budget_ouvre_le_point(%s, %s, %s)"

# Paramètres : foyer, graine, sam, connexion, compte, debut (le premier mois), fin (le mois courant), facteur,
# aujourd_hui, maintenant (l'heure jouée de la mesure).
BANQUE: Final[tuple[LiteralString, ...]] = (
    """
    insert into public.budget_bank_connection (id, household_id, granted_by, account_use, aspsp_name,
                                               aspsp_country, state, valid_until, last_ok_read_at, created_at)
    values (%(connexion)s, %(foyer)s, %(sam)s, 'joint', 'Banque d''exemple', 'FR', 'connected',
            %(maintenant)s::timestamptz + interval '90 days',
            %(maintenant)s::timestamptz - interval '2 hours',
            %(debut)s::timestamptz - interval '20 days')
    """,
    """
    insert into public.budget_bank_account (id, connection_id, account_use, ordinal, last4, identity_hmac,
                                            kind, chosen)
    values (%(compte)s, %(connexion)s, 'joint', 0, '0001', sha256(convert_to(%(graine)s, 'UTF8')), 'CACC',
            true)
    """,
    """
    insert into public.budget_bank_read (id, connection_id, kind, with_psu, outcome, started_at, finished_at)
    select gen_random_uuid(), %(connexion)s, 'evening', false, 'ok', lu, lu + interval '7 seconds'
      from generate_series(%(debut)s::timestamptz, %(maintenant)s::timestamptz - interval '2 hours',
                           interval '12 hours') as lu
    """,
    """
    insert into public.budget_balance (account_id, balance_cents, pending_debit_cents, pending_charge_ids,
                                       balance_kind, read_at)
    values (%(compte)s, 182340, 0, '{}', 'ITBD', %(maintenant)s::timestamptz - interval '2 hours')
    """,
    # Les prélèvements des charges fixes, chacun le 5 de son mois (la copropriété, chaque trimestre).
    """
    insert into public.budget_operation (household_id, account_id, op_date, amount_cents, label, dedupe_key,
                                         state, label_kind, charge_id, counted_month, validated_at,
                                         validated_by)
    select %(foyer)s, %(compte)s, mois + 4, -c.amount_cents, 'PRLV SEPA ' || upper(c.label),
           sha256(convert_to(%(graine)s || ':prlv:' || c.id || ':' || mois, 'UTF8')), 'validated', 'fixed',
           c.id, mois, mois + 5, %(sam)s
      from (select g::date as mois from generate_series(%(debut)s::date, %(fin)s::date, '1 month') as g) as m
      join public.budget_charge c on c.household_id = %(foyer)s and c.nature = 'fixed'
     where (c.period = 'month' or extract(month from mois) %% 3 = 1) and mois + 4 < %(aujourd_hui)s::date
    """,
    # Les deux virements, le 2 de chaque mois, au montant préparé.
    """
    insert into public.budget_operation (household_id, account_id, op_date, amount_cents, label, dedupe_key,
                                         state, label_kind, transfer_seat_id, counted_month, validated_at,
                                         validated_by)
    select %(foyer)s, %(compte)s, t.month + 1, t.amount_cents, 'VIR SEPA ' || upper(p.display_name),
           sha256(convert_to(%(graine)s || ':vir:' || t.id, 'UTF8')), 'validated', 'transfer', t.seat_id,
           t.month, t.month + 2, %(sam)s
      from public.budget_transfer t
      join public.budget_seat s on s.id = t.seat_id
      join public.user_profile p on p.id = s.person_id
     where t.household_id = %(foyer)s and t.amount_cents > 0 and t.month + 1 < %(aujourd_hui)s::date
    """,
    # Les dépenses sur les postes, réparties sur le mois jusqu'à hier.
    """
    insert into public.budget_operation (household_id, account_id, op_date, amount_cents, label, dedupe_key,
                                         state, label_kind, charge_id, counted_month, validated_at,
                                         validated_by)
    select %(foyer)s, %(compte)s, jour, -(800 + (rang * 7919) %% 6000), 'CB COMMERCE ' || (rang %% 40),
           sha256(convert_to(%(graine)s || ':poste:' || jour || ':' || rang, 'UTF8')), 'validated', 'post',
           (array[courses.id, sorties.id])[1 + rang %% 4 / 3], date_trunc('month', jour)::date, jour + 1,
           %(sam)s
      from (select g::date as mois from generate_series(%(debut)s::date, %(fin)s::date, '1 month') as g) as m,
           generate_series(1, %(postes)s) as rang,
           lateral (select (mois + (rang * 28 / %(postes)s))::date as jour) as j,
           lateral (select id from public.budget_charge where household_id = %(foyer)s and label = 'Courses')
             as courses,
           lateral (select id from public.budget_charge where household_id = %(foyer)s and label = 'Sorties')
             as sorties
     where jour < %(aujourd_hui)s::date
    """,
    """
    insert into public.budget_operation (household_id, account_id, op_date, amount_cents, label, dedupe_key,
                                         state, label_kind, counted_month, validated_at, validated_by)
    select %(foyer)s, %(compte)s, jour, -(500 + (rang * 4231) %% 3000), 'CB BOUTIQUE ' || (rang %% 15),
           sha256(convert_to(%(graine)s || ':a-soi:' || jour || ':' || rang, 'UTF8')), 'validated',
           'not_shared', date_trunc('month', jour)::date, jour + 1, %(sam)s
      from (select g::date as mois from generate_series(%(debut)s::date, %(fin)s::date, '1 month') as g) as m,
           generate_series(1, %(a_soi)s) as rang,
           lateral (select (mois + (rang * 27 / %(a_soi)s))::date as jour) as j
     where jour < %(aujourd_hui)s::date
    """,
    # Les quatre dernières dépenses attendent qu'on les range (le 1er, elles sont du mois dernier).
    """
    update public.budget_operation set state = 'to_tell', label_kind = null, charge_id = null,
                                       counted_month = null, validated_at = null, validated_by = null
     where id in (select id from public.budget_operation
                   where household_id = %(foyer)s and label_kind in ('post', 'not_shared')
                   order by op_date desc, id limit %(a_ranger)s)
    """,
    "analyze public.budget_operation, public.budget_bank_read, public.budget_transfer, public.budget_month,"
    " public.budget_month_line, public.budget_charge, public.budget_review",
)

COMPTE_LE_VOLUME: Final[LiteralString] = """
    select (select count(*) from public.budget_operation where household_id = %(foyer)s),
           (select count(*) from public.budget_month where household_id = %(foyer)s),
           (select count(*) from public.budget_charge where household_id = %(foyer)s),
           (select count(*) from public.budget_bank_read where connection_id = %(connexion)s),
           (select count(*) from public.budget_operation where household_id = %(foyer)s and state = 'to_tell')
"""


class EtatVide(Exception):
    pass


@dataclass(frozen=True)
class Volume:
    operations: int
    mois: int
    charges: int
    lectures: int
    a_ranger: int


@dataclass(frozen=True)
class Resultat:
    foyer: UUID
    volume: Volume
    etat: Mapping[str, Any]
    durees_ms: tuple[float, ...]
    plan_le_plus_lent: str

    def centile(self, rang: int) -> float:
        """Le centile au rang le plus proche : une durée vraiment mesurée, jamais une interpolation."""
        triees = sorted(self.durees_ms)
        return triees[math.ceil(rang / 100 * len(triees)) - 1]


def mesure(connexion: psycopg.Connection[Any], facteur: int, maintenant: datetime) -> Resultat:
    """Charge le foyer tel qu'il est à `maintenant`, y lit B1, puis annule tout.

    La base ressort telle qu'elle était entrée.
    """
    with connexion.transaction(force_rollback=True):
        connexion.execute("set local statement_timeout = '60s'; set local lock_timeout = '5s'")
        parametres = pose_un_an_de_budget(connexion, facteur, maintenant)
        compte = connexion.execute(COMPTE_LE_VOLUME, parametres).fetchone()
        assert compte is not None  # noqa: S101  # un `select` sans `from` rend une ligne
        volume = Volume(*compte)
        _comme(connexion, parametres["sam"])
        etat = connexion.execute(LIT_L_ETAT).fetchone()
        if etat is None or etat[0] is None:
            raise EtatVide("l'état du budget de Sam est vide : la mesure ne mesurerait rien")
        plans = [_explique(connexion) for _ in range(APPELS)]
    _, plan_le_plus_lent = max(plans, key=lambda plan: plan[0])
    return Resultat(
        foyer=parametres["foyer"],
        volume=volume,
        etat=etat[0],
        durees_ms=tuple(duree for duree, _ in plans),
        plan_le_plus_lent=plan_le_plus_lent,
    )


def pose_un_an_de_budget(
    connexion: psycopg.Connection[Any], facteur: int, maintenant: datetime
) -> dict[str, Any]:
    """Un foyer et l'année de budget qu'il a vécue jusqu'à `maintenant`, dans la transaction ouverte.

    Rend les paramètres du chargement : le foyer, Sam et Léa y sont.
    """
    foyer, sam, lea = uuid4(), uuid4(), uuid4()
    aujourd_hui = maintenant.astimezone(PARIS).date()
    fin = aujourd_hui.replace(day=1)
    debut = _mois_plus(fin, -(MOIS_OUVERTS - 1))
    parametres = {
        "foyer": foyer, "graine": str(foyer), "sam": sam, "lea": lea, "connexion": uuid4(), "compte": uuid4(),
        "debut": debut, "fin": fin, "aujourd_hui": aujourd_hui, "maintenant": maintenant,
        "a_ranger": A_RANGER,
        "postes": DEPENSES_SUR_LES_POSTES * facteur, "a_soi": DEPENSES_A_NE_PAS_PARTAGER * facteur,
    }  # fmt: skip
    for instruction in FOYER_ET_PERSONNES:
        connexion.execute(instruction, parametres)
    _pose_le_budget(connexion, parametres, pose_le=_a_paris(_mois_plus(debut, -1), 10))
    _ouvre_les_mois(connexion, foyer, debut, fin, aujourd_hui)
    connexion.execute(A_L_HEURE, (maintenant.isoformat(),))
    for instruction in BANQUE:
        connexion.execute(instruction, parametres)
    _valide_les_points(connexion, foyer, debut, fin)
    return parametres


def _pose_le_budget(
    connexion: psycopg.Connection[Any], parametres: Mapping[str, Any], pose_le: datetime
) -> None:
    """Sam démarre, pose revenus et charges, choisit « selon les revenus » et valide ; Léa accepte."""
    foyer, sam, lea = parametres["foyer"], parametres["sam"], parametres["lea"]
    connexion.execute(A_L_HEURE, (pose_le.isoformat(),))
    _appelle(connexion, sam, "select public.budget_demarre()")
    connexion.execute("select set_config('popote.budget_accord', 'on', true)")
    connexion.execute(REVENUS, parametres)
    for label, theme, nature, montant, periode, echeance in CHARGES:
        connexion.execute(
            CHARGE,
            {"foyer": foyer, "label": label, "theme": theme, "nature": nature, "montant": montant,
             "periode": periode, "echeance": echeance},
        )  # fmt: skip
    connexion.execute("select set_config('popote.budget_accord', '', true)")
    _appelle(
        connexion,
        sam,
        "select public.budget_choisit_le_partage(%s, 'income', null)",
        _version(connexion, foyer),
    )
    resultat = _appelle(
        connexion, sam, "select public.budget_valide_le_budget(%s)", _version(connexion, foyer)
    )
    connexion.execute(A_L_HEURE, ((pose_le + timedelta(days=2)).isoformat(),))
    _appelle(connexion, lea, "select public.budget_accepte(%s)", resultat["plan_version"])


def _ouvre_les_mois(
    connexion: psycopg.Connection[Any], foyer: UUID, debut: date, fin: date, aujourd_hui: date
) -> None:
    """Chaque mois préparé le jour dit du mois d'avant, puis ouvert le 1er.

    Les virements d'un mois passé sont reçus le 2, comme leur opération.
    """
    mois = debut
    while mois <= fin:
        precedent = _mois_plus(mois, -1)
        # Le jour de préparation (`public.budget_jour_de_preparation`) : le 29, ou le dernier jour de février.
        prepare_le = _a_paris(precedent, min(29, (mois - timedelta(days=1)).day), time(0, 5))
        connexion.execute(A_L_HEURE, (prepare_le.isoformat(),))
        connexion.execute(PREPARE, (foyer, mois, prepare_le))
        ouvre_le = _a_paris(mois, 1, time(8))
        connexion.execute(A_L_HEURE, (ouvre_le.isoformat(),))
        connexion.execute(OUVRE, (foyer, mois, ouvre_le))
        mois = _mois_plus(mois, 1)
    connexion.execute("select private.budget_autorise('reception', true)")
    connexion.execute(
        "update public.budget_transfer set received_cents = amount_cents, received_on = month + 1"
        " where household_id = %s and month + 1 < %s",
        (foyer, aujourd_hui),
    )
    connexion.execute("select private.budget_autorise('reception', false)")


def _valide_les_points(connexion: psycopg.Connection[Any], foyer: UUID, debut: date, fin: date) -> None:
    """Le point de chaque mois passé ouvert le 1er suivant ; tous validés sauf le dernier."""
    mois = debut
    while mois < fin:
        connexion.execute(OUVRE_LE_POINT, (foyer, mois, _a_paris(_mois_plus(mois, 1), 1, time(8))))
        mois = _mois_plus(mois, 1)
    connexion.execute(
        "update public.budget_review r set validated_at = r.opened_at + interval '2 days',"
        " validated_by_seat_id = (select id from public.budget_seat where household_id = r.household_id"
        " and slot = 1), figures_read_at = r.opened_at"
        " where r.household_id = %s and r.month < %s",
        (foyer, _mois_plus(fin, -1)),
    )


def _comme(connexion: psycopg.Connection[Any], personne: UUID) -> None:
    connexion.execute("reset role")
    connexion.execute(REVENDIQUE, (json.dumps({"sub": str(personne), "role": "authenticated"}),))
    connexion.execute("set local role authenticated")


def _appelle(connexion: psycopg.Connection[Any], personne: UUID, texte: LiteralString, *valeurs: Any) -> Any:
    _comme(connexion, personne)
    ligne = connexion.execute(texte, valeurs).fetchone()
    connexion.execute("reset role")
    if ligne is None or ligne[0].get("status") != "ok":
        raise EtatVide(f"le budget ne se pose pas : {ligne[0] if ligne else None}")
    return ligne[0]


def _version(connexion: psycopg.Connection[Any], foyer: UUID) -> int:
    ligne = connexion.execute(
        "select version from public.budget_plan where household_id = %s", (foyer,)
    ).fetchone()
    assert ligne is not None  # noqa: S101  # le plan vient d'être démarré
    return int(ligne[0])


def _mois_plus(mois: date, decalage: int) -> date:
    rang = mois.year * 12 + mois.month - 1 + decalage
    return date(rang // 12, rang % 12 + 1, 1)


def _a_paris(mois: date, jour: int, heure: time = time(10)) -> datetime:
    return datetime.combine(mois.replace(day=jour), heure, PARIS)


def _explique(connexion: psycopg.Connection[Any]) -> tuple[float, str]:
    plan = "\n".join(str(ligne[0]) for ligne in connexion.execute(EXPLIQUE_L_ETAT))
    return sum(float(duree) for _, duree in DUREE.findall(plan)), plan


def main() -> int:
    dsn = os.environ.get("MESURE_BUDGET_DSN") or BASE_LOCALE
    try:
        check_target_dsn(dsn)
        check_target_dsn_allowed(dsn, allowed_refs_for_dsn())
    except AlignmentError as refus:
        print(f"refusé : {refus}", file=sys.stderr)
        return 2
    try:
        # Pas d'instruction préparée : le pooler (mode transaction) change de serveur entre deux transactions.
        with psycopg.connect(dsn, prepare_threshold=None, connect_timeout=15) as connexion:
            maintenant = datetime.now(PARIS)
            resultats = [mesure(connexion, facteur, maintenant) for facteur in FACTEURS]
    except EtatVide as erreur:
        print(f"mesure impossible : {erreur}", file=sys.stderr)
        return 2
    except psycopg.Error as erreur:
        # Ni le message ni la cause : celui d'une connexion refusée cite l'hôte et l'utilisateur.
        print(f"accès impossible : {type(erreur).__name__} {erreur.sqlstate or ''}", file=sys.stderr)
        return 2
    for resultat in resultats:
        print(
            f"{len(resultat.durees_ms)} appels ; {resultat.volume} ; p50 {resultat.centile(50):.1f} ms, "
            f"p95 {resultat.centile(95):.1f} ms, p99 {resultat.centile(99):.1f} ms (borne du p95 : "
            f"{SEUIL_P95_MS:.0f} ms)"
        )
    print("Plan de l'appel le plus lent :")
    print(max(resultats, key=lambda resultat: max(resultat.durees_ms)).plan_le_plus_lent)
    return 0 if all(resultat.centile(95) <= SEUIL_P95_MS for resultat in resultats) else 1


if __name__ == "__main__":
    sys.exit(main())
