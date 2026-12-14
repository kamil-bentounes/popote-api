-- ═══════════════════════════════════════════════════════════════════════════
-- 0700 · LA LISTE DE COURSES NE NOMME PAS UN ALIMENT À CONFIRMER (spec Cuisiner § 9 ; issue #1163)
--
-- La liste rangeait chaque ligne de recette sous l'aliment reconnu, même quand la reconnaissance n'était pas sûre :
-- « 200 g de haricots noirs », reconnu « Lieu noir » à 0,5, se lisait « Lieu noir », s'ajoutait au vrai lieu noir
-- d'une autre recette, se couvrait de son placard, et le prix du poisson estimait le menu. Les recettes héritées de
-- l'ancienne appli en ont environ 4 600.
--
-- Une ligne dont l'aliment n'est pas sûr (`private.aliment_sur`, 0662 : l'état écrit prime, sinon 0,80 de confiance)
-- devient un besoin à elle, identifié par la ligne de recette au lieu de l'aliment :
-- 1. `private.cuisiner_besoins_par_recette` (0379) : `food_id` y vaut l'identifiant de la ligne de recette. Tout ce
--    qui se range par aliment sans lire `public.food` la traite donc à part : les « Je les ai », « Garde-les », « On
--    fait sans » (`cook_need_override.food_id`, sans clé étrangère), le placard, les remplaçants (aucun), le poids
--    (inconnu : la ligne compte dans sa recette) et le prix (aucun : l'estimation d'un menu qui la demande est
--    inconnue, plutôt que fausse). Le filtre des assaisonnements reste celui de 0379.
-- 2. `private.cuisiner_cle_a_confirmer(ligne de recette)` : sa clé de liste, `label:a-confirmer--<ligne>`. Elle tient
--    dans le motif du contrat (`label:[a-z0-9-]{1,80}`), et un article ajouté à la main ne peut pas la prendre : sa
--    clé n'a jamais deux tirets de suite (0376).
-- 3. `private.cuisiner_liste` (0372) : la ligne se lit sous le texte de la recette, sans aliment (`food_id` nul),
--    au rayon « autre ». Elle gagne `need_id`, l'identité du besoin (l'aliment, ou la ligne de recette), que les
--    gestes passent aux overrides et aux remplacements ; une ligne cochée vit tant qu'une session la demande, par sa
--    clé. Cochée, elle entre au placard sous ce texte, sans aliment (0381, inchangé) ; ce qu'elle y a fait entrer
--    la couvre, comme le placard couvre un aliment.
-- 4. Les gestes qui écrivent ou lisent un override reprennent `need_id` : « Retirer » (0377, qui supprime aussi une
--    ligne à confirmer au lieu de la marquer retirée), « Je n'en ai plus » (0378), « J'ai fini » et « Non, j'en ai »
--    (0380), « Pas trouvé » (0622). Le reste de leur corps est celui d'avant. « D'accord » (0622) et les questions de
--    remplacement (0623) lisent `food_id`, nul ici : ils refusent ou ne proposent rien, sans changer.
--
-- Hors de la liste, « Il me manque » en cuisine (0407) nomme encore l'aliment reconnu : une ligne à confirmer y
-- passe pour un ingrédient que rien ne compte (suite notée dans la PR).
--
-- NUMÉRO : après 0622 (dernière version de `cuisiner_pas_trouve`) et 0662 (`aliment_sur`) ; la tranche 0600-0609
-- passerait avant elles sur une base neuve.
-- DROITS : les fonctions privées, à personne (leurs appelants sont `security definer`) ; les publiques,
-- `authenticated` seul, redit ici. `cuisiner_liste` change de type de retour : elle se recrée, ses droits aussi.
-- VERROUS : aucun nouveau ; ceux des gestes sont ceux d'avant.
-- COMPATIBLE avec l'appli en ligne : mêmes signatures publiques, mêmes réponses ; une ligne à confirmer quitte celle
-- de l'aliment pour une ligne `label:` que le contrat connaît déjà. Une coche déjà prise sous l'aliment y reste.
-- RETOUR ARRIÈRE : rejouer, avec leurs `revoke` et `grant`, `private.cuisiner_besoins_par_recette` de 0379,
--   `public.cuisiner_retire_une_ligne` de 0377, `public.cuisiner_sort_du_placard` de 0378,
--   `public.cuisiner_finit_les_courses` et `public.cuisiner_en_ai` de 0380, `public.cuisiner_pas_trouve` de 0622
--   (`create or replace`) ; `drop function private.cuisiner_liste(uuid)` puis la recréer de 0372 ; enfin
--   `drop function private.cuisiner_cle_a_confirmer(uuid)`. Les lignes cochées sous une clé à confirmer restent dans
--   `shopping_line` et quittent la liste ; leurs overrides restent sans effet.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── 1 et 2. Le besoin d'une ligne à confirmer, et sa clé ─────────────────────
create function private.cuisiner_cle_a_confirmer(p_ingredient uuid) returns text
language sql immutable set search_path = '' as $$
  select 'label:a-confirmer--' || p_ingredient
$$;

comment on column public.cook_need_override.food_id is
  'L''aliment du besoin, ou la ligne de recette quand son aliment est à confirmer (0700) : pas de clé étrangère.';

create or replace function private.cuisiner_besoins_par_recette(p_household uuid, p_hypothese jsonb default null)
returns table (session_id uuid, rank int, recipe_id uuid, ingredient_food_id uuid, food_id uuid, amount numeric,
               unit text)
language sql stable set search_path = '' as $$
  with active as (
    select s.id, s.state in ('cooking', 'paused', 'to_store') as in_kitchen, s.created_at
      from public.cook_session s
     where s.household_id = p_household
       and s.state in ('menu', 'shopping', 'ready', 'cooking', 'paused', 'to_store')
  ),
  ranked as (
    select a.id,
           case when a.in_kitchen then 0
                else row_number() over (partition by a.in_kitchen order by a.created_at, a.id) end::int as rank
      from active a
  ),
  hypothesis as (
    select r.id as session_id
      from ranked r
     where r.id = (p_hypothese ->> 'session_id')::uuid
  ),
  menu as (
    select m.session_id, m.recipe_id, m.servings
      from public.cook_session_recipe m
      join ranked r on r.id = m.session_id
     where m.dropped_at is null
       and not exists (select 1 from hypothesis h where h.session_id = m.session_id)
    union all
    select h.session_id, (proposed ->> 'recipe_id')::uuid, (proposed ->> 'servings')::int
      from hypothesis h
     cross join jsonb_array_elements(p_hypothese -> 'recipes') proposed
     where (proposed ->> 'servings')::int between 1 and 20
  ),
  ingredient_needs as (
    select m.session_id, m.recipe_id,
           case when private.aliment_sur(i.state, i.confidence) then i.food_id else i.id end as food_id,
           quantity.amount, quantity.unit
      from menu m
      join public.recipe r on r.id = m.recipe_id
                          and (r.owner_household_id is null or r.owner_household_id = p_household)
      join public.recipe_ingredient i on i.recipe_id = r.id
      join public.food f on f.id = i.food_id
      left join lateral private.cuisiner_en_unite_de_liste(i.qty, i.unit) measure on true
     cross join lateral (
       -- La première lecture qui donne une quantité : la mesure ou la pièce, les grammes de référence, le compte.
       select candidate.amount * m.servings / coalesce(r.yield_servings, m.servings) as amount, candidate.unit
         from (values (1, measure.amount, measure.unit),
                      (2, i.grams_reference, 'g'),
                      (3, i.qty, 'piece')) as candidate (priority, amount, unit)
        where candidate.amount > 0
        order by candidate.priority
        limit 1
     ) quantity
     where case when i.state is not null then i.state not in ('seasoning', 'no_quantity', 'not_recognized')
                else i.unit is distinct from 'pincée'
                     and (i.grams_reference is not null
                          or coalesce(f.ciqual_subgroup, '') not in ('sels', 'épices', 'herbes')) end
  ),
  substitutions as (
    select c.session_id, c.recipe_id, c.from_food_id, c.to_food_id, c.to_amount, c.to_unit
      from public.cook_substitution c
      join public.food f on f.id = c.to_food_id
     where exists (select 1 from ingredient_needs n
                    where n.session_id = c.session_id and n.recipe_id = c.recipe_id and n.food_id = c.from_food_id)
  ),
  needs as (
    select n.session_id, n.recipe_id, n.food_id as ingredient_food_id, n.food_id, n.amount, n.unit
      from ingredient_needs n
     where not exists (select 1 from substitutions c
                        where c.session_id = n.session_id and c.recipe_id = n.recipe_id
                          and c.from_food_id = n.food_id)
    union all
    select c.session_id, c.recipe_id, c.from_food_id, c.to_food_id, c.to_amount, c.to_unit
      from substitutions c
  )
  select n.session_id, r.rank, n.recipe_id, n.ingredient_food_id, n.food_id, n.amount, n.unit
    from needs n
    join ranked r on r.id = n.session_id
   where not exists (select 1 from public.cook_need_override o
                      where o.session_id = n.session_id and o.food_id = n.food_id and o.mode = 'without')
$$;

-- ── 3. La liste ──────────────────────────────────────────────────────────────
drop function private.cuisiner_liste(uuid);

create function private.cuisiner_liste(p_household uuid)
returns table (line_key text, food_id uuid, label text, aisle text, state text, to_buy jsonb, at_home jsonb,
               at_home_unknown boolean, piece_grams numeric, taken jsonb, checked_by uuid, checked_at timestamptz, needs jsonb,
               recipe_ids uuid[], manual boolean, recurring boolean, version int, sessions uuid[], covered uuid[],
               need_id uuid)
language sql stable set search_path = '' as $$
  with clock as materialized (
    select public.maintenant() - interval '24 hours' as day_ago
  ),
  need as materialized (
    select b.session_id, b.rank, b.food_id as need_id,
           coalesce(private.cuisiner_cle_a_confirmer(doubtful.id), 'food:' || b.food_id) as line_key,
           case when doubtful.id is null then b.food_id end as food_id,
           case when doubtful.id is not null
                then coalesce(nullif(left(btrim(doubtful.raw_text), 80), ''), 'Ingrédient à confirmer') end as label,
           b.amount, b.unit, b.recipe_ids
      from private.cuisiner_besoins(p_household) b
      left join public.recipe_ingredient doubtful on doubtful.id = b.food_id
  ),
  saved as (
    select l.*,
           l.checked_at is not null and (
             l.checked_at > c.day_ago
             or (not l.detached and exists (
               select 1 from public.cook_session s
                where s.household_id = p_household and s.created_at <= l.checked_at
                  and (exists (select 1 from need n where n.session_id = s.id and n.line_key = l.line_key)
                       or (s.state in ('stored', 'stopped', 'cancelled') and s.ended_at > c.day_ago
                           and (exists (select 1 from public.cook_session_recipe r
                                          join public.recipe_ingredient i on i.recipe_id = r.recipe_id
                                         where r.session_id = s.id and r.dropped_at is null
                                           and l.line_key = case when private.aliment_sur(i.state, i.confidence)
                                                                 then 'food:' || i.food_id
                                                                 else private.cuisiner_cle_a_confirmer(i.id) end)
                                or exists (select 1 from public.cook_substitution x
                                            where x.session_id = s.id and x.to_food_id = l.food_id))))))
           ) as alive
      from public.shopping_line l
     cross join clock c
     where l.household_id = p_household and l.removed_at is null
  ),
  food as (
    select n.food_id from need n where n.food_id is not null
    union
    select l.food_id from saved l where l.food_id is not null
  ),
  weight as (
    select f.food_id,
           coalesce((select h.grams from public.household_unit_weight h
                      where h.household_id = p_household and h.food_id = f.food_id and h.actif
                      order by h.observations desc, h.unit_label limit 1),
                    (select w.grams from public.unit_weight w
                      where w.food_id = f.food_id order by w.confidence desc, w.label limit 1)) as grams
      from food f
  ),
  computed as (
    select r.*
      from private.cuisiner_repartit(
             (select coalesce(jsonb_agg(jsonb_build_object('session', n.session_id, 'rank', n.rank, 'key', n.line_key,
                                                           'amount', n.amount, 'unit', n.unit)), '[]')
                from need n),
             -- Sans aliment, seul ce qu'une ligne à confirmer a fait entrer au placard la couvre.
             (select coalesce(jsonb_agg(jsonb_build_object('key', coalesce('food:' || i.food_id, i.shopping_line_id),
                                                           'amount', m.amount, 'unit', m.unit)), '[]')
                from public.stock_item i
                left join lateral private.cuisiner_en_unite_de_liste(i.quantity, i.unit) m on true
               where i.household_id = p_household
                 and (i.food_id in (select f.food_id from food f)
                      or (i.food_id is null
                          and i.shopping_line_id in (select n.line_key from need n where n.food_id is null)))),
             (select coalesce(jsonb_object_agg('food:' || w.food_id, w.grams), '{}')
                from weight w where w.grams is not null),
             (select coalesce(jsonb_agg(jsonb_build_object(
                                'session', o.session_id,
                                'key', coalesce(private.cuisiner_cle_a_confirmer(doubtful.id), 'food:' || o.food_id),
                                'mode', o.mode)), '[]')
                from public.cook_need_override o
                left join public.recipe_ingredient doubtful on doubtful.id = o.food_id
               where o.session_id in (select n.session_id from need n)),
             (select coalesce(jsonb_agg(jsonb_build_object('key', l.line_key, 'amount', l.detached_amount,
                                                           'unit', l.detached_unit)), '[]')
                from saved l where l.detached and l.checked_at is null),
             (select coalesce(jsonb_agg(l.line_key), '[]') from saved l where l.alive)) r
  ),
  line_need as (
    select n.line_key, n.food_id, n.need_id, n.label,
           jsonb_agg(jsonb_build_object('session_id', n.session_id, 'amount', n.amount, 'unit', n.unit)
                     order by n.rank, n.unit) as needs,
           array(select distinct recipe from need m cross join unnest(m.recipe_ids) recipe
                  where m.line_key = n.line_key order by recipe) as recipe_ids
      from need n
     group by n.line_key, n.food_id, n.need_id, n.label
  )
  select c.line_key,
         coalesce(l.food_id, n.food_id),
         coalesce(l.label, n.label, f.name),
         coalesce(l.aisle, private.cuisiner_rayon(f.name, f.ciqual_group, f.ciqual_subgroup)),
         case when c.state = 'to_buy' and l.resume_later then 'to_resume' else c.state end,
         c.to_buy,
         c.at_home,
         c.at_home_unknown,
         w.grams,
         case when l.alive then l.taken end,
         case when l.alive then l.checked_by end,
         case when l.alive then l.checked_at end,
         coalesce(n.needs, '[]'),
         coalesce(n.recipe_ids, '{}'),
         coalesce(l.detached, false),
         coalesce(l.recurring, false),
         coalesce(l.version, 0),
         c.sessions::uuid[],
         c.covered::uuid[],
         n.need_id
    from computed c
    left join saved l on l.line_key = c.line_key
    left join line_need n on n.line_key = c.line_key
    left join public.food f on f.id = coalesce(l.food_id, n.food_id)
    left join weight w on w.food_id = f.id
$$;

-- ── 4. Les gestes : le corps d'avant, l'identité du besoin ───────────────────
create or replace function public.cuisiner_retire_une_ligne(p_line text, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_line record;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_line is null or p_version is null or p_version < 0 then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;

  perform 1 from public.shopping_line l where l.household_id = v_household and l.line_key = p_line for update;
  select * into v_line from private.cuisiner_liste(v_household) l where l.line_key = p_line;
  if not found then
    return jsonb_build_object('status', 'already_done');
  end if;
  if v_line.version <> p_version then
    return jsonb_build_object('status', 'ligne_changee');
  end if;

  if jsonb_array_length(v_line.needs) > 0 then
    return jsonb_build_object('status', 'remove_recipe', 'recipes', (
      select coalesce(jsonb_agg(jsonb_build_object('session_id', n.session_id, 'recipe_id', n.recipe_id,
                                                   'title', r.title_copy)
                                order by n.rank, r.position), '[]')
        from (select distinct b.session_id, b.rank, x.recipe_id
                from private.cuisiner_besoins(v_household) b
               cross join unnest(b.recipe_ids) x (recipe_id)
               where b.food_id = v_line.need_id) n
        join public.cook_session_recipe r on r.session_id = n.session_id and r.recipe_id = n.recipe_id));
  end if;

  -- Une ligne à confirmer se supprime comme celle d'un aliment : marquée retirée, elle ne pourrait plus se cocher.
  if p_line like 'label:%' and p_line not like 'label:a-confirmer--%' then
    update public.shopping_line l set removed_at = public.maintenant(), recurring = false, recurring_since = null
     where l.household_id = v_household and l.line_key = p_line;
  else
    perform 1 from public.stock_item i
     where i.household_id = v_household and i.shopping_line_id = p_line
     order by i.id
       for update;
    update public.stock_item i set shopping_line_id = null
     where i.household_id = v_household and i.shopping_line_id = p_line;
    delete from public.shopping_line l where l.household_id = v_household and l.line_key = p_line;
  end if;
  return jsonb_build_object('status', 'ok');
end $$;

create or replace function public.cuisiner_sort_du_placard(p_line text, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_line record;
  v_session uuid;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_line is null or p_version is null or p_version < 0 then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;

  perform 1 from public.cook_session s
   where s.household_id = v_household and s.state in ('menu', 'shopping', 'ready', 'cooking', 'paused', 'to_store')
   order by s.id
     for update;
  perform 1 from public.shopping_line l where l.household_id = v_household and l.line_key = p_line for update;

  select * into v_line from private.cuisiner_liste(v_household) l where l.line_key = p_line;
  if not found then
    return jsonb_build_object('status', 'ligne_changee');
  end if;
  if not exists (select 1 from public.stock_item i
                  where i.household_id = v_household and i.food_id = v_line.food_id)
     and not exists (select 1 from public.cook_need_override o
                      where o.session_id = any(v_line.sessions) and o.food_id = v_line.need_id and o.mode in ('have', 'kept')) then
    return jsonb_build_object('status', 'already_done', 'version', v_line.version);
  end if;
  if v_line.state <> 'at_home' or v_line.version <> p_version then
    return jsonb_build_object('status', 'ligne_changee');
  end if;

  perform 1 from public.stock_item i
   where i.household_id = v_household and i.food_id = v_line.food_id
   order by i.id
     for update;
  delete from public.stock_item i where i.household_id = v_household and i.food_id = v_line.food_id;
  delete from public.cook_need_override o
   where o.session_id = any(v_line.sessions) and o.food_id = v_line.need_id and o.mode in ('have', 'kept');

  foreach v_session in array v_line.sessions loop
    perform private.cuisiner_recalcule_l_etat(v_session);
  end loop;
  return jsonb_build_object('status', 'ok', 'version', v_line.version);
end $$;

create or replace function public.cuisiner_finit_les_courses(p_session uuid, p_mode text) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_state text;
  v_left jsonb;
  v_blocking text[];
  v_kept text[];
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_mode is null or p_mode not in ('have_them', 'keep_them', 'remove') then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;

  perform 1 from public.cook_session s
   where s.household_id = v_household and s.state in ('menu', 'shopping', 'ready', 'cooking', 'paused', 'to_store')
   order by s.id
     for update;
  select s.state into v_state from public.cook_session s where s.id = p_session and s.household_id = v_household;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if v_state not in ('menu', 'shopping', 'ready') then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_state);
  end if;

  select coalesce(jsonb_agg(jsonb_build_object(
           'key', l.line_key, 'food', l.food_id, 'need', l.need_id, 'label', left(l.label, 80), 'to_buy', l.to_buy,
           'blocks', (l.state = 'partly' and p_mode = 'keep_them') or (p_mode <> 'have_them' and exists (
             select 1 from private.cuisiner_a_remplacer(v_household, l.need_id, array[p_session]) t
              where not private.cuisiner_ingredient_mineur(t.recipe_id, t.from_food_id))))
         order by l.line_key), '[]')
    into v_left
    from private.cuisiner_liste(v_household) l
   where p_session = any(l.sessions) and not p_session = any(l.covered)
     and l.state in ('to_buy', 'to_resume', 'partly');
  v_blocking := array(select r.key from jsonb_to_recordset(v_left) r (key text, blocks boolean) where r.blocks);
  v_kept := array(select r.key from jsonb_to_recordset(v_left) r (key text, blocks boolean) where not r.blocks);

  insert into public.cook_need_override (session_id, food_id, mode)
  select p_session, r.need, case p_mode when 'have_them' then 'have' when 'keep_them' then 'kept' else 'without' end
    from jsonb_to_recordset(v_left) r (need uuid, blocks boolean)
   where not r.blocks
  on conflict (session_id, food_id) do update set mode = excluded.mode;

  if p_mode = 'keep_them' then
    perform 1 from public.shopping_line l
     where l.household_id = v_household and l.line_key in (select r.key from jsonb_to_recordset(v_left) r (key text))
     order by l.line_key
       for update;
    -- Une ligne à acheter n'est pas prise : une coche qu'elle porte encore est vieille, son lien au placard aussi.
    perform 1 from public.stock_item i
     where i.household_id = v_household and i.shopping_line_id = any(v_kept)
     order by i.id
       for update;
    update public.stock_item i set shopping_line_id = null
     where i.household_id = v_household and i.shopping_line_id = any(v_kept);

    with left_over as (
      select r.key, r.food, r.label,
             (select case when count(*) = 1 then jsonb_build_object('amount', min(d.amount), 'unit', min(d.unit)) end
                from (select b.key as unit, b.value::numeric - coalesce((a.to_buy ->> b.key)::numeric, 0) as amount
                        from jsonb_each_text(r.to_buy) b) d
               where d.amount > 0) as quantity
        from jsonb_to_recordset(v_left) r (key text, food uuid, label text, to_buy jsonb, blocks boolean)
        left join private.cuisiner_liste(v_household) a on a.line_key = r.key
       where not r.blocks
    )
    insert into public.shopping_line (household_id, line_key, food_id, label, detached, detached_amount,
                                      detached_unit, resume_later)
    select v_household, o.key, o.food, o.label, true, (o.quantity ->> 'amount')::numeric, o.quantity ->> 'unit', true
      from left_over o
    on conflict (household_id, line_key) do update
       set detached = true, resume_later = true, taken = null, checked_by = null, checked_at = null,
           detached_amount = case when not shopping_line.detached or shopping_line.checked_at is not null
                                    then excluded.detached_amount
                                  when shopping_line.detached_unit = excluded.detached_unit
                                    then shopping_line.detached_amount + excluded.detached_amount end,
           detached_unit = case when not shopping_line.detached or shopping_line.checked_at is not null
                                  then excluded.detached_unit
                                when shopping_line.detached_unit = excluded.detached_unit
                                  then shopping_line.detached_unit end;

    insert into public.shopping_line (household_id, line_key, food_id, label, resume_later)
    select v_household, r.key, r.food, r.label, true
      from jsonb_to_recordset(v_left) r (key text, food uuid, label text, blocks boolean)
     where r.blocks
    on conflict (household_id, line_key) do update set resume_later = true where not shopping_line.resume_later;
  end if;

  if p_mode = 'remove' and cardinality(v_kept) > 0 then
    perform private.cuisiner_menu_change(p_session);
  else
    perform private.cuisiner_recalcule_l_etat(p_session);
  end if;
  return jsonb_build_object('status', 'ok', 'blocking', to_jsonb(v_blocking),
                            'state', (select s.state from public.cook_session s where s.id = p_session));
end $$;

create or replace function public.cuisiner_en_ai(p_line text, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_line record;
  v_open uuid[];
  v_waiting uuid[];
  v_session uuid;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_line is null or p_version is null or p_version < 0 then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;

  perform 1 from public.cook_session s
   where s.household_id = v_household and s.state in ('menu', 'shopping', 'ready', 'cooking', 'paused', 'to_store')
   order by s.id
     for update;

  select * into v_line from private.cuisiner_liste(v_household) l where l.line_key = p_line;
  if found and v_line.state = 'at_home' then
    return jsonb_build_object('status', 'already_done', 'version', v_line.version);
  end if;
  if not found or v_line.state not in ('to_buy', 'to_resume', 'partly') or v_line.version <> p_version then
    return jsonb_build_object('status', 'ligne_changee');
  end if;
  v_open := array(select s from unnest(v_line.sessions) s except select c from unnest(v_line.covered) c);
  if cardinality(v_open) = 0 then
    return jsonb_build_object('status', 'pas_une_recette');
  end if;

  v_waiting := array(select s.id from public.cook_session s where s.id = any(v_open) and s.state <> 'ready');
  insert into public.cook_need_override (session_id, food_id, mode)
  select s, v_line.need_id, 'have' from unnest(v_open) s
  on conflict (session_id, food_id) do update set mode = 'have';
  foreach v_session in array v_open loop
    perform private.cuisiner_recalcule_l_etat(v_session);
  end loop;
  return jsonb_build_object('status', 'ok', 'version', v_line.version,
    'ready', to_jsonb(array(select s.id from public.cook_session s
                             where s.id = any(v_waiting) and s.state = 'ready' order by s.id)));
end $$;

create or replace function public.cuisiner_pas_trouve(p_line text, p_choice text, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_line record;
  v_open uuid[];
  v_waiting uuid[];
  v_session uuid;
  v_version int;
  v_proposal jsonb;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_line is null or p_choice is null or p_choice not in ('replace', 'later', 'without') or p_version is null
     or p_version < 0 then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;

  perform 1 from public.cook_session s
   where s.household_id = v_household and s.state in ('menu', 'shopping', 'ready', 'cooking', 'paused', 'to_store')
   order by s.id
     for update;
  perform 1 from public.shopping_line l where l.household_id = v_household and l.line_key = p_line for update;

  select * into v_line from private.cuisiner_liste(v_household) l where l.line_key = p_line;
  if not found then
    return jsonb_build_object('status', case when p_choice = 'without' then 'already_done' else 'ligne_changee' end);
  end if;
  if p_choice = 'later' and v_line.state in ('to_buy', 'to_resume', 'partly') then
    select l.version into v_version from public.shopping_line l
     where l.household_id = v_household and l.line_key = p_line and l.resume_later;
    if found then
      return jsonb_build_object('status', 'already_done', 'version', v_version);
    end if;
  end if;
  if v_line.state not in ('to_buy', 'to_resume', 'partly') or v_line.version <> p_version then
    return jsonb_build_object('status', 'ligne_changee');
  end if;
  v_open := array(select s from unnest(v_line.sessions) s except select c from unnest(v_line.covered) c);

  if p_choice = 'replace' then
    select jsonb_build_object(
             'food_id', r.food_id, 'name', r.name,
             'aisle', coalesce(saved.aisle, private.cuisiner_rayon(f.name, f.ciqual_group, f.ciqual_subgroup)),
             'quantities', (select jsonb_agg(jsonb_build_object('amount', q.amount, 'unit', q.unit)
                                             order by array_position(array['g', 'cl', 'piece'], q.unit))
                              from (select t.unit, sum(t.amount) as amount
                                      from private.cuisiner_remplacement(v_household, v_line.need_id, v_open,
                                                                         r.food_id) t
                                     group by t.unit) q))
      into v_proposal
      from private.cuisiner_remplacants(v_household, v_line.need_id, v_open) r
      join public.food f on f.id = r.food_id
      left join public.shopping_line saved on saved.household_id = v_household
                                          and saved.line_key = 'food:' || r.food_id
     order by r.preference
     limit 1;
    return jsonb_build_object('status', 'ok', 'proposal', v_proposal,
                              'allergies_known', private.allergies_connues(v_household));
  end if;

  if p_choice = 'later' then
    if v_line.version = 0 then
      insert into public.shopping_line (household_id, line_key, food_id, label, resume_later)
      values (v_household, p_line, v_line.food_id, left(v_line.label, 80), true)
      on conflict (household_id, line_key) do nothing
      returning version into v_version;
      if v_version is null then
        return jsonb_build_object('status', 'ligne_changee');
      end if;
    else
      update public.shopping_line l set resume_later = true
       where l.household_id = v_household and l.line_key = p_line
      returning l.version into v_version;
    end if;
    return jsonb_build_object('status', 'ok', 'version', v_version);
  end if;

  if cardinality(v_open) = 0 then
    return public.cuisiner_retire_une_ligne(p_line, p_version) || jsonb_build_object('ready', '[]'::jsonb);
  end if;
  if exists (
       select 1
         from (select distinct t.session_id, t.recipe_id, t.from_food_id
                 from private.cuisiner_a_remplacer(v_household, v_line.need_id, v_open) t) n
        where not private.cuisiner_ingredient_mineur(n.recipe_id, n.from_food_id)) then
    return jsonb_build_object('status', 'remove_recipe', 'recipes', (
      select coalesce(jsonb_agg(jsonb_build_object('session_id', n.session_id, 'recipe_id', n.recipe_id,
                                                   'title', m.title_copy)
                                order by s.created_at, s.id, m.position), '[]')
        from (select distinct t.session_id, t.recipe_id
                from private.cuisiner_a_remplacer(v_household, v_line.need_id, v_open) t
               where not private.cuisiner_ingredient_mineur(t.recipe_id, t.from_food_id)) n
        join public.cook_session s on s.id = n.session_id
        join public.cook_session_recipe m on m.session_id = n.session_id and m.recipe_id = n.recipe_id));
  end if;

  v_waiting := array(select s.id from public.cook_session s where s.id = any(v_open) and s.state <> 'ready');
  insert into public.cook_need_override (session_id, food_id, mode)
  select s, v_line.need_id, 'without' from unnest(v_open) s
  on conflict (session_id, food_id) do update set mode = 'without';
  foreach v_session in array v_open loop
    perform private.cuisiner_menu_change(v_session);
  end loop;
  return jsonb_build_object('status', 'ok',
    'ready', to_jsonb(array(select s.id from public.cook_session s
                             where s.id = any(v_waiting) and s.state = 'ready' order by s.id)));
end $$;

revoke all on function private.cuisiner_cle_a_confirmer(uuid), private.cuisiner_besoins_par_recette(uuid, jsonb),
  private.cuisiner_liste(uuid), public.cuisiner_retire_une_ligne(text, int), public.cuisiner_sort_du_placard(text, int),
  public.cuisiner_finit_les_courses(uuid, text), public.cuisiner_en_ai(text, int),
  public.cuisiner_pas_trouve(text, text, int)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_retire_une_ligne(text, int), public.cuisiner_sort_du_placard(text, int),
  public.cuisiner_finit_les_courses(uuid, text), public.cuisiner_en_ai(text, int),
  public.cuisiner_pas_trouve(text, text, int)
  to authenticated;
