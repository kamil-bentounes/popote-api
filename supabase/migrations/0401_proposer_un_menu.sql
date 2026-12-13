-- ═══════════════════════════════════════════════════════════════════════════
-- 0401 · PROPOSER UN MENU (plan Cuisiner, voie session, S6b ; spec § 6.2, K3, amendement A18)
--
-- Le classement est en Python (`domain/menu.py`) ; la base lit ses entrées, garde les menus proposés et valide
-- celui que la personne choisit. Trois fonctions `security definer`, appelées par la personne (`authenticated`),
-- qui rendent un statut, jamais une exception pour un refus ; une session d'un autre foyer répond comme une
-- inconnue. Avant la cuisine seulement : `menu`, `shopping` ou `ready` (`session_etat_incompatible` sinon).
--  - `cuisiner_entrees_du_menu(p_session)` : la cible, l'époque des entrées, les membres, les cuisiniers et les
--    appareils de la dernière session passée par « prête » (sans elle : les membres, et aucun filtre d'appareil,
--    A18), les objectifs du jour du foyer, ses allergies (nulles tant qu'elles ne sont pas connues, D7), et les
--    recettes qu'on peut proposer : visibles, planifiables, avec des parts, sans « Plus jamais ». Chacune avec
--    ses aliments, son ingrédient principal (le plus lourd), ce que le placard en a et quand cela périme, et le
--    jour où le foyer l'a cuisinée pour la dernière fois.
--  - `private.cuisiner_cibles_du_menu(p_household)` : les moyennes des objectifs du jour des membres, en deux
--    nombres, jamais par personne.
--  - `cuisiner_propose_un_menu(p_session, p_epoch, p_menu)` garde un menu proposé une heure, sous son empreinte :
--    le SHA-256 de ses lignes `recette:parts` rangées par recette, que la base calcule elle-même. Le menu n'est
--    pas retenu : la session ne change pas. 20 menus au plus par session, les plus anciens partent.
--  - `cuisiner_valide_un_menu(p_op, p_session, p_menu_hash)` (« Ça me va ») relit le menu par son empreinte et
--    le retient en une écriture : les recettes hors du menu sont retirées, celles du menu retenues avec leurs
--    parts, `menu_validated_at` posé, puis le changement du menu suit son cours (`cuisiner_menu_change`).
--    `menu_perime` pour un menu inconnu, expiré, proposé sur des entrées que la session a dépassées depuis (un
--    autre membre a changé le menu), ou dont une recette n'est plus proposable. `p_op` est rangé sur les lignes
--    retenues : rejoué, il rend `replay` sans rien écrire.
--
-- VERROUS (amendement A4) : la ligne de la session, puis les recettes du menu en `for key share`, par
-- identifiant ; comme `cuisiner_retient_une_recette` (0335).
--
-- COMPATIBLE avec l'appli en ligne : une table et des fonctions neuves que rien n'appelle encore.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_valide_un_menu(uuid, uuid, text),
-- public.cuisiner_propose_un_menu(uuid, bigint, jsonb), public.cuisiner_entrees_du_menu(uuid),
-- private.cuisiner_cibles_du_menu(uuid);` puis `drop table public.cook_menu_proposal;` (des menus d'une heure).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create table public.cook_menu_proposal (
  session_id   uuid not null references public.cook_session (id) on delete cascade,
  hash         text not null check (hash ~ '^[0-9a-f]{64}$'),
  menu         jsonb not null check (jsonb_typeof(menu) = 'array'),
  inputs_epoch bigint not null,
  created_at   timestamptz not null,
  expires_at   timestamptz not null,
  primary key (session_id, hash)
);

alter table public.cook_menu_proposal enable row level security;
alter table public.cook_menu_proposal force row level security;
create policy cook_menu_proposal_lecture on public.cook_menu_proposal for select to authenticated
  using (exists (select 1 from public.cook_session s
                  where s.id = session_id and s.household_id = (select public.current_household())));

revoke all on table public.cook_menu_proposal from public, anon, authenticated, service_role, popote_api,
  popote_internal;
grant select on table public.cook_menu_proposal to authenticated;

create function private.cuisiner_cibles_du_menu(p_household uuid) returns table (kcal int, protein_g int)
language sql stable set search_path = '' as $$
  select round(avg(target.kcal))::int, round(avg(target.protein_g))::int
    from public.user_profile p
    cross join lateral (select n.kcal, n.protein_g
                          from public.nutrition_target n
                         where n.user_profile_id = p.id and n.valid_from <= public.maintenant()
                         order by n.valid_from desc
                         limit 1) target
   where p.household_id = p_household
$$;

create function public.cuisiner_entrees_du_menu(p_session uuid) returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_session public.cook_session;
  v_last uuid;
  v_members int;
  v_cooks int;
  v_appliances jsonb;
  v_targets jsonb;
  v_allergies jsonb;
  v_recipes jsonb;
  v_foods jsonb;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  select * into v_session from public.cook_session s where s.id = p_session and s.household_id = v_household;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if v_session.state not in ('menu', 'shopping', 'ready') then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_session.state);
  end if;

  select count(*) into v_members from public.user_profile p where p.household_id = v_household;
  select s.id into v_last
    from public.cook_session s
   where s.household_id = v_household and s.id <> p_session
     and s.state in ('ready', 'cooking', 'paused', 'to_store', 'stored', 'stopped')
   order by s.created_at desc, s.id desc
   limit 1;
  select count(*) into v_cooks from public.cook_session_cook c where c.session_id = v_last;
  select case when count(*) > 0
              then coalesce(jsonb_agg(a.appliance_code order by a.appliance_code) filter (where a.available),
                            '[]'::jsonb) end
    into v_appliances
    from public.cook_session_appliance a
   where a.session_id = v_last;
  select case when t.kcal is not null then jsonb_build_object('kcal', t.kcal, 'protein_g', t.protein_g) end
    into v_targets
    from private.cuisiner_cibles_du_menu(v_household) t;
  if private.allergies_connues(v_household) then
    select coalesce(jsonb_agg(distinct a.allergen), '[]'::jsonb) into v_allergies
      from private.allergies_du_foyer(v_household) a;
  end if;

  with offered as (
    select r.id, r.title, r.image_url is not null as pictured, r.yield_servings, r.appliances, r.freezable,
           ceil(coalesce(r.active_time_min, r.total_time_min, 0))::int as minutes, n.protein_g, n.kcal,
           preference.kind is not distinct from 'like' as liked
      from public.recipe r
      left join public.recipe_nutrition n on n.recipe_id = r.id
      left join public.recipe_preference preference
             on preference.household_id = v_household and preference.recipe_id = r.id
     where (r.owner_household_id is null or r.owner_household_id = v_household)
       and not exists (select 1 from public.household_recipe_override o
                        where o.household_id = v_household and o.catalogue_recipe_id = r.id)
       and r.plannable and r.yield_servings >= 1
       and preference.kind is distinct from 'never'
  ),
  lines as (
    select i.recipe_id, i.food_id, i.ordinal, i.grams_reference
      from public.recipe_ingredient i
     where i.recipe_id in (select o.id from offered o)
  ),
  ingredients as (
    select l.recipe_id, jsonb_agg(l.food_id order by l.ordinal) as foods,
           (array_agg(l.food_id order by l.grams_reference desc nulls last, l.ordinal)
              filter (where l.food_id is not null))[1] as main_food
      from lines l
     group by l.recipe_id
  ),
  pantry as (
    select s.food_id, min((s.expires_at at time zone 'Europe/Paris')::date) as expires_on
      from public.stock_item s
     where s.household_id = v_household and s.food_id is not null
     group by s.food_id
  ),
  stock as (
    select used.recipe_id,
           jsonb_agg(jsonb_build_object('food_id', p.food_id, 'expires_on', p.expires_on) order by p.food_id)
             as stock
      from (select distinct l.recipe_id, l.food_id from lines l where l.food_id is not null) used
      join pantry p on p.food_id = used.food_id
     group by used.recipe_id
  ),
  -- Cuisinée : une session rangée qui l'a gardée au menu, ou une barquette d'une session (0331).
  cooked as (
    select d.recipe_id, max(d.day) as day
      from (select sr.recipe_id, (coalesce(s.ended_at, s.created_at) at time zone 'Europe/Paris')::date as day
              from public.cook_session_recipe sr
              join public.cook_session s on s.id = sr.session_id
             where s.household_id = v_household and s.state = 'stored' and sr.dropped_at is null
            union all
            select p.recipe_id, (coalesce(p.prepared_at, p.created_at) at time zone 'Europe/Paris')::date
              from public.portion p
             where p.household_id = v_household and p.source = 'session' and p.recipe_id is not null) d
     group by d.recipe_id
  )
  select coalesce(jsonb_agg(jsonb_build_object(
           'id', o.id, 'title', o.title, 'pictured', o.pictured, 'servings', o.yield_servings,
           'appliances', to_jsonb(coalesce(o.appliances, '{}'::text[])), 'freezable', o.freezable,
           'minutes', o.minutes, 'protein_g', o.protein_g, 'kcal', o.kcal, 'liked', o.liked,
           'last_cooked', c.day, 'foods', coalesce(i.foods, '[]'::jsonb), 'main_food', i.main_food,
           'stock', coalesce(st.stock, '[]'::jsonb)) order by o.id), '[]'::jsonb),
         (select coalesce(jsonb_object_agg(f.id, jsonb_build_object(
                   'name', f.name, 'contains', to_jsonb(a.contains), 'unverifiable', to_jsonb(a.unverifiable))),
                   '{}'::jsonb)
            from public.food f
            left join public.food_allergen a on a.food_id = f.id
           where f.id in (select l.food_id from lines l))
    into v_recipes, v_foods
    from offered o
    left join ingredients i on i.recipe_id = o.id
    left join stock st on st.recipe_id = o.id
    left join cooked c on c.recipe_id = o.id;

  return jsonb_build_object(
    'status', 'ok',
    'epoch', v_session.inputs_epoch,
    'today', (public.maintenant() at time zone 'Europe/Paris')::date,
    'target_servings', v_session.target_servings,
    'members', greatest(v_members, 1),
    'cooks', case when v_cooks > 0 then v_cooks else greatest(v_members, 1) end,
    'appliances', v_appliances,
    'targets', v_targets,
    'allergies', v_allergies,
    'recipes', v_recipes,
    'foods', v_foods);
end $$;

create function public.cuisiner_propose_un_menu(p_session uuid, p_epoch bigint, p_menu jsonb) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_uuid constant text := '^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$';
  v_state text;
  v_menu jsonb;
  v_hash text;
  v_recipes int;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_epoch is null or jsonb_typeof(p_menu) is distinct from 'array'
     or jsonb_array_length(p_menu) not between 1 and 8
     or exists (select 1 from jsonb_array_elements(p_menu) e
                 where case when jsonb_typeof(e) <> 'object' then true
                            when jsonb_typeof(e -> 'recipe_id') is distinct from 'string' then true
                            when (e ->> 'recipe_id') !~ v_uuid then true
                            when jsonb_typeof(e -> 'servings') is distinct from 'number' then true
                            when (e ->> 'servings') !~ '^[0-9]{1,2}$' then true
                            else (e ->> 'servings')::int not between 1 and 20 end) then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select jsonb_agg(jsonb_build_object('recipe_id', e.recipe_id, 'servings', e.servings) order by e.recipe_id),
         encode(sha256(convert_to(string_agg(e.recipe_id || ':' || e.servings, ',' order by e.recipe_id),
                                  'UTF8')), 'hex'),
         count(distinct e.recipe_id)
    into v_menu, v_hash, v_recipes
    from (select (item ->> 'recipe_id')::uuid as recipe_id, (item ->> 'servings')::int as servings
            from jsonb_array_elements(p_menu) item) e;
  if v_recipes <> jsonb_array_length(p_menu) then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select s.state into v_state from public.cook_session s where s.id = p_session and s.household_id = v_household;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if v_state not in ('menu', 'shopping', 'ready') then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
  end if;
  insert into public.cook_menu_proposal (session_id, hash, menu, inputs_epoch, created_at, expires_at)
  values (p_session, v_hash, v_menu, p_epoch, v_now, v_now + interval '1 hour')
  on conflict (session_id, hash) do update
     set inputs_epoch = excluded.inputs_epoch, created_at = excluded.created_at, expires_at = excluded.expires_at;
  delete from public.cook_menu_proposal p
   where p.session_id = p_session
     and (p.expires_at <= v_now
          or p.hash in (select kept.hash from public.cook_menu_proposal kept
                         where kept.session_id = p_session
                         order by kept.created_at desc, kept.hash
                        offset 20));
  return jsonb_build_object('status', 'ok', 'hash', v_hash);
end $$;

create function public.cuisiner_valide_un_menu(p_op uuid, p_session uuid, p_menu_hash text) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_state text;
  v_epoch bigint;
  v_menu jsonb;
  v_recipes int;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_op is null or p_session is null or p_menu_hash is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select s.state, s.inputs_epoch into v_state, v_epoch
    from public.cook_session s
   where s.id = p_session and s.household_id = v_household
     for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if exists (select 1 from public.cook_session_recipe r where r.session_id = p_session and r.operation_id = p_op) then
    return private.cuisiner_statut_de_session('replay', p_session);
  end if;
  if v_state not in ('menu', 'shopping', 'ready') then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
  end if;
  select p.menu into v_menu
    from public.cook_menu_proposal p
   where p.session_id = p_session and p.hash = p_menu_hash and p.inputs_epoch = v_epoch
     and p.expires_at > public.maintenant();
  if not found then
    return jsonb_build_object('status', 'menu_perime');
  end if;
  select count(*) into v_recipes
    from (select r.id
            from public.recipe r
           where r.id in (select (e ->> 'recipe_id')::uuid from jsonb_array_elements(v_menu) e)
             and (r.owner_household_id is null or r.owner_household_id = v_household)
             and not exists (select 1 from public.household_recipe_override o
                              where o.household_id = v_household and o.catalogue_recipe_id = r.id)
             and r.plannable and r.yield_servings >= 1
             and not exists (select 1 from public.recipe_preference p
                              where p.household_id = v_household and p.recipe_id = r.id and p.kind = 'never')
           order by r.id
             for key share of r) proposable;
  if v_recipes <> jsonb_array_length(v_menu) then
    return jsonb_build_object('status', 'menu_perime');
  end if;
  update public.cook_session_recipe r
     set dropped_at = public.maintenant()
   where r.session_id = p_session and r.dropped_at is null
     and r.recipe_id not in (select (e ->> 'recipe_id')::uuid from jsonb_array_elements(v_menu) e);
  insert into public.cook_session_recipe (session_id, recipe_id, title_copy, servings, position, operation_id)
  select p_session, r.id, r.title, (e.item ->> 'servings')::int, e.position::int, p_op
    from jsonb_array_elements(v_menu) with ordinality as e(item, position)
    join public.recipe r on r.id = (e.item ->> 'recipe_id')::uuid
  on conflict (session_id, recipe_id) do update
     set title_copy = excluded.title_copy, servings = excluded.servings, position = excluded.position,
         operation_id = excluded.operation_id, dropped_at = null;
  update public.cook_session s set menu_validated_at = public.maintenant() where s.id = p_session;
  delete from public.cook_menu_proposal p where p.session_id = p_session;
  perform private.cuisiner_menu_change(p_session);
  return private.cuisiner_statut_de_session('ok', p_session);
end $$;

revoke all on function private.cuisiner_cibles_du_menu(uuid), public.cuisiner_entrees_du_menu(uuid),
  public.cuisiner_propose_un_menu(uuid, bigint, jsonb), public.cuisiner_valide_un_menu(uuid, uuid, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_entrees_du_menu(uuid), public.cuisiner_propose_un_menu(uuid, bigint, jsonb),
  public.cuisiner_valide_un_menu(uuid, uuid, text)
  to authenticated;
