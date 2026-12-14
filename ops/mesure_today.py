#!/usr/bin/env python3
"""Mesure le p95 de `public.aujourdhui_etat` sur un foyer d'un an d'historique (plan « Aujourd'hui », A6d).

La preuve se fait sur l'essai : la borne est de 100 ms côté base. `tests/integration/test_today_perf.py`
rejoue la même mesure en local, à chaque CI. Le script ne tourne pas en CI contre l'essai.

Tout se passe dans une transaction, toujours annulée : rien ne reste, ni le foyer, ni ses personnes, ni
les statistiques de `analyze`.
1. Le chargement : un foyer de deux personnes, Sam et Léa. Il porte 365 jours de dîners mangés (730 cases,
   1 460 extras, 360 barquettes mangées, 20 jetées) et les 365 saisies de Sam. S'y ajoutent la journée en
   cours (le repas prévu de Sam et le même plat mangé par Léa), 6 repas à venir et 22 barquettes vivantes,
   dont 2 décongelées et échues.
2. La mesure : 300 appels de `public.aujourdhui_etat`, sous le rôle `authenticated`, avec la revendication
   de Sam, chacun dans `explain (analyze, buffers)`. La durée d'un appel est mesurée par la base :
   planification plus exécution, sans le trajet réseau.
3. La sortie : p50, p95 et p99 (rang le plus proche), puis le plan de l'appel le plus lent. Ce plan ne
   montre que l'appel (durée et pages lues) : une fonction `security definer` ne se déplie pas.
`mesure(..., voisins=n)` ajoute n autres foyers dont les lignes remplissent les tables lues : le test
compte, table par table, les lignes qu'un appel lit parmi peu et parmi plus de voisins (une lecture qui
parcourt toute une table grandit avec eux). Des lignes et non des pages : le compte des pages suit le plan
choisi (un parcours d'index et un bitmap sur les mêmes lignes du foyer vont de 17 à 368 accès), celui des
lignes suit ce qui est lu.

Usage :
    uv run python ops/mesure_today.py      # la base locale
    set -a; . ~/.config/popote/secrets.env; set +a
    MESURE_TODAY_DSN="$ESSAI_DSN" uv run python ops/mesure_today.py   # l'essai

Environnement :
- `MESURE_TODAY_DSN` : la base mesurée (la base locale si la variable est vide). Elle n'est jamais affichée.
- `ESSAI_REF` ou `ESSAI_SUPABASE_URL` : la liste blanche d'une base distante.
Garde-fous : la prod est refusée, de même que toute base distante hors de la liste blanche, avant toute
connexion.
Codes de sortie : 0 p95 dans la borne, 1 p95 au-delà, 2 refus d'un garde-fou ou accès impossible.
"""

import json
import math
import os
import re
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Final, LiteralString
from uuid import UUID, uuid4

import psycopg
from aligne_droits import (
    AlignmentError,
    allowed_refs_for_dsn,
    check_target_dsn,
    check_target_dsn_allowed,
)

from popote_api.domain.moment import REPAS_BASE, moment_de

BASE_LOCALE: Final = "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
APPELS: Final = 300
SEUIL_P95_MS: Final = 100.0
JOURS_D_HISTORIQUE: Final = 365
DUREE = re.compile(r"(Planning|Execution) Time: ([0-9.]+) ms")

# Les identifiants dérivent de la graine, le foyer en texte (`md5(graine || ...)::uuid`) : les lignes se
# relient sans table de passage. Paramètres : foyer, graine, sam, lea, jour (le jour de Paris), repas (le
# repas en cours, code de la base), historique (le nombre de jours passés).
CHARGEMENT: Final[tuple[LiteralString, ...]] = (
    "insert into public.household (id, name) values (%(foyer)s, 'Mesure Aujourd''hui')",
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
    """
    insert into public.nutrition_target
      (user_profile_id, household_id, kcal, protein_g, fiber_g, carb_g, fat_g)
    values (%(sam)s, %(foyer)s, 2000, 120, 30, 250, 70), (%(lea)s, %(foyer)s, 1800, 90, 30, 220, 60)
    """,
    """
    insert into public.recipe (id, owner_household_id, origin, visibility, title)
    select md5(%(graine)s || ':recette:' || n)::uuid, %(foyer)s, 'manuelle', 'privee', 'Plat ' || n
      from generate_series(0, 7) as n
    """,
    # Les barquettes des 180 derniers jours, une par personne et par jour : le dîner les mange plus bas.
    """
    insert into public.portion (id, household_id, recipe_id, label, grams, kcal, protein_g, fiber_g, carb_g,
                                fat_g, prepared_at, expires_at)
    select md5(%(graine)s || ':part:' || jour || ':' || personne)::uuid, %(foyer)s,
           md5(%(graine)s || ':recette:' || jour %% 8)::uuid, 'Plat ' || jour %% 8, 340, 480, 31, 5, 40, 15,
           %(jour)s::date - jour - 1, %(jour)s::date - jour + 3
      from generate_series(1, 180) as jour, generate_series(0, 1) as personne
    """,
    """
    insert into public.portion (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g, state,
                                prepared_at, expires_at)
    select %(foyer)s, 'Plat jeté ' || n, 340, 480, 31, 5, 40, 15, 'jetee',
           %(jour)s::date - 10 * n, %(jour)s::date - 10 * n + 4
      from generate_series(1, 20) as n
    """,
    # Les barquettes vivantes : 1 à 12 au frigo, 13 à 20 au congélateur, 21 et 22 décongelées et échues. Les
    # deux premières sont du même plat : l'une est prévue pour Sam, l'autre mangée par Léa.
    """
    insert into public.portion (id, household_id, recipe_id, label, grams, kcal, protein_g, fiber_g, carb_g,
                                fat_g, location, state, frozen_at, expires_at, due_on)
    select md5(%(graine)s || ':vivante:' || n)::uuid, %(foyer)s,
           md5(%(graine)s || ':recette:' || plat)::uuid, 'Plat ' || plat, 340, 480, 31, 5, 40, 15,
           case when n between 13 and 20 then 'congelateur' else 'frigo' end,
           case when n > 20 then 'decongelee' else 'au_frais' end,
           case when n between 13 and 20 then now() - interval '10 days' end,
           case when n <= 20 then now() + interval '3 days' end, case when n > 20 then %(jour)s::date end
      from generate_series(1, 22) as n, lateral (select greatest(n, 2) %% 8) as choix (plat)
    """,
    """
    insert into public.meal_slot (id, household_id, user_profile_id, day, meal, state, portion_id, eaten_at)
    select md5(%(graine)s || ':case:' || jour || ':' || personne)::uuid, %(foyer)s,
           case personne when 0 then %(sam)s::uuid else %(lea)s::uuid end, %(jour)s::date - jour, 'diner',
           'mange',
           case when jour <= 180 then md5(%(graine)s || ':part:' || jour || ':' || personne)::uuid end,
           (%(jour)s::date - jour + time '20:00') at time zone 'Europe/Paris'
      from generate_series(1, %(historique)s) as jour, generate_series(0, 1) as personne
    """,
    """
    insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id, eaten_at)
    values (%(foyer)s, %(sam)s, %(jour)s, %(repas)s, 'prevu', md5(%(graine)s || ':vivante:1')::uuid, null),
           (%(foyer)s, %(lea)s, %(jour)s, %(repas)s, 'mange', md5(%(graine)s || ':vivante:2')::uuid, now())
    """,
    """
    insert into public.meal_slot (household_id, user_profile_id, day, meal, state, portion_id)
    select %(foyer)s, %(sam)s, %(jour)s::date + jour, 'diner', 'prevu',
           md5(%(graine)s || ':vivante:' || jour + 2)::uuid
      from generate_series(1, 6) as jour
    """,
    """
    insert into public.meal_extra (id, household_id, meal_slot_id, label, grams, kcal, protein_g, fiber_g,
                                   carb_g, fat_g, planifie)
    select md5(%(graine)s || ':extra:' || jour || ':' || personne || ':' || rang)::uuid, %(foyer)s,
           md5(%(graine)s || ':case:' || jour || ':' || personne)::uuid,
           case rang when 0 then 'Yaourt' else 'Pain' end, 100, 90, 4, 1, 12, 3, false
      from generate_series(1, %(historique)s) as jour, generate_series(0, 1) as personne,
           generate_series(0, 1) as rang
    """,
    """
    insert into public.meal_entry (id, household_id, person_id, day, meal, kind, portion_id, finalisee,
                                   contenu, created_at)
    select md5(%(graine)s || ':saisie:' || jour)::uuid, %(foyer)s, %(sam)s, %(jour)s::date - jour, 'diner',
           'meal', case when jour <= 180 then md5(%(graine)s || ':part:' || jour || ':0')::uuid end, true,
           sha256(convert_to(%(graine)s || ':saisie:' || jour, 'UTF8')),
           (%(jour)s::date - jour + time '20:00') at time zone 'Europe/Paris'
      from generate_series(1, %(historique)s) as jour
    """,
    """
    insert into public.meal_entry_line (entry_id, extra_id, estimated, item_index)
    select md5(%(graine)s || ':saisie:' || jour)::uuid,
           md5(%(graine)s || ':extra:' || jour || ':0:' || rang)::uuid, false, rang
      from generate_series(1, %(historique)s) as jour, generate_series(0, 1) as rang
    """,
    # Sans statistiques, le planificateur jugerait des tables vides ; elles s'annulent avec la transaction.
    "analyze public.portion, public.meal_slot, public.meal_extra, public.meal_entry, public.meal_entry_line",
)

# Un voisin : un autre foyer, dont les cases, les extras et les barquettes remplissent les tables que
# l'écran lit. Une lecture qui parcourt une table entière grandit avec eux, quand celle qui suit un index ne
# bouge pas. Paramètres : voisin (le foyer), voisine (sa personne), graine_voisine, jour, lignes_voisines.
# Le chargement, joué après, en refait les statistiques.
VOISINAGE: Final[tuple[LiteralString, ...]] = (
    "insert into public.household (id, name) values (%(voisin)s, 'Mesure, les voisins')",
    """
    insert into auth.users (instance_id, id, aud, role, email, email_confirmed_at, created_at, updated_at)
    values ('00000000-0000-0000-0000-000000000000', %(voisine)s, 'authenticated', 'authenticated',
            'mesure-' || replace(%(voisine)s::text, '-', '') || '@example.com', now(), now(), now())
    """,
    """
    insert into public.user_profile (id, household_id, display_name)
    values (%(voisine)s, %(voisin)s, 'Voisine')
    """,
    """
    insert into public.meal_slot (id, household_id, user_profile_id, day, meal, state)
    select md5(%(graine_voisine)s || ':case:' || jour)::uuid, %(voisin)s, %(voisine)s, %(jour)s::date - jour,
           'diner', 'saute'
      from generate_series(1, 365) as jour
    """,
    """
    insert into public.meal_extra (household_id, meal_slot_id, label, kcal, planifie)
    select %(voisin)s, md5(%(graine_voisine)s || ':case:' || 1 + n %% 365)::uuid, 'Pain', 90, n %% 2 = 0
      from generate_series(1, %(lignes_voisines)s) as n
    """,
    """
    insert into public.portion (household_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g, state,
                                prepared_at, expires_at)
    select %(voisin)s, 'Plat voisin', 340, 480, 31, 5, 40, 15, 'jetee', %(jour)s::date - n %% 365,
           %(jour)s::date - n %% 365 + 4
      from generate_series(1, %(lignes_voisines)s) as n
    """,
)
LIGNES_VOISINES: Final = 2000

COMPTE_LE_VOLUME: Final[LiteralString] = """
    select (select count(*) from public.meal_slot where household_id = %(foyer)s),
           (select count(*) from public.meal_extra where household_id = %(foyer)s),
           (select count(*) from public.portion where household_id = %(foyer)s),
           (select count(*) from public.meal_entry where household_id = %(foyer)s)
"""
REVENDIQUE: Final[LiteralString] = "select set_config('request.jwt.claims', %s, true)"
LIT_L_ECRAN: Final[LiteralString] = "select public.aujourdhui_etat(%s, %s)"
# Les compteurs de la transaction en cours, lus sans attendre leur envoi aux statistiques communes.
LIGNES_LUES_PAR_TABLE: Final[LiteralString] = """
    select relname, seq_tup_read + coalesce(idx_tup_fetch, 0)
      from pg_stat_xact_user_tables
     where schemaname = 'public'
"""
EXPLIQUE_L_ECRAN: Final[LiteralString] = "explain (analyze, buffers) select public.aujourdhui_etat(%s, %s)"


class EcranVide(Exception):
    pass


@dataclass(frozen=True)
class Volume:
    cases: int
    extras: int
    parts: int
    saisies: int


@dataclass(frozen=True)
class Resultat:
    foyer: UUID
    volume: Volume
    ecran: Mapping[str, Any]
    durees_ms: tuple[float, ...]
    lignes_lues: Mapping[str, int]
    plan_le_plus_lent: str

    def centile(self, rang: int) -> float:
        """Le centile au rang le plus proche : une durée vraiment mesurée, jamais une interpolation."""
        triees = sorted(self.durees_ms)
        return triees[math.ceil(rang / 100 * len(triees)) - 1]


def mesure(
    connexion: psycopg.Connection[Any], maintenant: datetime, *, voisins: int = 0, appels: int = APPELS
) -> Resultat:
    """Charge le foyer (parmi `voisins` autres), mesure, puis annule tout : la base ressort telle qu'elle
    était entrée."""
    moment = moment_de(maintenant)
    repas = REPAS_BASE[moment.meal]
    foyer, sam, lea = uuid4(), uuid4(), uuid4()
    parametres = {
        "foyer": foyer,
        "graine": str(foyer),
        "sam": sam,
        "lea": lea,
        "jour": moment.day,
        "repas": repas,
        "historique": JOURS_D_HISTORIQUE,
    }
    with connexion.transaction(force_rollback=True):
        connexion.execute("set local statement_timeout = '30s'; set local lock_timeout = '5s'")
        for _ in range(voisins):
            voisin = uuid4()
            du_voisin = {
                "voisin": voisin,
                "voisine": uuid4(),
                "graine_voisine": str(voisin),
                "jour": moment.day,
                "lignes_voisines": LIGNES_VOISINES,
            }
            for instruction in VOISINAGE:
                connexion.execute(instruction, du_voisin)
        for instruction in CHARGEMENT:
            connexion.execute(instruction, parametres)
        compte = connexion.execute(COMPTE_LE_VOLUME, parametres).fetchone()
        assert compte is not None  # noqa: S101  # un `select` sans `from` rend une ligne
        volume = Volume(*compte)
        connexion.execute("set local role authenticated")
        connexion.execute(REVENDIQUE, (json.dumps({"sub": str(sam), "role": "authenticated"}),))
        ligne = connexion.execute(LIT_L_ECRAN, (moment.day, repas)).fetchone()
        if ligne is None or ligne[0] is None:
            raise EcranVide("l'écran de Sam est vide : la mesure ne mesurerait rien")
        avant = _lignes_lues(connexion)
        connexion.execute(LIT_L_ECRAN, (moment.day, repas))
        apres = _lignes_lues(connexion)
        plans = [_explique(connexion, moment.day, repas) for _ in range(appels)]
    _, plan_le_plus_lent = max(plans, key=lambda plan: plan[0])
    return Resultat(
        foyer=foyer,
        volume=volume,
        ecran=ligne[0],
        durees_ms=tuple(duree for duree, _ in plans),
        lignes_lues={table: lues - avant.get(table, 0) for table, lues in apres.items()},
        plan_le_plus_lent=plan_le_plus_lent,
    )


def _lignes_lues(connexion: psycopg.Connection[Any]) -> dict[str, int]:
    return {table: int(lues) for table, lues in connexion.execute(LIGNES_LUES_PAR_TABLE)}


def _explique(connexion: psycopg.Connection[Any], jour: object, repas: str) -> tuple[float, str]:
    plan = "\n".join(str(ligne[0]) for ligne in connexion.execute(EXPLIQUE_L_ECRAN, (jour, repas)))
    return sum(float(duree) for _, duree in DUREE.findall(plan)), plan


def main() -> int:
    dsn = os.environ.get("MESURE_TODAY_DSN") or BASE_LOCALE
    try:
        check_target_dsn(dsn)
        check_target_dsn_allowed(dsn, allowed_refs_for_dsn())
    except AlignmentError as refus:
        print(f"refusé : {refus}", file=sys.stderr)
        return 2
    try:
        # Pas d'instruction préparée : le pooler (mode transaction) change de serveur entre deux transactions.
        with psycopg.connect(dsn, prepare_threshold=None, connect_timeout=15) as connexion:
            resultat = mesure(connexion, datetime.now(UTC))
    except EcranVide as erreur:
        print(f"mesure impossible : {erreur}", file=sys.stderr)
        return 2
    except psycopg.Error as erreur:
        # Ni le message ni la cause : celui d'une connexion refusée cite l'hôte et l'utilisateur.
        print(f"accès impossible : {type(erreur).__name__} {erreur.sqlstate or ''}", file=sys.stderr)
        return 2
    print(
        f"{len(resultat.durees_ms)} appels ; {resultat.volume} ; p50 {resultat.centile(50):.1f} ms, "
        f"p95 {resultat.centile(95):.1f} ms, p99 {resultat.centile(99):.1f} ms (borne du p95 : "
        f"{SEUIL_P95_MS:.0f} ms)"
    )
    print("Plan de l'appel le plus lent :")
    print(resultat.plan_le_plus_lent)
    return 0 if resultat.centile(95) <= SEUIL_P95_MS else 1


if __name__ == "__main__":
    sys.exit(main())
