-- ═══════════════════════════════════════════════════════════════════════════
-- 0412 · RANGER (plan Cuisiner, voie C, C7 ; spec § 12.2 à § 12.4 ; A4, A16, T2, T5)
--
-- « Tout ranger » en une écriture : les barquettes, le retrait du placard et la session rangée, toutes ou aucune.
--  - `cook_storage` : le rangement d'une session, une fois. Sa présence fait rejouer tout nouvel appel (deux
--    téléphones, une réponse perdue) : la fonction rend les barquettes créées la première fois, rien de plus.
--  - `cook_pantry_debit` : le journal de ce qu'une session a retiré du placard, par aliment.
--  - `private.cuisiner_debite_le_placard` : les retraits, sous les verrous de l'appelant (T2 : l'arrêt d'une
--    session, S12a2, l'appellera aussi). Deux sortes (T5), bornées sous verrou : `consume` retire au plus ce que
--    le placard tient (un achat coché entre-temps n'est pas mangé) ; `set_to` laisse ce que la personne dit qu'il
--    reste. Les lignes les plus anciennes d'abord, jamais sous zéro ; une ligne vidée est supprimée.
--  - `public.cuisiner_range_la_session`, réservée à `popote_api` : la route calcule les barquettes et les retraits
--    à partir du dressage lu à `p_dressing_version`, la fonction revérifie cette version sous verrou. Dans
--    `public` : `popote_api` n'a pas l'usage de `private` (comme 0337 et 0410). Elle agit au nom de `p_person`
--    (`request.jwt.claims` posé pour la transaction, comme 0126) : le journal des barquettes (`portion_event
--    'dressee'`) dit qui a rangé, comme pour une barquette de l'ancienne appli.
--  - Une barquette suit § 7 du plan commun : `source = 'session'`, `cycle_id` nul, `cook_session_id`, le titre et
--    les valeurs figés au dressage, `prepared_at` le jour de cuisson à minuit à Paris, `frozen_at` de même au
--    congélateur ; `expires_at` vient de `tg_portion_peremption`, jamais calculé ici.
--
-- VERROUS (A4) : le foyer, la personne (`private.verrouille_la_personne`), la session (`for update`), puis les
-- lignes du placard par identifiant. Les écritures du dressage (0411) prennent la session : son verrou suffit à
-- figer `cook_dressing_recipe`.
--
-- COMPATIBLE avec l'appli en ligne : deux tables et deux fonctions neuves ; `portion` ne change pas.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_range_la_session(uuid, uuid, uuid, integer, date, jsonb, jsonb),
--   private.cuisiner_debite_le_placard(uuid, uuid, jsonb); drop table public.cook_pantry_debit, public.cook_storage;`.
--   Les barquettes déjà rangées restent au frigo (données du foyer).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create table public.cook_storage (
  session_id  uuid primary key references public.cook_session (id) on delete cascade,
  key         uuid not null,
  portion_ids uuid[] not null,
  stored_by   uuid references public.user_profile (id) on delete set null,
  stored_at   timestamptz not null default now()
);
comment on table public.cook_storage is
  'Le rangement d''une session, une fois : `portion_ids` se rend à chaque nouvel appel, sans rien créer.';

create table public.cook_pantry_debit (
  id         uuid primary key default gen_random_uuid(),
  session_id uuid not null references public.cook_session (id) on delete cascade,
  food_id    uuid references public.food (id) on delete set null,
  measure    text not null check (measure in ('mass', 'count')),
  removed    numeric not null check (removed > 0),
  created_at timestamptz not null default now()
);
create index cook_pantry_debit_session on public.cook_pantry_debit (session_id);
comment on table public.cook_pantry_debit is
  'Ce qu''une session a retiré du placard, par aliment : des grammes (`mass`) ou des pièces (`count`).';

alter table public.cook_storage enable row level security;
alter table public.cook_storage force row level security;
create policy cook_storage_lecture on public.cook_storage for select to authenticated
  using (exists (select 1 from public.cook_session s
                  where s.id = session_id and s.household_id = (select public.current_household())));
alter table public.cook_pantry_debit enable row level security;
alter table public.cook_pantry_debit force row level security;
create policy cook_pantry_debit_lecture on public.cook_pantry_debit for select to authenticated
  using (exists (select 1 from public.cook_session s
                  where s.id = session_id and s.household_id = (select public.current_household())));

revoke all on table public.cook_storage, public.cook_pantry_debit
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.cook_storage, public.cook_pantry_debit to authenticated;

/* `p_debits` : `[{kind: consume, food_id, measure, remove} | {kind: set_to, food_id, measure, remaining}]`, un
   aliment une fois au plus, calculés par l'API. `measure` dit quelles lignes du placard comptent : `mass` les
   grammes et millilitres, `count` les pièces (sans unité ou `u`). Une entrée mal formée lève : seul le code de
   l'API l'appelle. */
create function private.cuisiner_debite_le_placard(p_household uuid, p_session uuid, p_debits jsonb)
returns void
language plpgsql security definer set search_path = '' as $$
declare
  v_debit record;
  v_line record;
  v_held numeric;
  v_left numeric;
  v_take numeric;
begin
  if (select count(*) <> count(distinct d.food_id) from jsonb_to_recordset(p_debits) as d(food_id uuid)) then
    raise exception 'un aliment retiré deux fois du placard' using errcode = 'invalid_parameter_value';
  end if;
  for v_debit in
    select d.kind, d.food_id, d.measure, d.remove, d.remaining
      from jsonb_to_recordset(p_debits) as d(kind text, food_id uuid, measure text, remove numeric, remaining numeric)
     order by d.food_id
  loop
    if v_debit.food_id is null or v_debit.measure not in ('mass', 'count')
       or not (v_debit.kind = 'consume' and v_debit.remove >= 0 and v_debit.remaining is null
               or v_debit.kind = 'set_to' and v_debit.remaining >= 0 and v_debit.remove is null) then
      raise exception 'retrait du placard mal formé' using errcode = 'invalid_parameter_value';
    end if;
    perform 1 from public.stock_item s
     where s.household_id = p_household and s.food_id = v_debit.food_id
     order by s.id for update;
    select coalesce(sum(s.quantity), 0) into v_held
      from public.stock_item s
     where s.household_id = p_household and s.food_id = v_debit.food_id and s.quantity is not null
       and case v_debit.measure when 'mass' then s.unit in ('g', 'ml') else s.unit is null or s.unit = 'u' end;
    v_left := case v_debit.kind when 'consume' then least(v_debit.remove, v_held)
                                else greatest(v_held - v_debit.remaining, 0) end;
    if v_left > 0 then
      insert into public.cook_pantry_debit (session_id, food_id, measure, removed)
      values (p_session, v_debit.food_id, v_debit.measure, v_left);
    end if;
    for v_line in
      select s.id, s.quantity from public.stock_item s
       where s.household_id = p_household and s.food_id = v_debit.food_id and s.quantity is not null
         and case v_debit.measure when 'mass' then s.unit in ('g', 'ml') else s.unit is null or s.unit = 'u' end
       order by s.created_at, s.id
    loop
      exit when v_left <= 0;
      v_take := least(v_line.quantity, v_left);
      if v_take = v_line.quantity then
        delete from public.stock_item s where s.id = v_line.id;
      else
        update public.stock_item s set quantity = s.quantity - v_take where s.id = v_line.id;
      end if;
      v_left := v_left - v_take;
    end loop;
  end loop;
end $$;

/* `p_lots` : une barquette par élément, `{recipe_id, for_user_id, location: frigo | congelateur, grams, kcal,
   protein_g, fiber_g, carb_g, fat_g, kcal_margin, protein_g_margin}`, calculées par l'API au dressage de
   `p_dressing_version`. Statuts : `ok` et `replay` (avec `portion_ids`), `dressage_change` (avec `version`),
   `session_etat_incompatible` (avec `state`), `cuit_le_invalide`, `barquette_invraisemblable` (hors des bornes
   de 0120), `session_introuvable`, `aucun_foyer`. Une barquette mal formée lève : seul le code de l'API
   l'appelle. */
create function public.cuisiner_range_la_session(
  p_person uuid, p_session uuid, p_key uuid, p_dressing_version int, p_cooked_on date, p_lots jsonb, p_debits jsonb
)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household uuid;
  v_session public.cook_session;
  v_stored uuid[];
  v_today constant date := (public.maintenant() at time zone 'Europe/Paris')::date;
  v_prepared timestamptz;
  v_claims constant text := current_setting('request.jwt.claims', true);
begin
  if p_person is null or p_session is null or p_key is null or p_dressing_version is null or p_cooked_on is null
     or jsonb_typeof(p_lots) is distinct from 'array' or jsonb_typeof(p_debits) is distinct from 'array' then
    raise exception 'rangement mal formé' using errcode = 'invalid_parameter_value';
  end if;
  select p.household_id into v_household from public.user_profile p where p.id = p_person;
  if v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_household);
  perform private.verrouille_la_personne(p_person);
  -- Relu sous les verrous : un départ du foyer, commencé avant, est fini.
  if not exists (select 1 from public.user_profile p where p.id = p_person and p.household_id = v_household) then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  select * into v_session from public.cook_session s where s.id = p_session and s.household_id = v_household
     for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;

  select c.portion_ids into v_stored from public.cook_storage c where c.session_id = p_session;
  if found then
    return jsonb_build_object('status', 'replay', 'portion_ids', to_jsonb(v_stored));
  end if;
  if v_session.dressing_version <> p_dressing_version then
    return jsonb_build_object('status', 'dressage_change', 'version', v_session.dressing_version);
  end if;
  if v_session.state <> 'to_store' then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_session.state);
  end if;
  if p_cooked_on not between v_today - 3 and v_today then
    return jsonb_build_object('status', 'cuit_le_invalide');
  end if;
  if exists (select 1 from jsonb_to_recordset(p_lots) as l(recipe_id uuid, for_user_id uuid, location text, kcal numeric,
                                                          protein_g numeric, fiber_g numeric, carb_g numeric,
                                                          fat_g numeric)
              where l.recipe_id is null or l.for_user_id is null or l.location is null
                 or l.location not in ('frigo', 'congelateur') or l.kcal is null or l.protein_g is null
                 or l.fiber_g is null or l.carb_g is null or l.fat_g is null) then
    raise exception 'barquette mal formée' using errcode = 'invalid_parameter_value';
  end if;
  -- Les bornes de 0120 : un plat pesé lourd partagé en trop peu de barquettes les dépasse.
  if exists (select 1 from jsonb_to_recordset(p_lots) as l(grams numeric, kcal numeric, protein_g numeric,
                                                          fiber_g numeric, carb_g numeric, fat_g numeric,
                                                          kcal_margin numeric, protein_g_margin numeric)
              where l.grams is null or l.grams <= 0 or l.grams > 5000 or l.kcal < 0 or l.kcal > 6000
                 or l.protein_g < 0 or l.protein_g > 1000 or l.fiber_g < 0 or l.fiber_g > 1000
                 or l.carb_g < 0 or l.carb_g > 1000 or l.fat_g < 0 or l.fat_g > 1000
                 or l.kcal_margin < 0 or l.kcal_margin > 6000
                 or l.protein_g_margin < 0 or l.protein_g_margin > 1000) then
    return jsonb_build_object('status', 'barquette_invraisemblable');
  end if;
  -- Un membre parti, ou une recette qui n'est plus à dresser, depuis la lecture : le dressage a changé.
  if exists (select 1 from jsonb_to_recordset(p_lots) as l(recipe_id uuid, for_user_id uuid)
              where not exists (select 1 from public.cook_dressing_recipe d
                                 where d.session_id = p_session and d.recipe_id = l.recipe_id and d.cooked)
                 or not exists (select 1 from public.user_profile p
                                 where p.id = l.for_user_id and p.household_id = v_household)) then
    return jsonb_build_object('status', 'dressage_change', 'version', v_session.dressing_version);
  end if;

  perform pg_catalog.set_config('request.jwt.claims',
    jsonb_build_object('sub', p_person, 'role', 'authenticated')::text, true);
  v_prepared := p_cooked_on::timestamp at time zone 'Europe/Paris';
  with created as (
    insert into public.portion (
      household_id, cook_session_id, recipe_id, label, grams, kcal, protein_g, fiber_g, carb_g, fat_g,
      kcal_margin, protein_g_margin, for_user_id, location, prepared_at, frozen_at, source)
    select v_household, p_session, recipe.id, d.snapshot ->> 'title', l.grams, l.kcal, l.protein_g, l.fiber_g,
           l.carb_g, l.fat_g, l.kcal_margin, l.protein_g_margin, l.for_user_id, l.location, v_prepared,
           case when l.location = 'congelateur' then v_prepared end, 'session'
      from jsonb_to_recordset(p_lots) as l(
             recipe_id uuid, for_user_id uuid, location text, grams numeric, kcal numeric, protein_g numeric,
             fiber_g numeric, carb_g numeric, fat_g numeric, kcal_margin numeric, protein_g_margin numeric)
      join public.cook_dressing_recipe d on d.session_id = p_session and d.recipe_id = l.recipe_id
      -- `recipe_id` de la session sans clé étrangère (A3) : une recette supprimée depuis laisse la barquette sans.
      left join public.recipe recipe on recipe.id = l.recipe_id
    returning id
  )
  select coalesce(array_agg(created.id), '{}') into v_stored from created;
  perform private.cuisiner_debite_le_placard(v_household, p_session, p_debits);
  update public.cook_session s set state = 'stored' where s.id = p_session;
  insert into public.cook_storage (session_id, key, portion_ids, stored_by)
  values (p_session, p_key, v_stored, p_person);
  perform pg_catalog.set_config('request.jwt.claims', coalesce(v_claims, ''), true);
  return jsonb_build_object('status', 'ok', 'portion_ids', to_jsonb(v_stored));
end $$;

revoke all on function private.cuisiner_debite_le_placard(uuid, uuid, jsonb),
  public.cuisiner_range_la_session(uuid, uuid, uuid, integer, date, jsonb, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_range_la_session(uuid, uuid, uuid, integer, date, jsonb, jsonb)
  to popote_api;
