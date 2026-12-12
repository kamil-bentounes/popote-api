-- ═══════════════════════════════════════════════════════════════════════════
-- 0232 · L'ÉTAT DES MONDES : LA SEMAINE, LE FRIGO ET LA CHOSE À FAIRE (parcours « Aujourd'hui », A5a)
--
-- Ce que l'écran « Aujourd'hui » dit du foyer, en codes et en nombres (aucun texte rédigé) ; `public.aujourdhui_etat`
-- (0233) les compose :
--  - `private.etat_monde_semaine` : les deux prochains repas prévus du foyer après celui du moment, chacun par le nom
--    court de son plat ; la semaine est partagée ;
--  - `private.etat_monde_frigo` : les parts encore à manger, les plats, ce qui est à sortir du congélateur, ce qui est
--    à jeter ;
--  - `private.chose_a_faire` : LA chose que la bulle propose, jeter avant tout, puis sortir pour le prochain repas.
-- Les mondes partagent une signature (personne, foyer, instant, jour et repas du moment) : un monde change de règles
-- en remplaçant sa fonction, jamais l'écran. Le Budget a déjà la sienne (0169).
--
-- Règles provisoires (C5) : les seuils du frigo vivent dans `private.seuils_du_frigo()` et nulle part ailleurs ; le
-- parcours du frigo les reprendra. « À jeter » = une part décongelée échue (une part du frigo périmée sans avoir été
-- décongelée n'est pas signalée). « À sortir » = une part du congélateur posée sur un repas prévu d'aujourd'hui ou
-- plus tard, dès 24 h avant ce repas : une case restée « prévue » d'un jour passé ne demande plus rien.
-- Seuls le déjeuner et le dîner comptent : le petit-déjeuner et la collation n'existent pas pour cet écran.
--
-- Un plat est une recette, ou un libellé quand la part n'a pas de recette ; son nom est le plus petit libellé de ses
-- parts, raccourci comme l'ancienne appli le fait sur ses cartes (`nomCourt`).
--
-- Le foyer passé en paramètre borne toutes les lectures : ces fonctions sont lues en propriétaire, qui passe outre la
-- RLS. Seul le propriétaire les exécute.
--
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves, en lecture seule, que rien n'appelle encore.
--
-- RETOUR ARRIÈRE :
--   drop function private.chose_a_faire(uuid, uuid, timestamptz, date, text),
--     private.etat_monde_frigo(uuid, uuid, timestamptz, date, text),
--     private.etat_monde_semaine(uuid, uuid, timestamptz, date, text), private.parts_du_frigo(uuid, timestamptz, date),
--     private.seuils_du_frigo(), private.nom_court(text), private.repas_de_la_base(text), private.repas_de_l_api(text);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── Les codes de repas : la base dit `dejeuner` et `diner`, l'API `lunch` et `dinner` ─────────────────────────
-- La seule conversion en SQL (le miroir Python est `domain/moment.py`). Les deux autres repas de la base rendent null.
create function private.repas_de_l_api(p_meal text) returns text
language sql immutable parallel safe security invoker set search_path = pg_catalog as $$
  select case p_meal when 'dejeuner' then 'lunch' when 'diner' then 'dinner' end
$$;

create function private.repas_de_la_base(p_meal text) returns text
language sql immutable parallel safe security invoker set search_path = pg_catalog as $$
  select case p_meal when 'lunch' then 'dejeuner' when 'dinner' then 'diner' end
$$;

-- « Lasagnes aux légumes » → « Lasagnes légumes », « Pizza vietnamienne protéinée » → « Pizza vietnamienne » : la règle
-- `nomCourt` de l'ancienne appli, à l'identique (le test compare les deux).
create function private.nom_court(p_label text) returns text
language sql immutable parallel safe security invoker set search_path = pg_catalog as $$
  select coalesce(nullif(
           regexp_replace(
             regexp_replace(
               regexp_replace(libelle, '\s+(au|aux|à la|à l[’''])\s+', ' ', 'i'),
               '\s+prot[ée]in[ée]e?s?$', '', 'i'),
             '\s{2,}', ' ', 'g'),
           ''), libelle)
    from (select regexp_replace(p_label, '^\s+|\s+$', '', 'g') as libelle) as net
$$;

-- ── Les seuils du frigo (C5) : PROVISOIRES ; le parcours du frigo les reprend. Aucune autre fonction ne les écrit. ──
create function private.seuils_du_frigo()
returns table (sortir_avant interval, jeter_si_decongelee_depuis_plus_de interval)
language sql immutable parallel safe security invoker set search_path = pg_catalog as $$
  select interval '24 hours',   -- sortir une part posée sur un repas dès 24 h avant (inventaire R4)
         interval '0 hours'     -- « trop longtemps » = échue : une part décongelée dure 24 h (0047), `expires_at` fait foi
$$;

-- ── Les parts encore là, lues une fois pour la tuile et pour la chose à faire ─────────────────────────────────
-- Chaque part au frigo ou au congélateur du foyer : son plat, si elle est à jeter, et le premier repas prévu qui
-- demande de la sortir du congélateur (null sinon).
create function private.parts_du_frigo(p_household uuid, p_now timestamptz, p_day date)
returns table (portion_id uuid, dish text, label text, expires_at timestamptz, to_discard boolean,
               take_out_day date, take_out_meal text, take_out_at timestamptz)
language sql stable security invoker set search_path = public, pg_temp as $$
  select p.id, coalesce('recette:' || p.recipe_id, 'libelle:' || p.label), p.label, p.expires_at,
         p.state = 'decongelee' and p.expires_at + s.jeter_si_decongelee_depuis_plus_de <= p_now,
         sortie.day, sortie.meal, sortie.moment
    from public.portion p
   cross join private.seuils_du_frigo() s
    left join lateral (
      select c.day, c.meal, private.moment_du_repas(c.day, c.meal) as moment
        from public.meal_slot c
       where p.location = 'congelateur' and p.state = 'au_frais'
         and c.portion_id = p.id and c.household_id = p_household and c.state = 'prevu'
         and c.meal in ('dejeuner', 'diner') and c.day >= p_day
         and private.moment_du_repas(c.day, c.meal) - s.sortir_avant <= p_now
       order by moment, c.id
       limit 1
    ) as sortie on true
   where p.household_id = p_household and p.state in ('au_frais', 'decongelee')
$$;

-- ── La tuile Semaine ──────────────────────────────────────────────────────────────────────────────────────────
-- Les cases prévues du foyer qui portent une barquette, groupées par repas et par plat ; à un repas qui a deux plats,
-- celui que le plus de personnes mangent, puis le libellé. Les deux premiers repas strictement après celui du moment.
create function private.etat_monde_semaine(p_person uuid, p_household uuid, p_now timestamptz, p_day date, p_meal text)
returns jsonb
language sql stable security invoker set search_path = public, pg_temp as $$
  with plats as (
    select private.moment_du_repas(c.day, c.meal) as moment, c.day, c.meal,
           coalesce('recette:' || p.recipe_id, 'libelle:' || p.label) as dish,
           min(p.label) as label, count(distinct c.user_profile_id) as people
      from public.meal_slot c
      join public.portion p on p.id = c.portion_id
     where c.household_id = p_household and c.state = 'prevu' and c.meal in ('dejeuner', 'diner')
       and c.day >= p_day and private.moment_du_repas(c.day, c.meal) > private.moment_du_repas(p_day, p_meal)
     group by c.day, c.meal, dish
  ), prochains as (
    select distinct on (moment) moment, day, meal, label
      from plats
     order by moment, people desc, label, dish
     limit 2
  )
  select coalesce(
    (select jsonb_build_object('state', 'upcoming', 'next', jsonb_agg(jsonb_build_object(
               'day', day, 'meal', private.repas_de_l_api(meal), 'short_name', private.nom_court(label)) order by moment))
       from prochains
     having count(*) > 0),
    jsonb_build_object('state', 'nothing_planned'))
$$;

-- ── La tuile Frigo ────────────────────────────────────────────────────────────────────────────────────────────
-- `portions` compte les parts encore à manger (frigo et congélateur, une part sortie comprise, une part à jeter
-- exclue) ; « à jeter » passe avant « à sortir ». La personne et le repas ne changent rien : le frigo est partagé.
create function private.etat_monde_frigo(p_person uuid, p_household uuid, p_now timestamptz, p_day date, p_meal text)
returns jsonb
language sql stable security invoker set search_path = public, pg_temp as $$
  with parts as (
    select * from private.parts_du_frigo(p_household, p_now, p_day)
  ), plats as (
    select dish, min(label) as label, count(*)::int as portions from parts where not to_discard group by dish
  ), compte as (
    select (select coalesce(sum(portions), 0)::int from plats) as portions,
           (select count(*)::int from plats) as dishes,
           (select count(*)::int from parts where take_out_day is not null) as to_take_out,
           (select count(*)::int from parts where to_discard) as to_discard
  )
  select jsonb_build_object(
    'state', case when c.portions = 0 and c.to_discard = 0 then 'empty'
                  when c.to_discard > 0 then 'to_discard'
                  when c.to_take_out > 0 then 'to_take_out'
                  else 'ok' end,
    'portions', c.portions, 'dishes', c.dishes, 'to_take_out', c.to_take_out, 'to_discard', c.to_discard,
    'single_dish', case when c.dishes = 1 then
                     (select jsonb_build_object('short_name', private.nom_court(p.label), 'portions', p.portions)
                        from plats p) end)
    from compte c
$$;

-- ── La chose à faire ──────────────────────────────────────────────────────────────────────────────────────────
-- Une valeur, pas une ligne : la plus pressée, par priorité (1 jeter, 2 sortir), échéance, puis identifiant de part ;
-- deux membres voient donc la même. « Jeter » passe devant toute autre chose, celles que d'autres mondes ajouteront
-- comprises (décision du 14/11/2026) : la priorité est un rang global. Une chose porte un plat et 50 parts au plus.
-- Jeter : le jour de décongélation est celui de la dernière décongélation écrite (à Paris), sinon celui de la pose.
create function private.chose_a_faire(p_person uuid, p_household uuid, p_now timestamptz, p_day date, p_meal text)
returns jsonb
language sql stable security invoker set search_path = public, pg_temp as $$
  with parts as (
    select * from private.parts_du_frigo(p_household, p_now, p_day)
  ), choses as (
    select 1 as priorite, min(f.expires_at) as echeance, min(f.label) as label,
           (array_agg(f.portion_id order by f.expires_at, f.portion_id))[1:50] as portion_ids,
           min((coalesce(d.at, p.created_at) at time zone 'Europe/Paris')::date) as thawed_on,
           null::date as day, null::text as meal
      from parts f
      join public.portion p on p.id = f.portion_id
      left join lateral (
        select max(e.at) as at from public.portion_event e where e.portion_id = f.portion_id and e.kind = 'decongelee'
      ) as d on true
     where f.to_discard
     group by f.dish
    union all
    select 2, min(f.take_out_at), min(f.label), (array_agg(f.portion_id order by f.portion_id))[1:50],
           null, f.take_out_day, f.take_out_meal
      from parts f
     where f.take_out_day is not null
     group by f.take_out_day, f.take_out_meal, f.dish
  )
  select case priorite
           when 1 then jsonb_build_object('kind', 'discard_thawed', 'dish_short_name', private.nom_court(label),
                                          'portion_ids', to_jsonb(portion_ids), 'thawed_on', thawed_on)
           else jsonb_build_object('kind', 'take_out', 'dish_short_name', private.nom_court(label),
                                   'portion_ids', to_jsonb(portion_ids),
                                   'for', jsonb_build_object('day', day, 'meal', private.repas_de_l_api(meal)))
         end
    from choses
   order by priorite, echeance, portion_ids[1]
   limit 1
$$;

revoke all on function private.repas_de_l_api(text), private.repas_de_la_base(text), private.nom_court(text),
  private.seuils_du_frigo(), private.parts_du_frigo(uuid, timestamptz, date),
  private.etat_monde_semaine(uuid, uuid, timestamptz, date, text), private.etat_monde_frigo(uuid, uuid, timestamptz, date, text),
  private.chose_a_faire(uuid, uuid, timestamptz, date, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
