#!/usr/bin/env python3
"""Mesure le p95 de `public.etat_des_reglages` sur un foyer de trois ans (plan Foyer et réglages, G23b).

La preuve se fait sur l'essai : la borne est de 100 ms côté base. `tests/integration/test_reglages_perf.py`
rejoue la même mesure en local, à chaque CI. Le script ne tourne pas en CI contre l'essai.

Tout se passe dans une transaction, toujours annulée : rien ne reste, ni le foyer, ni ses personnes, ni
les statistiques de `analyze`.
1. Le chargement : un foyer de deux personnes, Sam et Léa, et trois ans de vie que l'écran ne lit pas mais
   qu'une lecture mal bornée paierait : 2 200 cases mangées, 6 000 extras, 400 observations de durée, 300
   habitudes. Et ce qu'il lit : 37 objectifs datés de Sam (un par mois, le dernier en attente), sa cuisine
   (quatre appareils, un complément), 40 signalements (35 fermés, 3 reçus, 1 vu, 1 réparé pas encore vu) et
   six sessions, dont cinq abonnées aux notifications (la première est celle de la mesure).
2. La mesure : 200 appels de `public.etat_des_reglages`, sous le rôle `authenticated`, avec la revendication
   de Sam, chacun dans `explain (analyze, buffers)`. La durée d'un appel est mesurée par la base :
   planification plus exécution, sans le trajet réseau.
3. La sortie : p50, p95 et p99 (rang le plus proche), puis le plan de l'appel le plus lent. Ce plan ne
   montre que l'appel (durée et pages lues) : une fonction `security definer` ne se déplie pas.

Usage :
    uv run python ops/mesure_reglages.py      # la base locale
    set -a; . ~/.config/popote/secrets.env; set +a
    MESURE_REGLAGES_DSN="$ESSAI_DSN" uv run python ops/mesure_reglages.py   # l'essai

Environnement :
- `MESURE_REGLAGES_DSN` : la base mesurée (la base locale si elle est vide). Elle n'est jamais affichée.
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
from typing import Any, Final, LiteralString
from uuid import UUID, uuid4

import psycopg
from aligne_droits import (
    AlignmentError,
    allowed_refs_for_dsn,
    check_target_dsn,
    check_target_dsn_allowed,
)

BASE_LOCALE: Final = "postgresql://postgres:postgres@127.0.0.1:54322/postgres"
APPELS: Final = 200
SEUIL_P95_MS: Final = 100.0
DUREE = re.compile(r"(Planning|Execution) Time: ([0-9.]+) ms")

# Les identifiants dérivent de la graine, le foyer en texte (`md5(graine || ...)::uuid`) : les lignes se
# relient sans table de passage. Paramètres : foyer, graine, sam, lea, session (celle de la mesure).
CHARGEMENT: Final[tuple[LiteralString, ...]] = (
    "insert into public.household (id, name) values (%(foyer)s, 'Mesure Réglages')",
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
    # Un objectif par mois depuis trois ans, puis un changement qui prendra effet demain. Demain se compte à
    # Paris, comme la lecture (0302) : de 23 h à minuit UTC, le minuit UTC qui vient est déjà passé à Paris.
    """
    insert into public.nutrition_target
      (user_profile_id, household_id, kcal, protein_g, fiber_g, carb_g, fat_g, valid_from)
    select %(sam)s, %(foyer)s, 2000 + 10 * mois, 120, 30, 250, 70, now() - make_interval(months => mois)
      from generate_series(1, 36) as mois
    union all
    select %(sam)s, %(foyer)s, 2200, 150, 30, 250, 70,
           ((now() at time zone 'Europe/Paris')::date + 1)::timestamp at time zone 'Europe/Paris'
    """,
    """
    insert into public.meal_slot (id, household_id, user_profile_id, day, meal, state, eaten_at)
    select md5(%(graine)s || ':case:' || jour || ':' || personne)::uuid, %(foyer)s,
           case personne when 0 then %(sam)s::uuid else %(lea)s::uuid end, current_date - jour, 'diner',
           'mange', (current_date - jour + time '20:00') at time zone 'Europe/Paris'
      from generate_series(1, 1100) as jour, generate_series(0, 1) as personne
    """,
    """
    insert into public.meal_extra (household_id, meal_slot_id, label, grams, kcal, protein_g, fiber_g, carb_g,
                                   fat_g, planifie)
    select %(foyer)s, md5(%(graine)s || ':case:' || jour || ':' || personne)::uuid, 'Extra ' || rang, 100, 90,
           4, 1, 12, 3, false
      from generate_series(1, 1000) as jour, generate_series(0, 1) as personne, generate_series(0, 2) as rang
    """,
    """
    insert into public.duration_observation (household_id, verb, planned_min, actual_min, observed_at)
    select %(foyer)s, 'cuire', 30, 25 + n %% 10, now() - make_interval(days => n * 2)
      from generate_series(1, 400) as n
    """,
    """
    insert into public.habit (id, household_id, person_id, name)
    select md5(%(graine)s || ':habitude:' || n)::uuid, %(foyer)s, %(sam)s, 'Habitude ' || n
      from generate_series(1, 300) as n
    """,
    """
    insert into public.aliment (id, household_id, label, kcal_100g, protein_100g, unite, unite_g)
    values (md5(%(graine)s || ':skyr')::uuid, %(foyer)s, 'Skyr', 60, 11, 'g', 1)
    """,
    """
    insert into public.household_kitchen (household_id, supplement_food_id)
    values (%(foyer)s, md5(%(graine)s || ':skyr')::uuid)
    """,
    """
    insert into public.household_appliance (household_id, appliance_code, capacity)
    select %(foyer)s, code, 2 from public.appliance_catalog order by code limit 4
    """,
    """
    insert into public.bug_report (id, person_id, text, screen, app_version, device_os, device_browser, state,
                                   state_at, created_at)
    select md5(%(graine)s || ':signalement:' || n)::uuid, %(sam)s, 'Le minuteur n''a pas sonné.', 'cuisine',
           '1.0.0', 'Linux', 'Firefox',
           case when n <= 35 then 'closed' when n <= 38 then 'received' when n = 39 then 'seen'
                else 'fixed' end,
           now() - make_interval(days => 40 - n), now() - make_interval(days => 41 - n)
      from generate_series(1, 40) as n
    """,
    # Six sessions de Sam, la première celle de la mesure ; les cinq premières sont abonnées.
    """
    insert into public.login_session (id, token_hash, person_id)
    select case n when 1 then %(session)s::uuid else md5(%(graine)s || ':session:' || n)::uuid end,
           sha256(convert_to(%(graine)s || ':session:' || n, 'UTF8')), %(sam)s
      from generate_series(1, 6) as n
    """,
    """
    insert into public.push_subscription (person_id, session_id, endpoint, endpoint_sha256, p256dh, auth)
    select %(sam)s, s.id, 'https://push.example.test/send/' || s.id, sha256(convert_to(s.id::text, 'UTF8')),
           repeat('Z', 87), repeat('A', 22)
      from public.login_session s
     where s.person_id = %(sam)s and s.id <> md5(%(graine)s || ':session:6')::uuid
    """,
    # Sans statistiques, le planificateur jugerait des tables vides ; elles s'annulent avec la transaction.
    "analyze public.nutrition_target, public.user_profile, public.bug_report, public.push_subscription,"
    " public.login_session, public.household_appliance, public.household_kitchen",
)

COMPTE_LE_VOLUME: Final[LiteralString] = """
    select (select count(*) from public.meal_slot where household_id = %(foyer)s),
           (select count(*) from public.meal_extra where household_id = %(foyer)s),
           (select count(*) from public.duration_observation where household_id = %(foyer)s),
           (select count(*) from public.habit where household_id = %(foyer)s),
           (select count(*) from public.bug_report where person_id = %(sam)s)
"""
REVENDIQUE: Final[LiteralString] = "select set_config('request.jwt.claims', %s, true)"
LIT_LES_REGLAGES: Final[LiteralString] = "select public.etat_des_reglages(%s)"
EXPLIQUE_LES_REGLAGES: Final[LiteralString] = "explain (analyze, buffers) select public.etat_des_reglages(%s)"


class EtatVide(Exception):
    pass


@dataclass(frozen=True)
class Volume:
    cases: int
    extras: int
    observations: int
    habitudes: int
    signalements: int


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


def mesure(connexion: psycopg.Connection[Any]) -> Resultat:
    """Charge le foyer, mesure, puis annule tout : la base ressort telle qu'elle était entrée."""
    foyer, sam, lea, session = uuid4(), uuid4(), uuid4(), uuid4()
    parametres = {"foyer": foyer, "graine": str(foyer), "sam": sam, "lea": lea, "session": session}
    with connexion.transaction(force_rollback=True):
        connexion.execute("set local statement_timeout = '30s'; set local lock_timeout = '5s'")
        for instruction in CHARGEMENT:
            connexion.execute(instruction, parametres)
        compte = connexion.execute(COMPTE_LE_VOLUME, parametres).fetchone()
        assert compte is not None  # noqa: S101  # un `select` sans `from` rend une ligne
        volume = Volume(*compte)
        connexion.execute("set local role authenticated")
        connexion.execute(REVENDIQUE, (json.dumps({"sub": str(sam), "role": "authenticated"}),))
        ligne = connexion.execute(LIT_LES_REGLAGES, (session,)).fetchone()
        if ligne is None or ligne[0] is None:
            raise EtatVide("l'état des réglages de Sam est vide : la mesure ne mesurerait rien")
        plans = [_explique(connexion, session) for _ in range(APPELS)]
    _, plan_le_plus_lent = max(plans, key=lambda plan: plan[0])
    return Resultat(
        foyer=foyer,
        volume=volume,
        etat=ligne[0],
        durees_ms=tuple(duree for duree, _ in plans),
        plan_le_plus_lent=plan_le_plus_lent,
    )


def _explique(connexion: psycopg.Connection[Any], session: UUID) -> tuple[float, str]:
    plan = "\n".join(str(ligne[0]) for ligne in connexion.execute(EXPLIQUE_LES_REGLAGES, (session,)))
    return sum(float(duree) for _, duree in DUREE.findall(plan)), plan


def main() -> int:
    dsn = os.environ.get("MESURE_REGLAGES_DSN") or BASE_LOCALE
    try:
        check_target_dsn(dsn)
        check_target_dsn_allowed(dsn, allowed_refs_for_dsn())
    except AlignmentError as refus:
        print(f"refusé : {refus}", file=sys.stderr)
        return 2
    try:
        # Pas d'instruction préparée : le pooler (mode transaction) change de serveur entre deux transactions.
        with psycopg.connect(dsn, prepare_threshold=None, connect_timeout=15) as connexion:
            resultat = mesure(connexion)
    except EtatVide as erreur:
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
