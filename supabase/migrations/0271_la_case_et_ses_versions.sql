-- ═══════════════════════════════════════════════════════════════════════════
-- 0271 · LA CASE, SES VERSIONS, « PAS LÀ », LE RÉGLAGE, LES OPÉRATIONS, LES LISTES D'ATTENTE (plan Semaine et Frigo, W6, MS3)
--
-- `meal_slot.version` ne bouge que si la case change ; un extra posé, changé, retiré ou déplacé la fait monter (`extras_seq`), et la case
-- qui prend ou lâche une part fait monter la version de la part (`portion.reservation_seq`, D6). « Pas là » (`away`) est une PRÉVISION,
-- jamais une note ; « Je ne sais plus » (`catchup_skipped`) éteint la carte de rattrapage. Six tables neuves, lues par leur propriétaire
-- (personne ou foyer) et écrites seulement par les fonctions qui viendront.
--
-- COMPATIBLE avec l'appli en ligne : colonnes à défaut constant (pas de réécriture de la table) ; une case `away` est pour elle une case
-- `prevu` vide, et le déclencheur remet `away` à faux dès qu'elle y pose une barquette ou change l'état ; les déclencheurs ne lèvent jamais,
-- ne prennent aucun verrou à eux et sont `security definer` (elle écrit `meal_slot` et `meal_extra` en `authenticated`) ;
-- `public.export_my_data()` gagne six clés, la copie du départ (`private.export_de_la_personne`) trois sections, dont deux sans `id`
-- auxquelles `private.cle_d_export` (0253) donne une clé.
--
-- Retour arrière (sans perte pour l'ancienne appli, qui ne lit rien de neuf) :
--   `create or replace public.export_my_data()` avec la définition d'avant (sans les six clés de la semaine).
--   `create or replace private.export_de_la_personne(uuid)` avec la définition d'avant (sans les trois sections de la semaine).
--   `create or replace private.cle_d_export(text, jsonb)` avec la définition de 0253.
--   drop trigger meal_extra_version_de_la_case on public.meal_extra; drop trigger meal_slot_reservation on public.meal_slot;
--   drop trigger meal_slot_garde_neuf on public.meal_slot;
--   drop function private.tg_meal_extra_version_de_la_case(), private.tg_meal_slot_reservation(), private.tg_meal_slot_garde_neuf();
--   drop table public.portion_taken_notice, public.day_not_noted, public.part_fate_pending, public.week_operation,
--     public.placement_state, public.meal_fill_setting;
--   drop index public.meal_slot_note_par_personne, public.meal_slot_set_by;
--   alter table public.meal_slot drop column version, drop column extras_seq, drop column away, drop column catchup_skipped,
--     drop column set_by;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.meal_slot
  add column version         int     not null default 1,
  add column extras_seq      int     not null default 0,
  add column away            boolean not null default false,
  add column catchup_skipped boolean not null default false,
  add column set_by          uuid references public.user_profile (id) on delete set null;
comment on column public.meal_slot.version is 'Monte d''un à chaque changement de la case (meal_slot_garde_neuf) ; jamais écrite par un client.';
comment on column public.meal_slot.extras_seq is
  'Monte quand un extra de la case est posé, changé, retiré ou déplacé : un « Resto » de l''ancienne appli change la version.';
comment on column public.meal_slot.away is '« Je ne mange pas là » : une prévision, jamais une note ; seulement sur une case prévue sans part.';
comment on column public.meal_slot.catchup_skipped is '« Je ne sais plus » : la carte de rattrapage ne revient pas ; seulement sur une case prévue.';
comment on column public.meal_slot.set_by is 'Qui a rempli la case (« Sam a mangé ta part »).';
create index meal_slot_set_by on public.meal_slot (set_by) where set_by is not null;
-- La série et « noté » comptent `mange` ET `saute` (A-9) : un index sur `mange` seul ne suffit pas.
create index meal_slot_note_par_personne on public.meal_slot (user_profile_id, day) where state in ('mange', 'saute');

-- Passe avant les `z_*_meme_foyer`, qui ne modifient pas la ligne : la version regarde la case finie.
create function private.tg_meal_slot_garde_neuf() returns trigger
language plpgsql security definer set search_path = public, pg_temp as $$
begin
  if new.state <> 'prevu' or new.portion_id is not null then
    new.away := false;
  end if;
  if new.state <> 'prevu' then
    new.catchup_skipped := false;
  end if;
  if tg_op = 'INSERT' then
    new.version := 1;
  elsif (to_jsonb(new) - 'version') is distinct from (to_jsonb(old) - 'version') then
    new.version := old.version + 1;
  else
    new.version := old.version;
  end if;
  return new;
end $$;
create trigger meal_slot_garde_neuf before insert or update on public.meal_slot
  for each row execute function private.tg_meal_slot_garde_neuf();

-- D6 : aucun verrou pris ici. Les fonctions de ce plan verrouillent la part AVANT la case, et `tg_meal_slot_consomme` écrit déjà la
-- part sous la case. Une part supprimée (la clé étrangère remet la case à nul) n'a plus de ligne à monter : l'`update` ne touche rien.
create function private.tg_meal_slot_reservation() returns trigger
language plpgsql security definer set search_path = public, pg_temp as $$
begin
  if tg_op <> 'INSERT' and old.portion_id is not null
     and (tg_op = 'DELETE' or old.portion_id is distinct from new.portion_id or old.state is distinct from new.state) then
    update public.portion set reservation_seq = reservation_seq + 1 where id = old.portion_id;
  end if;
  -- la même part qui change d'état n'a monté qu'une fois, ci-dessus
  if tg_op <> 'DELETE' and new.portion_id is not null
     and (tg_op = 'INSERT' or old.portion_id is distinct from new.portion_id) then
    update public.portion set reservation_seq = reservation_seq + 1 where id = new.portion_id;
  end if;
  return null;
end $$;
create trigger meal_slot_reservation after insert or update or delete on public.meal_slot
  for each row execute function private.tg_meal_slot_reservation();

-- Aucun verrou pris ici : l'ancienne appli prend la case avant l'extra (0125), les fonctions de ce plan aussi. Un extra déplacé change
-- ses deux cases ; une case supprimée (cascade) n'a plus de ligne à monter.
create function private.tg_meal_extra_version_de_la_case() returns trigger
language plpgsql security definer set search_path = public, pg_temp as $$
begin
  update public.meal_slot set extras_seq = extras_seq + 1
   where id in (case when tg_op <> 'INSERT' then old.meal_slot_id end, case when tg_op <> 'DELETE' then new.meal_slot_id end);
  return null;
end $$;
create trigger meal_extra_version_de_la_case after insert or update or delete on public.meal_extra
  for each row execute function private.tg_meal_extra_version_de_la_case();

create table public.meal_fill_setting (
  person_id    uuid primary key references public.user_profile (id) on delete cascade,
  household_id uuid not null references public.household (id) on delete cascade,
  lunch        boolean not null,
  dinner       boolean not null,
  updated_at   timestamptz not null default now()
);
comment on table public.meal_fill_setting is 'Les repas qu''une personne remplit (midi, soir) : la semaine ne la questionne que sur ceux-là.';

create table public.placement_state (
  household_id uuid primary key references public.household (id) on delete cascade,
  answered_at  timestamptz not null
);
comment on table public.placement_state is 'Une ligne par foyer : les parts créées après `answered_at` sont « neuves » (S1, S2).';

create table public.week_operation (
  id           uuid primary key,
  household_id uuid not null references public.household (id) on delete cascade,
  person_id    uuid not null references public.user_profile (id) on delete cascade,
  kind         text not null check (kind in ('placement', 'placement_answer', 'meal_change', 'meal_move', 'catch_up', 'stock_batch',
                                             'part_fate')),
  contenu      bytea not null check (octet_length(contenu) = 32),
  created_at   timestamptz not null default now()
);
create index week_operation_purge on public.week_operation (created_at);
comment on table public.week_operation is 'L''unité du rejeu (D12) : un identifiant créé par le client.';
comment on column public.week_operation.contenu is 'SHA-256 du contenu envoyé : reconnaît le même envoi rejoué.';

create table public.part_fate_pending (
  portion_id   uuid primary key references public.portion (id) on delete cascade,
  household_id uuid not null references public.household (id) on delete cascade,
  person_id    uuid not null references public.user_profile (id) on delete cascade,
  day          date not null,
  meal         text not null check (meal in ('dejeuner', 'diner')),
  created_at   timestamptz not null
);
comment on table public.part_fate_pending is
  'D20 : « Et ta part de lasagnes ? » attend une réponse ; la part reste réservée pour la nouvelle appli, libre pour l''ancienne.';

create table public.day_not_noted (
  person_id  uuid not null references public.user_profile (id) on delete cascade,
  day        date not null,
  created_at timestamptz not null,
  primary key (person_id, day)
);
comment on table public.day_not_noted is 'D22 : « Je ne note pas ce jour », pour soi seulement.';

create table public.portion_taken_notice (
  id           uuid primary key,
  household_id uuid not null references public.household (id) on delete cascade,
  owner_id     uuid not null references public.user_profile (id) on delete cascade,
  taken_by     uuid references public.user_profile (id) on delete set null,
  dish_id      uuid not null,
  day          date not null,
  meal         text not null check (meal in ('dejeuner', 'diner')),
  created_at   timestamptz not null,
  read_at      timestamptz
);
create index portion_taken_notice_owner on public.portion_taken_notice (owner_id) where read_at is null;
comment on table public.portion_taken_notice is 'D21 : « Sam a mangé ta part de gratin », lu par celui qui perd son repas ; aucune notification.';
comment on column public.portion_taken_notice.owner_id is 'Celui qui perd son repas.';

-- remplissage : début
-- Aucune part « neuve » à la bascule : tous les foyers ont répondu maintenant.
insert into public.placement_state (household_id, answered_at) select h.id, public.maintenant() from public.household h;
-- remplissage : fin

alter table public.meal_fill_setting enable row level security;
alter table public.meal_fill_setting force row level security;
alter table public.placement_state enable row level security;
alter table public.placement_state force row level security;
alter table public.week_operation enable row level security;
alter table public.week_operation force row level security;
alter table public.part_fate_pending enable row level security;
alter table public.part_fate_pending force row level security;
alter table public.day_not_noted enable row level security;
alter table public.day_not_noted force row level security;
alter table public.portion_taken_notice enable row level security;
alter table public.portion_taken_notice force row level security;

create policy meal_fill_setting_select on public.meal_fill_setting for select to authenticated
  using (person_id = (select auth.uid()));
create policy placement_state_select on public.placement_state for select to authenticated
  using (household_id = (select public.current_household()));
create policy week_operation_select on public.week_operation for select to authenticated
  using (person_id = (select auth.uid()));
create policy part_fate_pending_select on public.part_fate_pending for select to authenticated
  using (household_id = (select public.current_household()));
create policy day_not_noted_select on public.day_not_noted for select to authenticated
  using (person_id = (select auth.uid()));
create policy portion_taken_notice_select on public.portion_taken_notice for select to authenticated
  using (owner_id = (select auth.uid()));

revoke all on table public.meal_fill_setting, public.placement_state, public.week_operation, public.part_fate_pending,
  public.day_not_noted, public.portion_taken_notice
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.meal_fill_setting, public.placement_state, public.week_operation, public.part_fate_pending,
  public.day_not_noted, public.portion_taken_notice
  to authenticated;

revoke all on function private.tg_meal_slot_garde_neuf(), private.tg_meal_slot_reservation(),
  private.tg_meal_extra_version_de_la_case()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- L'export de la personne connaît ses réglages, ses jours non notés, ses opérations et ses avis, et le placement et les
-- parts en attente de son foyer. L'empreinte d'une opération n'apprend rien : elle n'y est pas.
-- `export_my_data` est `security definer` : les droits des tables ne comptent pas ici.
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text := $ajout$    ,
    'meal_fill_settings', (select coalesce(jsonb_agg(to_jsonb(m)), '[]'::jsonb)
                            from public.meal_fill_setting m where m.person_id = auth.uid()),
    'days_not_noted', (select coalesce(jsonb_agg(to_jsonb(d) order by d.day), '[]'::jsonb)
                            from public.day_not_noted d where d.person_id = auth.uid()),
    'week_operations', (select coalesce(jsonb_agg(jsonb_build_object('id', w.id, 'kind', w.kind,
                              'created_at', w.created_at) order by w.created_at, w.id), '[]'::jsonb)
                            from public.week_operation w where w.person_id = auth.uid()),
    'portion_taken_notices', (select coalesce(jsonb_agg(to_jsonb(n) order by n.created_at, n.id), '[]'::jsonb)
                            from public.portion_taken_notice n where n.owner_id = auth.uid()),
    'placement_state', (select coalesce(jsonb_agg(to_jsonb(p)), '[]'::jsonb)
                            from public.placement_state p, hh where p.household_id = hh.id),
    'part_fates_pending', (select coalesce(jsonb_agg(to_jsonb(f) order by f.created_at, f.portion_id), '[]'::jsonb)
                            from public.part_fate_pending f, hh where f.household_id = hh.id)
$ajout$;
begin
  if v_corps not like '%week_operations%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%week_operations%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;

-- La copie du départ (0184) garde ses réglages, ses jours non notés et ses avis, sans l'identifiant de qui a mangé la part.
-- Ses opérations (une empreinte) et ses questions en attente (sur une part du foyer) partent avec le profil.
do $migration$
declare
  v_corps text := pg_get_functiondef('private.export_de_la_personne(uuid)'::regprocedure);
  v_fin constant text := E'\n  )\n  select l.section, l.seq, l.payload from lignes l order by l.section, l.seq;';
  v_ajout constant text := $ajout$
    union all
    select 'meal_fill_setting', 1::bigint,
           jsonb_build_object('lunch', m.lunch, 'dinner', m.dinner, 'updated_at', m.updated_at)
      from public.meal_fill_setting m where m.person_id = p_person
    union all
    select 'day_not_noted', row_number() over (order by d.day),
           jsonb_build_object('day', d.day, 'created_at', d.created_at)
      from public.day_not_noted d where d.person_id = p_person
    union all
    select 'portion_taken_notice', row_number() over (order by n.created_at, n.id),
           jsonb_build_object('id', n.id, 'dish_id', n.dish_id, 'day', n.day, 'meal', n.meal,
                              'created_at', n.created_at, 'read_at', n.read_at)
      from public.portion_taken_notice n where n.owner_id = p_person$ajout$;
begin
  if v_corps not like '%''day_not_noted''%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%''day_not_noted''%' then
      raise exception 'export_de_la_personne : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;

-- L'export par sections (0253) clé chaque ligne par sa clé primaire : le réglage est unique par personne, un jour non
-- noté l'est par son jour.
do $migration$
declare
  v_corps text := pg_get_functiondef('private.cle_d_export(text, jsonb)'::regprocedure);
  v_avant constant text := E'    when ''rappel_reglage'' then';
  v_ajout constant text := E'    when ''meal_fill_setting'' then ''''\n    when ''day_not_noted'' then p_payload ->> ''day''\n';
begin
  if v_corps not like '%''day_not_noted''%' then
    v_corps := replace(v_corps, v_avant, v_ajout || v_avant);
    if v_corps not like '%''day_not_noted''%' then
      raise exception 'cle_d_export : le cas des rappels n''a pas été reconnu';
    end if;
    execute v_corps;
  end if;
end $migration$;
