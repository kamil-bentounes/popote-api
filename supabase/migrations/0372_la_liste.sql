-- ═══════════════════════════════════════════════════════════════════════════
-- 0372 · LA LISTE (plan Cuisiner, voie courses, C2c ; spec § 9.1, § 9.2, § 9.5 ; critères 8, 26, 27, 46)
--
-- La liste de courses du foyer ne s'écrit pas : elle se dérive, à chaque lecture, des besoins des sessions actives
-- (0371), du placard (`stock_item`) et de l'état gardé des lignes (`shopping_line`, 0370).
--  - `private.cuisiner_repartit(...)` : le calcul, pur, que l'oracle de la liste (`tests/unit/_shopping_oracle.py`)
--    juge directement. Par aliment : le placard sert les sessions dans l'ordre du rang (la session en cuisine
--    d'abord) ; ce qui manque, plus les lignes détachées que le placard ne couvre jamais, s'arrondit une seule fois
--    vers le haut (50 g, 10 cl, une pièce). Une pièce se compte en grammes quand son poids est connu, sinon elle reste
--    à part (« Courgettes 300 g + 2 ») ; un placard sans quantité comparable (« un pot ») ne couvre rien et se dit.
--    « Je les ai » et « Garde-les » couvrent la session sans le placard ; « On fait sans » retire le besoin.
--  - `private.cuisiner_liste(foyer)` : une ligne par article, avec son rayon, son état (`to_buy`, `to_resume`,
--    `partly`, `checked`, `at_home`), le poids d'une pièce retenu, ce que chaque session en demande et les sessions
--    qu'elle couvre.
--  - `private.cuisiner_rayon(nom, groupe, sous-groupe)` : le rayon d'un aliment, deviné de sa famille CIQUAL ; celui
--    gardé sur la ligne prime.
--  - `private.cuisiner_besoins_couverts(session)` remplace le corps provisoire de 0335 : une session est couverte
--    quand chaque ligne qui la nomme la couvre. `private.cuisiner_libere_les_besoins` n'a rien à écrire : une session
--    annulée quitte la liste d'elle-même.
--
-- Une ligne cochée (T19) est prise pendant 24 h, ou tant qu'une session du foyer créée avant la coche demande
-- l'aliment, puis 24 h après la fin de cette session. Au-delà, sa coche ne compte plus : une ligne d'aliment
-- redevient ce que les besoins en disent, une ligne détachée disparaît.
--
-- Écarts au plan, relus (issue #573) : un calcul pur en `jsonb` que l'oracle rejoue ; le placard passe par la table
-- des mesures des besoins ; quantités rendues en objets `{unité: quantité}` ; une ligne jamais écrite a la version 0.
--
-- `security invoker`, appelées par les fonctions `security definer` de la liste et de la session : exécutables par
-- aucun rôle de l'application. Le foyer passé en paramètre vient de `current_household()` chez l'appelant.
-- VERROUS : aucun, des lectures.
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves, et deux corps que seules les fonctions de la session
-- appellent.
-- RETOUR ARRIÈRE : `drop function private.cuisiner_liste(uuid), private.cuisiner_repartit(jsonb, jsonb, jsonb,
--   jsonb, jsonb, jsonb), private.cuisiner_rayon(text, text, text);` puis remettre les corps de
--   `private.cuisiner_besoins_couverts` (0335) et `private.cuisiner_libere_les_besoins` (0334).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function private.cuisiner_rayon(p_name text, p_group text, p_subgroup text) returns text
language sql immutable set search_path = '' as $$
  select case
    when p_name ilike '%surgel%' or p_group = 'glaces et sorbets' then 'frozen'
    when p_subgroup = 'herbes' and p_name ilike '%séch%' then 'dry_savory'
    when p_subgroup in ('fruits', 'légumes', 'pommes de terre et autres tubercules', 'herbes') then 'produce'
    when p_subgroup in ('viandes crues', 'poissons crus', 'mollusques et crustacés crus') then 'butcher_fish'
    when p_subgroup in ('légumineuses', 'fruits à coque et graines oléagineuses') then 'dry_savory'
    when p_group in ('viandes, œufs, poissons et assimilés', 'produits laitiers et assimilés',
                     'entrées et plats composés')
      or p_subgroup in ('beurres', 'margarines') then 'chilled'
    when p_group in ('produits céréaliers', 'aides culinaires et ingrédients divers', 'matières grasses')
      then 'dry_savory'
    when p_group = 'produits sucrés' then 'dry_sweet'
    when p_group = 'eaux et autres boissons' then 'drinks'
    else 'other'
  end
$$;

-- Les entrées, des tableaux d'objets à clés texte : `p_needs` [{session, rank, key, amount, unit}] (unités de la
-- liste), `p_pantry` [{key, amount, unit}] (quantité ou unité nulle : pas comparable), `p_piece_grams`
-- {key: grammes}, `p_overrides` [{session, key, mode}], `p_extras` [{key, amount, unit}] (lignes détachées, quantité
-- facultative), `p_taken` [key] (lignes prises). Une ligne par clé demandée, détachée ou prise.
create function private.cuisiner_repartit(p_needs jsonb, p_pantry jsonb, p_piece_grams jsonb, p_overrides jsonb,
                                          p_extras jsonb, p_taken jsonb)
returns table (line_key text, to_buy jsonb, at_home jsonb, at_home_unknown boolean, sessions text[],
               covered text[], state text)
language sql immutable set search_path = '' as $$
  with override as (
    select o.session, o.key, o.mode from jsonb_to_recordset(p_overrides) as o (session text, key text, mode text)
  ),
  wanted as (
    select n.session, n.rank, n.key, n.amount, n.unit
      from jsonb_to_recordset(p_needs) as n (session text, rank int, key text, amount numeric, unit text)
     where not exists (select 1 from override o
                        where o.session = n.session and o.key = n.key and o.mode = 'without')
  ),
  extra as (
    select e.key, e.amount, e.unit from jsonb_to_recordset(p_extras) as e (key text, amount numeric, unit text)
  ),
  taken as (
    select distinct t.key from jsonb_array_elements_text(p_taken) as t (key)
  ),
  line as (
    select w.key from wanted w union select e.key from extra e union select t.key from taken t
  ),
  -- Chaque unité ramenée à la base de sa dimension : une pièce de poids connu pèse ses grammes.
  scale as (
    select l.key, u.unit,
           case when u.unit = 'cl' then 'volume' when u.unit = 'piece' and w.grams is null then 'piece'
                else 'mass' end as dimension,
           case when u.unit = 'piece' then coalesce(w.grams, 1) else 1 end as factor
      from line l
     cross join (values ('g'), ('cl'), ('piece')) as u (unit)
     cross join lateral (select nullif((p_piece_grams ->> l.key)::numeric, 0) as grams) as w
  ),
  open_need as (
    select w.session, w.rank, w.key, w.unit, s.dimension, w.amount * s.factor as base
      from wanted w
      join scale s on s.key = w.key and s.unit = w.unit
     where not exists (select 1 from override o
                        where o.session = w.session and o.key = w.key and o.mode in ('have', 'kept'))
  ),
  counted_extra as (
    select e.key, e.unit, s.dimension, e.amount * s.factor as base
      from extra e
      join scale s on s.key = e.key and s.unit = e.unit
     where e.amount is not null
  ),
  -- L'unité rendue par dimension : la seule demandée, sinon des grammes.
  display as (
    select d.key, d.dimension, case when count(distinct d.unit) = 1 then min(d.unit) else 'g' end as unit
      from (select key, dimension, unit from open_need union all select key, dimension, unit from counted_extra) d
     group by d.key, d.dimension
  ),
  pantry as (
    select p.key, p.unit, p.amount, s.dimension, p.amount * s.factor as base,
           p.amount is not null and d.dimension is not null as counted
      from jsonb_to_recordset(p_pantry) as p (key text, amount numeric, unit text)
      join line l on l.key = p.key
      left join scale s on s.key = p.key and s.unit = p.unit
      left join display d on d.key = s.key and d.dimension = s.dimension
  ),
  stock as (
    select p.key, p.dimension, sum(p.base) as amount from pantry p where p.counted group by p.key, p.dimension
  ),
  demand as (
    select n.key, n.dimension, n.rank, n.session, sum(n.base) as amount
      from open_need n
     group by n.key, n.dimension, n.rank, n.session
  ),
  served as (
    select d.key, d.session, d.dimension, d.amount,
           least(d.amount, greatest(0, coalesce(s.amount, 0) - coalesce(sum(d.amount) over (
             partition by d.key, d.dimension order by d.rank, d.session
             rows between unbounded preceding and 1 preceding), 0))) as served
      from demand d
      left join stock s on s.key = d.key and s.dimension = d.dimension
  ),
  missing as (
    select m.key, m.dimension, sum(m.amount) as amount
      from (select key, dimension, amount - served as amount from served
            union all
            select key, dimension, base from counted_extra) m
     group by m.key, m.dimension
  ),
  to_buy as (
    select m.key, jsonb_object_agg(d.unit, ceil(m.amount / (s.factor * step.size)) * step.size) as quantities
      from missing m
      join display d on d.key = m.key and d.dimension = m.dimension
      join scale s on s.key = d.key and s.unit = d.unit
      join (values ('g', 50), ('cl', 10), ('piece', 1)) as step (unit, size) on step.unit = d.unit
     where m.amount > 0
     group by m.key
  ),
  at_home as (
    select h.key, jsonb_object_agg(h.unit, h.amount) as quantities
      from (select p.key, p.unit, sum(p.amount) as amount from pantry p where p.counted group by p.key, p.unit) h
     group by h.key
  )
  select l.key,
         coalesce(b.quantities, '{}'),
         coalesce(h.quantities, '{}'),
         exists (select 1 from pantry p where p.key = l.key and not p.counted)
           and exists (select 1 from display d where d.key = l.key),
         array(select distinct w.session from wanted w where w.key = l.key order by w.session),
         array(select distinct w.session from wanted w
                where w.key = l.key
                  and not exists (select 1 from served s
                                   where s.key = l.key and s.session = w.session and s.served < s.amount)
                order by w.session),
         case when exists (select 1 from taken t where t.key = l.key)
                then case when b.quantities is null then 'checked' else 'partly' end
              when b.quantities is not null or exists (select 1 from extra e where e.key = l.key) then 'to_buy'
              else 'at_home' end
    from line l
    left join to_buy b on b.key = l.key
    left join at_home h on h.key = l.key
$$;

create function private.cuisiner_liste(p_household uuid)
returns table (line_key text, food_id uuid, label text, aisle text, state text, to_buy jsonb, at_home jsonb,
               at_home_unknown boolean, piece_grams numeric, taken jsonb, checked_by uuid, checked_at timestamptz, needs jsonb,
               recipe_ids uuid[], manual boolean, recurring boolean, version int, sessions uuid[], covered uuid[])
language sql stable set search_path = '' as $$
  with clock as materialized (
    select public.maintenant() - interval '24 hours' as day_ago
  ),
  need as materialized (
    select b.session_id, b.rank, 'food:' || b.food_id as line_key, b.food_id, b.amount, b.unit, b.recipe_ids
      from private.cuisiner_besoins(p_household) b
  ),
  saved as (
    select l.*,
           l.checked_at is not null and (
             l.checked_at > c.day_ago
             or (not l.detached and exists (
               select 1 from public.cook_session s
                where s.household_id = p_household and s.created_at <= l.checked_at
                  and (exists (select 1 from need n where n.session_id = s.id and n.food_id = l.food_id)
                       or (s.state in ('stored', 'stopped', 'cancelled') and s.ended_at > c.day_ago
                           and (exists (select 1 from public.cook_session_recipe r
                                          join public.recipe_ingredient i on i.recipe_id = r.recipe_id
                                         where r.session_id = s.id and r.dropped_at is null
                                           and i.food_id = l.food_id)
                                or exists (select 1 from public.cook_substitution x
                                            where x.session_id = s.id and x.to_food_id = l.food_id))))))
           ) as alive
      from public.shopping_line l
     cross join clock c
     where l.household_id = p_household and l.removed_at is null
  ),
  food as (
    select n.food_id from need n union select l.food_id from saved l where l.food_id is not null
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
             (select coalesce(jsonb_agg(jsonb_build_object('key', 'food:' || i.food_id, 'amount', m.amount,
                                                           'unit', m.unit)), '[]')
                from public.stock_item i
                left join lateral private.cuisiner_en_unite_de_liste(i.quantity, i.unit) m on true
               where i.household_id = p_household and i.food_id in (select f.food_id from food f)),
             (select coalesce(jsonb_object_agg('food:' || w.food_id, w.grams), '{}')
                from weight w where w.grams is not null),
             (select coalesce(jsonb_agg(jsonb_build_object('session', o.session_id, 'key', 'food:' || o.food_id,
                                                           'mode', o.mode)), '[]')
                from public.cook_need_override o where o.session_id in (select n.session_id from need n)),
             (select coalesce(jsonb_agg(jsonb_build_object('key', l.line_key, 'amount', l.detached_amount,
                                                           'unit', l.detached_unit)), '[]')
                from saved l where l.detached and l.checked_at is null),
             (select coalesce(jsonb_agg(l.line_key), '[]') from saved l where l.alive)) r
  ),
  line_need as (
    select n.line_key, n.food_id,
           jsonb_agg(jsonb_build_object('session_id', n.session_id, 'amount', n.amount, 'unit', n.unit)
                     order by n.rank, n.unit) as needs,
           array(select distinct recipe from need m cross join unnest(m.recipe_ids) recipe
                  where m.line_key = n.line_key order by recipe) as recipe_ids
      from need n
     group by n.line_key, n.food_id
  )
  select c.line_key,
         coalesce(l.food_id, n.food_id),
         coalesce(l.label, f.name),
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
         c.covered::uuid[]
    from computed c
    left join saved l on l.line_key = c.line_key
    left join line_need n on n.line_key = c.line_key
    left join public.food f on f.id = coalesce(l.food_id, n.food_id)
    left join weight w on w.food_id = f.id
$$;

create or replace function private.cuisiner_besoins_couverts(p_session uuid) returns boolean
language sql stable set search_path = '' as $$
  select coalesce(bool_and(p_session = any(l.covered)), true)
    from public.cook_session s
   cross join lateral private.cuisiner_liste(s.household_id) l
   where s.id = p_session and p_session = any(l.sessions)
$$;

create or replace function private.cuisiner_libere_les_besoins(p_session uuid) returns void
language plpgsql set search_path = '' as $$
begin
  -- La liste se dérive des sessions actives : une session annulée la quitte d'elle-même, ses lignes cochées restent.
  null;
end $$;

revoke all on function private.cuisiner_rayon(text, text, text),
  private.cuisiner_repartit(jsonb, jsonb, jsonb, jsonb, jsonb, jsonb), private.cuisiner_liste(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
