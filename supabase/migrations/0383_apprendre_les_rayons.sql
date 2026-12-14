-- ═══════════════════════════════════════════════════════════════════════════
-- 0383 · CE QUE LE FOYER APPREND DE SES COURSES (plan Cuisiner, voie courses, C9 ; spec § 9.2, § 13 ; K16, K-C13)
--
-- L'ordre des rayons s'apprend du geste, comme dans l'ancienne appli (D58), mais des cochages de la nouvelle liste :
--  - `private.apprend_le_rayon(magasin, rayon, rang)` : la formule de `public.tg_shopping_check_apres` (0117),
--    copiée telle quelle : la position apprise d'un rayon glisse de 40 % vers le rang où il vient d'être coché.
--  - `private.cuisiner_magasin_du_foyer(foyer)` : un seul magasin par foyer (K-C13), celui par défaut ; « Mon
--    magasin » est créé au premier cochage s'il manque, ou le devient s'il existe déjà sans l'être.
--  - le déclencheur `shopping_line_apprend_le_rayon` : une ligne cochée dans une sortie où elle ne l'était pas apprend
--    son rayon, celui que la liste lui donne, au rang de sa coche dans la sortie. Une sortie : les coches du foyer du
--    même jour à Paris. Compléter une ligne prise en partie le même jour n'apprend donc pas deux fois ; recocher le
--    lendemain une coche qui ne compte plus, si. Décocher ne désapprend pas (comme 0028).
--  - `public.cuisiner_lit_la_liste()` range les rayons par leur position apprise dans le magasin par défaut, un rayon
--    jamais appris à son rang dans l'ordre de la spec (une égalité suit cet ordre, comme `rang ?? rangParDefaut` de
--    l'ancien écran) ; et rend, par ligne, `last_price_age_days` : l'âge en jours de Paris du dernier prix du foyer
--    pour l'aliment, parmi ceux de moins de 12 mois que l'estimation peut prendre (0373), nul sans prix.
--
-- Écarts au plan (issue #802), défauts révisables : `apprend_le_rayon` n'a pas de `p_total`, que la formule n'emploie
-- pas ; une sortie est le jour de Paris, l'ancienne appli comptait par cycle ; `last_price_age_days` ne dit rien
-- d'une ligne sans aliment.
--
-- VERROUS (A4) : le déclencheur joue après l'écriture de la ligne, sous son verrou ; il prend ensuite le magasin par
-- défaut (créé au besoin), puis la ligne du rayon dans `aisle_order`. Rien ne prend ces lignes avant une ligne de la
-- liste. Deux premiers cochages concurrents du même foyer : la seconde insertion attend la première, puis la reprend.
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves ; `aisle_order` ne gagne que des lignes, sous les codes des
-- rayons de la nouvelle liste, distincts des noms de l'ancienne appli qui garde les siens ; un champ de plus dans ce
-- que la liste rend.
-- RETOUR ARRIÈRE : `drop trigger shopping_line_apprend_le_rayon on public.shopping_line; drop function
--   private.cuisiner_apprend_l_ordre_des_rayons(), private.apprend_le_rayon(uuid, text, int),
--   private.cuisiner_magasin_du_foyer(uuid);` puis remettre le corps de `public.cuisiner_lit_la_liste` de 0382. Les
--   lignes apprises et les magasins créés restent : l'ancienne appli les lit sans dommage.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function private.apprend_le_rayon(p_store uuid, p_aisle text, p_rank int) returns void
language sql set search_path = '' as $$
  insert into public.aisle_order (household_id, store_id, aisle, position)
  select s.household_id, s.id, p_aisle, p_rank
    from public.store s
   where s.id = p_store
  on conflict (store_id, aisle) do update
    set position   = aisle_order.position * (1 - 0.4) + excluded.position * 0.4,
        updated_at = now()
$$;

create function private.cuisiner_magasin_du_foyer(p_household uuid) returns uuid
language plpgsql set search_path = '' as $$
declare
  v_store uuid;
begin
  select s.id into v_store from public.store s where s.household_id = p_household and s.is_default;
  if found then
    return v_store;
  end if;
  -- L'ancienne appli ne crée pas de magasin : seul ce chemin en fait un par défaut, sous ce nom. Un premier cochage
  -- concurrent attend l'insertion de l'autre, puis la reprend.
  insert into public.store (household_id, name, is_default) values (p_household, 'Mon magasin', true)
  on conflict (household_id, name) do update set is_default = true
  returning id into v_store;
  return v_store;
end $$;

create function private.cuisiner_apprend_l_ordre_des_rayons() returns trigger
language plpgsql security definer set search_path = '' as $$
declare
  v_aisle text;
  v_rank int;
begin
  if tg_op = 'UPDATE' and old.checked_at is not null
     and private.jour_de_paris(old.checked_at) = private.jour_de_paris(new.checked_at) then
    return null;
  end if;
  select coalesce(new.aisle, private.cuisiner_rayon(f.name, f.ciqual_group, f.ciqual_subgroup))
    into v_aisle
    from (select) as line
    left join public.food f on f.id = new.food_id;
  select count(*) into v_rank
    from public.shopping_line l
   where l.household_id = new.household_id and l.checked_at <= new.checked_at
     and private.jour_de_paris(l.checked_at) = private.jour_de_paris(new.checked_at);
  perform private.apprend_le_rayon(private.cuisiner_magasin_du_foyer(new.household_id), v_aisle, v_rank);
  return null;
end $$;

create trigger shopping_line_apprend_le_rayon after insert or update of checked_at on public.shopping_line
  for each row when (new.checked_at is not null)
  execute function private.cuisiner_apprend_l_ordre_des_rayons();

create or replace function public.cuisiner_lit_la_liste() returns jsonb
language sql stable security definer set search_path = '' as $$
  with household as materialized (
    select public.current_household() as id
  ),
  line as materialized (
    select l.*, s.added_by
      from household h
     cross join lateral private.cuisiner_liste(h.id) l
      left join public.shopping_line s on s.household_id = h.id and s.line_key = l.line_key
  ),
  shown as (
    select l.state, l.aisle, l.label, l.line_key,
           jsonb_build_object(
             'line_key', l.line_key, 'name', l.label, 'state', l.state, 'to_buy', to_buy.quantities,
             'at_home', at_home.quantities, 'at_home_unknown', l.at_home_unknown, 'taken', l.taken,
             'checked_by', l.checked_by, 'added_by', l.added_by, 'needs', l.needs,
             'for', jsonb_build_object('recipes', recipes.list, 'manual', l.manual),
             'recurring', l.recurring, 'last_price_age_days', price.age_days, 'version', l.version) as body
      from line l
     cross join household h
     cross join lateral (
       select coalesce(jsonb_agg(jsonb_build_object('amount', q.value, 'unit', q.key)
                                 order by array_position(array['g', 'cl', 'piece'], q.key)), '[]') as quantities
         from jsonb_each(l.to_buy) q) to_buy
     cross join lateral (
       select coalesce(jsonb_agg(jsonb_build_object('amount', q.value, 'unit', q.key)
                                 order by array_position(array['g', 'cl', 'piece'], q.key)), '[]') as quantities
         from jsonb_each(l.at_home) q) at_home
     cross join lateral (
       select coalesce(jsonb_agg(jsonb_build_object('recipe_id', r.recipe_id, 'title', r.title)
                                 order by r.title, r.recipe_id), '[]') as list
         from unnest(l.recipe_ids) as x (recipe_id)
        cross join lateral (
          select x.recipe_id,
                 (select c.title_copy
                    from public.cook_session_recipe c
                    join public.cook_session s on s.id = c.session_id
                   where s.household_id = h.id and c.recipe_id = x.recipe_id
                   order by s.created_at desc, s.id
                   limit 1) as title) r) recipes
     cross join lateral (
       select private.jour_de_paris(public.maintenant()) - private.jour_de_paris(max(p.last_seen_at)) as age_days
         from public.household_price p
        where p.household_id = h.id and p.food_id = l.food_id
          and p.last_seen_at > public.maintenant() - interval '12 months') price
  ),
  aisle as (
    select s.aisle,
           jsonb_agg(s.body order by s.state = 'checked', lower(s.label), s.line_key) as lines,
           array_position(array['produce', 'butcher_fish', 'chilled', 'frozen', 'dry_savory', 'dry_sweet', 'drinks',
                                'cleaning', 'hygiene', 'other'], s.aisle) as spec_rank
      from shown s
     where s.state <> 'at_home'
     group by s.aisle
  )
  select jsonb_build_object(
           'aisles', (select coalesce(jsonb_agg(jsonb_build_object('aisle', a.aisle, 'lines', a.lines)
                                                order by coalesce(o.position, a.spec_rank), a.spec_rank), '[]')
                        from aisle a
                        left join public.store st on st.household_id = h.id and st.is_default
                        left join public.aisle_order o on o.store_id = st.id and o.aisle = a.aisle),
           'at_home', (select coalesce(jsonb_agg(s.body order by lower(s.label), s.line_key), '[]')
                         from shown s where s.state = 'at_home'),
           'counts', (select jsonb_build_object('done', count(*) filter (where l.state = 'checked'),
                                                'total', count(*) filter (where l.state <> 'at_home'))
                        from line l),
           'estimate_cents', private.cuisiner_estimation(h.id,
             (select coalesce(jsonb_agg(jsonb_build_object('food_id', l.food_id, 'to_buy', l.to_buy,
                                                           'piece_grams', l.piece_grams)), '[]')
                from line l
               where l.food_id is not null and l.state in ('to_buy', 'to_resume', 'partly'))),
           'checked_by', (select coalesce(jsonb_object_agg(p.id, jsonb_build_object('name', p.display_name)), '{}')
                            from public.user_profile p
                           where p.id in (select l.checked_by from line l)),
           'added_by', (select coalesce(jsonb_object_agg(p.id, jsonb_build_object('name', p.display_name)), '{}')
                          from public.user_profile p
                         where p.id in (select l.added_by from line l)),
           'last_aisle_of_other', (select jsonb_build_object('person_id', l.checked_by, 'aisle', l.aisle,
                                                             'checked_at', l.checked_at)
                                     from line l
                                    where l.checked_by <> auth.uid()
                                    order by l.checked_at desc, l.line_key
                                    limit 1))
    from household h
   where h.id is not null
$$;

revoke all on function private.apprend_le_rayon(uuid, text, int), private.cuisiner_magasin_du_foyer(uuid),
  private.cuisiner_apprend_l_ordre_des_rayons(), public.cuisiner_lit_la_liste()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_lit_la_liste() to authenticated;
