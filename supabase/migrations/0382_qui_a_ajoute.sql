-- ═══════════════════════════════════════════════════════════════════════════
-- 0382 · QUI A AJOUTÉ UNE LIGNE À LA MAIN (plan Cuisiner, voie courses ; spec § 9.2, § 9.3)
--
-- L'écran des courses dit « ajouté par Léa » sous une ligne ajoutée à la main ; 0376 ne le gardait pas.
--  - `public.shopping_line.added_by` : la personne qui a demandé l'article par « Ajouter un article » ou par le bloc
--    `item` de Popote (`public.cuisiner_ajoute_un_article`), au premier ajout comme quand un article pris ou retiré
--    revient à acheter. Un article déjà à acheter, redemandé, garde qui l'a ajouté. Aucun autre geste ne l'écrit :
--    une ligne d'une recette, ou gardée par « Je repasserai », n'a été ajoutée par personne.
--  - `public.cuisiner_lit_la_liste()` rend `added_by` sur chaque ligne (nul : pas ajoutée à la main), et le nom de
--    ces personnes dans `added_by`, comme `checked_by`. Une ligne retirée n'est plus sur la liste (0377).
--
-- Écart au plan (issue #766) : le plan ne le rend pas (0376) ; l'écran le demande. Défaut révisable.
--
-- VERROUS (A4) : inchangés, ceux de 0376 et de 0373.
-- COMPATIBLE avec l'appli en ligne : une colonne nulle qu'elle n'écrit pas, un champ de plus dans ce qu'elle lit.
-- RETOUR ARRIÈRE : remettre les corps de `public.cuisiner_ajoute_un_article` (0376) et de
--   `public.cuisiner_lit_la_liste` (0373), puis `alter table public.shopping_line drop column added_by;`
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.shopping_line add column added_by uuid references public.user_profile (id) on delete set null;

create or replace function public.cuisiner_ajoute_un_article(p_op uuid, p_label text, p_quantity jsonb) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_name constant text := btrim(regexp_replace(p_label, '\s+', ' ', 'g'));
  v_quantity jsonb := nullif(p_quantity, 'null');
  v_article record;
  v_key text;
  v_line public.shopping_line;
  v_version int;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if v_quantity is not null then
    v_quantity := private.cuisiner_quantite_prise(jsonb_build_array(v_quantity)) -> 0;
  end if;
  if p_op is null or coalesce(v_name, '') = '' or char_length(v_name) > 80
     or (v_quantity is null and nullif(p_quantity, 'null') is not null) then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;

  select * into v_line from public.shopping_line l where l.household_id = v_household and l.operation_id = p_op;
  if found then
    return jsonb_build_object('status', 'replay', 'line_key', v_line.line_key, 'version', v_line.version);
  end if;

  select * into v_article from private.cuisiner_devine_l_article(v_name);
  v_key := private.cuisiner_cle_d_un_libelle(v_article.label);
  -- Une création concurrente de la même ligne : l'insertion attend la sienne, puis la ligne se relit verrouillée.
  loop
    insert into public.shopping_line (household_id, line_key, label, aisle, detached, detached_amount, detached_unit,
                                      operation_id, added_by)
    values (v_household, v_key, v_article.label, v_article.aisle, true, (v_quantity ->> 'amount')::numeric,
            v_quantity ->> 'unit', p_op, auth.uid())
    on conflict (household_id, line_key) do nothing
    returning version into v_version;
    if v_version is not null then
      return jsonb_build_object('status', 'ok', 'line_key', v_key, 'version', v_version);
    end if;
    select * into v_line from public.shopping_line l
     where l.household_id = v_household and l.line_key = v_key
       for update;
    exit when found;
  end loop;

  if v_line.operation_id = p_op then
    return jsonb_build_object('status', 'replay', 'line_key', v_key, 'version', v_line.version);
  end if;
  if v_line.removed_at is null and v_line.checked_at is null then
    return jsonb_build_object('status', 'already_done', 'line_key', v_key, 'version', v_line.version);
  end if;

  perform 1 from public.stock_item i
   where i.household_id = v_household and i.shopping_line_id = v_key
   order by i.id
     for update;
  update public.stock_item i set shopping_line_id = null
   where i.household_id = v_household and i.shopping_line_id = v_key;
  update public.shopping_line l
     set detached_amount = (v_quantity ->> 'amount')::numeric, detached_unit = v_quantity ->> 'unit', taken = null,
         checked_by = null, checked_at = null, resume_later = false, removed_at = null, operation_id = p_op,
         added_by = auth.uid()
   where l.household_id = v_household and l.line_key = v_key
  returning l.version into v_version;
  return jsonb_build_object('status', 'ok', 'line_key', v_key, 'version', v_version);
end $$;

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
             'recurring', l.recurring, 'version', l.version) as body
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
  ),
  aisle as (
    select s.aisle,
           jsonb_agg(s.body order by s.state = 'checked', lower(s.label), s.line_key) as lines
      from shown s
     where s.state <> 'at_home'
     group by s.aisle
  )
  select jsonb_build_object(
           'aisles', (select coalesce(jsonb_agg(jsonb_build_object('aisle', a.aisle, 'lines', a.lines)
                                                order by array_position(array['produce', 'butcher_fish', 'chilled',
                                                  'frozen', 'dry_savory', 'dry_sweet', 'drinks', 'cleaning', 'hygiene',
                                                  'other'], a.aisle)), '[]')
                        from aisle a),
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

revoke all on function public.cuisiner_ajoute_un_article(uuid, text, jsonb), public.cuisiner_lit_la_liste()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_ajoute_un_article(uuid, text, jsonb), public.cuisiner_lit_la_liste()
  to authenticated;
