-- ═══════════════════════════════════════════════════════════════════════════
-- 0157 · LA MISE EN PLACE DU BUDGET : LES TABLES, LA RLS ET LES GARDES (voie Cœur C2a, migration C-M2 ; spec Budget § 5, § 12.1)
--
-- Trois tables neuves, sans lien avec l'ancien budget :
--   - `budget_plan` : un plan par foyer (brouillon, posé ou en pause), versionné ;
--   - `budget_seat` : deux places par foyer (revenu, accord, part) ; la place de l'autre existe avant lui (`person_id` nul) ;
--   - `budget_charge` : une charge « à deux » (`shared`) ou à une place (`seat`).
--
-- UNE SEULE RLS : tout membre du foyer lit tout (décision du propriétaire du 13/11). `authenticated` n'a que `select` : aucune politique
-- d'écriture, et toute écriture passera par une fonction `security definer` (C2b), la RLS ne comparant pas l'avant et l'après.
-- « Ne change pas » et « qui peut changer quoi » s'écrivent en déclencheurs, jamais en politique.
--
-- `popote.budget_accord` : réglage de transaction (`set_config(…, 'on', true)`) que posent seules les fonctions qui écrivent les accords et
-- effacent une place. Une garde sur `current_user` serait sans effet : `security definer` fait de `current_user` le propriétaire.
-- La version du plan avance de 1 à chaque changement de revenu, de part, de règle ou de charge ; l'écriture sur une version
-- périmée est refusée par les fonctions de C2b. Le refus d'un changement tant qu'une proposition est ouverte vient avec C4.
--
-- VERROUS : le déclencheur de version met à jour la ligne du plan, qui reste verrouillée jusqu'à la fin de la transaction. Toute fonction
-- qui écrit ces tables prend donc `public.verrou_du_foyer` d'abord (C2b) : sans cela, charge puis plan contre plan puis charge se bloquent.
--
-- DROITS : `select` à `authenticated` seulement ; les fonctions de garde de `private` ne sont exécutables par aucun rôle.
-- COMPATIBLE avec l'appli en ligne : des tables et des fonctions neuves, aucune clé étrangère vers l'ancien budget.
-- RETOUR ARRIÈRE : `drop table public.budget_charge, public.budget_seat, public.budget_plan`, `drop function` des six fonctions `private.budget_*`,
-- puis `create or replace public.export_my_data()` avec la définition de 0127.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create table public.budget_plan (
  household_id     uuid primary key references public.household (id) on delete cascade,
  -- Celui qui a posé le budget : il peut dire le revenu de l'autre tant que l'autre ne l'a pas confirmé.
  author_id        uuid references public.user_profile (id) on delete set null,
  state            text not null default 'drafting' check (state in ('drafting', 'posed', 'paused')),
  draft_step       text check (draft_step in ('incomes', 'charges', 'share', 'bank')),
  draft_theme      smallint check (draft_theme between 1 and 7),
  -- Nulle tant que rien n'est choisi : « selon les revenus » n'est jamais présélectionnée quand elle est indisponible.
  share_rule       text check (share_rule in ('income', 'half', 'custom')),
  version          int not null default 1 check (version >= 1),
  accepted_version int check (accepted_version >= 1),
  posed_at         timestamptz,
  tracking_from    date,
  transfers_from   date,
  created_at       timestamptz not null default now(),
  -- Un plan reposé après une pause est `drafting` avec `posed_at` gardé.
  constraint budget_plan_posed_at check (state = 'drafting' or posed_at is not null)
);

create table public.budget_seat (
  id                  uuid primary key default gen_random_uuid(),
  household_id        uuid not null references public.household (id) on delete cascade,
  slot                smallint not null check (slot in (1, 2)),
  -- Nul tant que l'autre n'a pas rejoint le foyer, et après un départ : la place n'est jamais supprimée.
  person_id           uuid references public.user_profile (id) on delete set null,
  display_name        text check (display_name ~ '\S' and char_length(display_name) <= 30),
  income_cents        bigint check (income_cents between 0 and 9999900),
  income_confirmed_at timestamptz,
  share_accepted_at   timestamptz,
  share_bps           int check (share_bps between 0 and 10000),
  created_at          timestamptz not null default now(),
  constraint budget_seat_slot unique (household_id, slot),
  constraint budget_seat_personne unique (person_id),
  -- La cible d'une clé étrangère composite : une charge ne désigne qu'une place de son foyer.
  constraint budget_seat_du_foyer unique (id, household_id)
);

create table public.budget_charge (
  id            uuid primary key,
  household_id  uuid not null references public.household (id) on delete cascade,
  scope         text not null check (scope in ('shared', 'seat')),
  -- Une PLACE (celle de Léa existe avant elle). Nul pour une charge à deux.
  owner_seat_id uuid,
  label         text not null check (label ~ '\S' and char_length(label) <= 80),
  code          text check (code ~ '^[a-z][a-z0-9_]{0,39}$'),
  theme         smallint not null check (theme between 1 and 7),
  amount_cents  bigint not null check (amount_cents between 1 and 9999900),
  period        text not null check (period in ('month', 'quarter', 'year')),
  due_month     smallint check (due_month between 1 and 12),
  nature        text not null check (nature in ('fixed', 'post')),
  natural_key   text not null check (natural_key ~ '\S' and char_length(natural_key) <= 200),
  -- Le dernier bloc de la conversation qui a modifié la charge : le rejeu d'un bloc validé deux fois ne change rien.
  last_block_id uuid,
  version       int not null default 1 check (version >= 1),
  created_at    timestamptz not null default now(),
  constraint budget_charge_place foreign key (owner_seat_id, household_id)
    references public.budget_seat (id, household_id) on delete cascade,
  constraint budget_charge_scope check ((scope = 'seat') = (owner_seat_id is not null)),
  constraint budget_charge_echeance check ((period = 'month') = (due_month is null))
);
-- Deux « Internet » dits par deux membres n'en font qu'une charge ; deux « Forfait mobile » de deux places restent deux.
-- Une charge à deux a `owner_seat_id` nul : sa clé est celle du foyer ; une charge de place porte sa place.
create unique index budget_charge_cle on public.budget_charge
  (household_id, coalesce(owner_seat_id, '00000000-0000-0000-0000-000000000000'::uuid), natural_key);
create index budget_charge_place_idx on public.budget_charge (owner_seat_id);

-- ── La RLS : tout membre lit tout ; aucune écriture directe ───────────────────────────────────────────────
alter table public.budget_plan enable row level security;
alter table public.budget_plan force row level security;
alter table public.budget_seat enable row level security;
alter table public.budget_seat force row level security;
alter table public.budget_charge enable row level security;
alter table public.budget_charge force row level security;

create policy budget_plan_lecture on public.budget_plan for select to authenticated
  using (household_id = (select public.current_household()));
create policy budget_seat_lecture on public.budget_seat for select to authenticated
  using (household_id = (select public.current_household()));
create policy budget_charge_lecture on public.budget_charge for select to authenticated
  using (household_id = (select public.current_household()));

revoke all on table public.budget_plan, public.budget_seat, public.budget_charge
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.budget_plan, public.budget_seat, public.budget_charge to authenticated;

-- ── Les gardes ────────────────────────────────────────────────────────────────────────────────────────────
-- Le plan : machine d'états `drafting → posed → paused → drafting → posed`, version qui n'avance que de 1, date de pose et début du suivi figés,
-- version acceptée monotone.
create function private.budget_garde_le_plan() returns trigger
language plpgsql set search_path = '' as $$
begin
  if tg_op = 'INSERT' then
    if new.state <> 'drafting' or new.version <> 1 or new.accepted_version is not null or new.posed_at is not null
       or new.tracking_from is not null or new.transfers_from is not null then
      raise exception 'plan_etat_initial' using errcode = '23514';
    end if;
    return new;
  end if;
  if new.household_id is distinct from old.household_id then
    raise exception 'plan_foyer_immuable' using errcode = '23514';
  end if;
  if new.author_id is not null and new.author_id is distinct from old.author_id
     and coalesce(current_setting('popote.budget_accord', true), '') <> 'on' then
    raise exception 'plan_auteur_reserve' using errcode = '23514';
  end if;
  if new.state is distinct from old.state
     and (old.state, new.state) not in (('drafting', 'posed'), ('posed', 'paused'), ('paused', 'drafting')) then
    raise exception 'plan_transition_interdite' using errcode = '23514';
  end if;
  if new.share_rule is distinct from old.share_rule and new.version = old.version then
    new.version := old.version + 1;
  end if;
  if new.version not in (old.version, old.version + 1) then
    raise exception 'plan_version_interdite' using errcode = '23514';
  end if;
  if old.posed_at is not null and new.posed_at is distinct from old.posed_at then
    raise exception 'plan_pose_figee' using errcode = '23514';
  end if;
  if new.accepted_version is distinct from old.accepted_version
     and (new.accepted_version is null or new.accepted_version < coalesce(old.accepted_version, 0)
          or new.accepted_version > new.version) then
    raise exception 'plan_accord_de_version' using errcode = '23514';
  end if;
  if old.tracking_from is not null and new.tracking_from is distinct from old.tracking_from then
    raise exception 'plan_suivi_fige' using errcode = '23514';
  end if;
  return new;
end $$;

-- La place : ni l'identité, ni le foyer, ni le rang ne changent ; la personne se lie au foyer, et une place qui change de personne perd
-- ses accords ; ils ne s'écrivent que sous `popote.budget_accord` ; un revenu ne change que par sa personne, ou par celui qui a posé
-- (la place 1) tant que la place 2 ne l'a pas confirmé. La place n'est jamais supprimée que par la suppression du foyer.
create function private.budget_garde_la_place() returns trigger
language plpgsql set search_path = '' as $$
declare
  v_privilegie constant boolean := coalesce(current_setting('popote.budget_accord', true), '') = 'on';
  v_appelant constant uuid := auth.uid();
begin
  if new.person_id is not null and (tg_op = 'INSERT' or new.person_id is distinct from old.person_id) then
    if tg_op = 'UPDATE' and old.person_id is not null then
      raise exception 'place_deja_liee' using errcode = '23514';
    end if;
    if not exists (select 1 from public.user_profile where id = new.person_id and household_id = new.household_id) then
      raise exception 'personne_hors_du_foyer' using errcode = '23514';
    end if;
  end if;
  if tg_op = 'INSERT' then
    if not v_privilegie and (new.income_confirmed_at is not null or new.share_accepted_at is not null) then
      raise exception 'accord_reserve' using errcode = '23514';
    end if;
    return new;
  end if;
  if new.id is distinct from old.id or new.household_id is distinct from old.household_id or new.slot is distinct from old.slot then
    raise exception 'place_immuable' using errcode = '23514';
  end if;
  -- Une place qui change de personne (départ, nouvel arrivant) perd les accords de la précédente.
  if new.person_id is distinct from old.person_id and not v_privilegie then
    new.income_confirmed_at := null;
    new.share_accepted_at := null;
  elsif not v_privilegie and (new.income_confirmed_at is distinct from old.income_confirmed_at
                              or new.share_accepted_at is distinct from old.share_accepted_at) then
    raise exception 'accord_reserve' using errcode = '23514';
  end if;
  if not v_privilegie and new.income_cents is distinct from old.income_cents then
    if not private.budget_peut_dire_le_revenu(old.household_id, old.person_id, old.income_confirmed_at, v_appelant) then
      raise exception 'revenu_de_l_autre' using errcode = '23514';
    end if;
  end if;
  return new;
end $$;

-- Qui peut dire le revenu d'une place : sa personne ; ou l'auteur du plan, tant que cette place n'a rien confirmé.
-- `coalesce` : une comparaison à une place sans personne vaut NULL, et un NULL dans un `if` laisserait passer.
create function private.budget_peut_dire_le_revenu(p_foyer uuid, p_personne uuid, p_confirme timestamptz, p_appelant uuid)
returns boolean language sql stable set search_path = '' as $$
  select coalesce(
    p_appelant = p_personne
    or (p_confirme is null
        and exists (select 1 from public.budget_plan where household_id = p_foyer and author_id = p_appelant)),
    false) $$;

-- La charge : sa place, son foyer, sa portée et sa clé ne changent jamais.
create function private.budget_garde_la_charge() returns trigger
language plpgsql set search_path = '' as $$
begin
  if new.id is distinct from old.id or new.household_id is distinct from old.household_id
     or new.scope is distinct from old.scope or new.owner_seat_id is distinct from old.owner_seat_id
     or new.natural_key is distinct from old.natural_key then
    raise exception 'charge_immuable' using errcode = '23514';
  end if;
  if new.version not in (old.version, old.version + 1) then
    raise exception 'charge_version_interdite' using errcode = '23514';
  end if;
  return new;
end $$;

-- La version du plan avance à chaque changement de revenu, de part ou de charge à deux ; une charge de place seulement tant que le
-- plan est un brouillon (aucun virement ne change, mais le récapitulatif affiché doit rester juste).
create function private.budget_avance_la_version() returns trigger
language plpgsql set search_path = '' as $$
begin
  update public.budget_plan set version = version + 1 where household_id = new.household_id;
  return null;
end $$;

create function private.budget_avance_la_version_d_une_charge() returns trigger
language plpgsql set search_path = '' as $$
declare
  v_foyer constant uuid := case when tg_op = 'DELETE' then old.household_id else new.household_id end;
  v_portee constant text := case when tg_op = 'DELETE' then old.scope else new.scope end;
begin
  if v_portee = 'seat'
     and not exists (select 1 from public.budget_plan where household_id = v_foyer and state = 'drafting') then
    return null;
  end if;
  update public.budget_plan set version = version + 1 where household_id = v_foyer;
  return null;
end $$;

create trigger budget_plan_garde before insert or update on public.budget_plan
  for each row execute function private.budget_garde_le_plan();
create trigger budget_seat_garde before insert or update on public.budget_seat
  for each row execute function private.budget_garde_la_place();
create trigger budget_charge_garde before update on public.budget_charge
  for each row execute function private.budget_garde_la_charge();
create trigger budget_seat_version after update on public.budget_seat
  for each row when (old.income_cents is distinct from new.income_cents or old.share_bps is distinct from new.share_bps)
  execute function private.budget_avance_la_version();
create trigger budget_charge_version_ecriture after insert or delete on public.budget_charge
  for each row execute function private.budget_avance_la_version_d_une_charge();
create trigger budget_charge_version_changement after update on public.budget_charge
  for each row when (old.* is distinct from new.*)
  execute function private.budget_avance_la_version_d_une_charge();

revoke all on function private.budget_garde_le_plan(), private.budget_garde_la_place(), private.budget_garde_la_charge(),
  private.budget_avance_la_version(), private.budget_avance_la_version_d_une_charge(),
  private.budget_peut_dire_le_revenu(uuid, uuid, timestamptz, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── L'export de la personne connaît le Budget neuf ───────────────────────────────────────────────────────
-- La définition est celle de 0127, plus trois clés : même `security definer`, même `search_path`, mêmes droits. Une table de plus, une
-- ligne de plus ici : le test RGPD compare les tables qui portent `household_id` à ce que l'export rend.
create or replace function public.export_my_data()
 returns jsonb
 language sql
 stable security definer
 set search_path to 'public'
as $function$
  with hh as (select public.current_household() as id)
  select public.export_my_data_base() || jsonb_build_object(
    'weighing',            (select coalesce(jsonb_agg(to_jsonb(w)), '[]'::jsonb)
                            from public.weighing w, hh where w.household_id = hh.id),
    'household_unit_weight', (select coalesce(jsonb_agg(to_jsonb(u)), '[]'::jsonb)
                            from public.household_unit_weight u, hh where u.household_id = hh.id),
    'household_ingredient_resolution', (select coalesce(jsonb_agg(to_jsonb(r)), '[]'::jsonb)
                            from public.household_ingredient_resolution r, hh
                            where r.household_id = hh.id),
    'foyer_ami',           (select coalesce(jsonb_agg(to_jsonb(a)), '[]'::jsonb)
                            from public.foyer_ami a, hh
                            where a.invite_par = hh.id or a.accepte_par = hh.id),
    'recipes',             (select coalesce(jsonb_agg(to_jsonb(r)), '[]'::jsonb)
                            from public.recipe r, hh where r.owner_household_id = hh.id),
    'session_convives',    (select coalesce(jsonb_agg(to_jsonb(s)), '[]'::jsonb)
                            from public.session_convive s, hh
                            where s.hote_id = hh.id or s.invite_id = hh.id),
    -- Budget, lot 1
    'comptes',             (select coalesce(jsonb_agg(to_jsonb(c)), '[]'::jsonb)
                            from public.compte c, hh where c.household_id = hh.id),
    'revenus',             (select coalesce(jsonb_agg(to_jsonb(v)), '[]'::jsonb)
                            from public.revenu v, hh where v.household_id = hh.id),
    'regles_partage',      (select coalesce(jsonb_agg(to_jsonb(g)), '[]'::jsonb)
                            from public.regle_partage g, hh where g.household_id = hh.id),
    -- Budget, lot 2
    'charges',             (select coalesce(jsonb_agg(to_jsonb(c)), '[]'::jsonb)
                            from public.charge c, hh where c.household_id = hh.id),
    'charge_participants', (select coalesce(jsonb_agg(to_jsonb(p)), '[]'::jsonb)
                            from public.charge_participant p, hh where p.household_id = hh.id),
    'depenses',            (select coalesce(jsonb_agg(to_jsonb(d)), '[]'::jsonb)
                            from public.depense d, hh where d.household_id = hh.id),
    'depense_parts',       (select coalesce(jsonb_agg(to_jsonb(x)), '[]'::jsonb)
                            from public.depense_part x, hh where x.household_id = hh.id),
    -- Budget, lot 3
    'enveloppes',          (select coalesce(jsonb_agg(to_jsonb(e)), '[]'::jsonb)
                            from public.enveloppe e, hh where e.household_id = hh.id),
    'poches_epargne',      (select coalesce(jsonb_agg(to_jsonb(p)), '[]'::jsonb)
                            from public.poche_epargne p, hh where p.household_id = hh.id),
    'poche_postes',        (select coalesce(jsonb_agg(to_jsonb(q)), '[]'::jsonb)
                            from public.poche_poste q, hh where q.household_id = hh.id),
    'versements_epargne',  (select coalesce(jsonb_agg(to_jsonb(v)), '[]'::jsonb)
                            from public.versement_epargne v, hh where v.household_id = hh.id),
    /* Une table de plus, une ligne de plus ici. Le test RGPD compare la liste
       des tables portant `household_id` à ce que l'export rend : c'est lui qui
       a rappelé `releve_annuel`, pas moi. */
    'releves_annuels',     (select coalesce(jsonb_agg(to_jsonb(r)), '[]'::jsonb)
                            from public.releve_annuel r, hh where r.household_id = hh.id),
    -- Budget refait (0097)
    'saisies',             (select coalesce(jsonb_agg(to_jsonb(s)), '[]'::jsonb)
                            from public.saisie s, hh where s.household_id = hh.id),
    'factures',            (select coalesce(jsonb_agg(to_jsonb(f)), '[]'::jsonb)
                            from public.facture f, hh where f.household_id = hh.id),
    'clotures',            (select coalesce(jsonb_agg(to_jsonb(k)), '[]'::jsonb)
                            from public.cloture k, hh where k.household_id = hh.id),
    'cloture_choix',       (select coalesce(jsonb_agg(to_jsonb(c)), '[]'::jsonb)
                            from public.cloture_choix c, hh where c.household_id = hh.id),
    -- L'aide intégrée (0118) : ce qu'on a signalé faux
    'aide_signalements',   (select coalesce(jsonb_agg(to_jsonb(a)), '[]'::jsonb)
                            from public.aide_signalement a, hh where a.household_id = hh.id),
    -- Nos aliments (0124) : ce que le foyer mange, avec ses vraies valeurs
    'aliments',            (select coalesce(jsonb_agg(to_jsonb(a)), '[]'::jsonb)
                            from public.aliment a, hh where a.household_id = hh.id),
    -- Les rappels par mail (0126) : ses réglages, et l'historique de ses mails. Les siens SEULS : `rappel_reglage`
    -- et `rappel_envoye` n'ont pas de foyer, un membre ne voit pas ce que l'autre a activé ni reçu.
    'rappel_reglages',     (select coalesce(jsonb_agg(to_jsonb(r) order by r.type), '[]'::jsonb)
                            from public.rappel_reglage r where r.user_id = auth.uid()),
    'rappels_envoyes',     (select coalesce(jsonb_agg(to_jsonb(e) order by e.envoye_le, e.type, e.cle), '[]'::jsonb)
                            from public.rappel_envoye e where e.user_id = auth.uid()),
    -- Le Budget neuf (0157) : le plan, les deux places (revenus compris) et les charges du foyer
    'budget_plans',        (select coalesce(jsonb_agg(to_jsonb(p)), '[]'::jsonb)
                            from public.budget_plan p, hh where p.household_id = hh.id),
    'budget_seats',        (select coalesce(jsonb_agg(to_jsonb(s) order by s.slot), '[]'::jsonb)
                            from public.budget_seat s, hh where s.household_id = hh.id),
    'budget_charges',      (select coalesce(jsonb_agg(to_jsonb(c) order by c.created_at, c.id), '[]'::jsonb)
                            from public.budget_charge c, hh where c.household_id = hh.id)
  )
$function$;

revoke execute on function public.export_my_data() from public, anon;
grant execute on function public.export_my_data() to authenticated;
