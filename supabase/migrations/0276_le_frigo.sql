-- ═══════════════════════════════════════════════════════════════════════════
-- 0276 · LE FRIGO, LA FICHE D'UN PLAT, LES PARTS CHOISIES (plan Semaine et Frigo, W8b, MS4b2 ; spec § 8, § 9)
--
-- Trois lectures de l'écran « Frigo », chacune en une requête :
--  - `public.frigo_etat(p_arrival)` : la porte (`private.etat_du_frigo`, le calcul de la tuile d'« Aujourd'hui »), la
--    bulle (la chose à faire du foyer, sinon les parts à manger aujourd'hui, sinon « Rien à jeter ! », ou « Rien à
--    sortir. » quand on arrive par le rappel « À sortir ») et les trois onglets : une carte par plat et par lieu, les
--    plus pressés d'abord, puis les produits, la date la plus proche d'abord ;
--  - `public.plat_detail(p_dish)` : le plat et chacune de ses parts vivantes, avec son repas prévu et ses gestes ;
--  - `public.selection_de_parts(p_dish, p_gesture, p_count)` : les parts qu'un geste prend par défaut.
-- La fiche et la sélection lisent les mêmes parts (`private.parts_du_plat`) : le serveur ne propose jamais une part que
-- la fiche refuse.
--
-- `security definer` : `private` est fermé aux clients, comme pour `public.semaine_etat` (0274). Chaque fonction se
-- borne à `auth.uid()` et à son foyer, et rend null sans eux ; un plat d'un autre foyer est un plat inconnu. Seul
-- `authenticated` les exécute.
--
-- COMPATIBLE avec l'appli en ligne : fonctions neuves, en lecture seule, que rien n'appelle encore.
--
-- Retour arrière :
--   drop function public.selection_de_parts(uuid, text, integer), public.plat_detail(uuid), public.frigo_etat(text),
--     private.parts_du_plat(uuid, uuid, timestamptz);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- § 9 : chaque part vivante d'un plat du foyer, ce que son jeton dit et les gestes qu'elle permet. Une part prévue
-- montre son premier repas ; une part à jeter encore liée à un repas passé pas noté montre ce repas (« Tu l'as
-- mangée mercredi soir ? ») ; une part en attente de son devenir n'est sur aucun repas. Les gestes (D9, W15) : seuls
-- « Jeter » et « Je l'ai mangée » prennent une part à jeter ; « Sortir », une part bonne du congélateur qui n'est
-- pas à son dernier jour (sortie, elle aurait encore deux jours) ; « Congeler », ce que `refus_de_congeler` permet,
-- « à vérifier » compris.
create function private.parts_du_plat(p_household uuid, p_dish uuid, p_now timestamptz)
returns table (portion_id uuid, version int, for_person_id uuid, grams numeric, kcal numeric, protein_g numeric,
               place text, state text, due_on date, urgency jsonb, planned_on jsonb, planned_until timestamptz,
               allowed jsonb)
language sql stable set search_path = public, pg_temp as $$
  with jour as (
    select private.jour_de_paris(p_now) as today
  ), repas as (
    select distinct on (l.portion_id) l.portion_id, l.slot_id, l.person_id, l.day, l.meal
      from (select * from private.parts_reservees(p_household, p_now)
            union all
            select * from private.parts_a_jeter_liees(p_household, p_now)) l
     where l.slot_id is not null
     order by l.portion_id, private.fin_du_repas(l.day, l.meal)
  )
  select p.id, p.version, p.for_user_id, p.grams, p.kcal, p.protein_g,
         case p.location when 'congelateur' then 'freezer' else 'fridge' end,
         private.etat_de_la_part(p.location, p.state, p.due_on, j.today), p.due_on,
         private.urgence_de_la_part(p.location, p.state, p.due_on, j.today),
         case when r.slot_id is not null then
           jsonb_build_object('day', r.day, 'meal', private.repas_de_l_api(r.meal), 'person_id', r.person_id,
                              'slot_version', s.version) end,
         private.fin_du_repas(r.day, r.meal),
         jsonb_build_object(
           'eat', b.bonne,
           'freeze', case when f.refus is null then private.congelabilite_du_plat(p.recipe_id, p.cooked_on, j.today)
                          else 'no' end,
           'take_out', p.location = 'congelateur' and p.state = 'au_frais' and p.due_on >= j.today + 2,
           'discard', true,
           'correct', b.bonne,
           'remove', b.bonne,
           'ate_expired', not b.bonne)
    from jour j
    join public.portion p
      on p.household_id = p_household and p.dish_id = p_dish and p.state in ('au_frais', 'decongelee')
   cross join lateral (select p.due_on > j.today as bonne) b
   cross join lateral (select private.refus_de_congeler(p.location, p.state, p.due_on, p.recipe_id, p.cooked_on,
                                                        j.today) as refus) f
    left join repas r on r.portion_id = p.id
    left join public.meal_slot s on s.id = r.slot_id
$$;

create function public.frigo_etat(p_arrival text) returns jsonb
language plpgsql stable security definer set search_path = public, pg_temp as $$
declare
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_today constant date := private.jour_de_paris(v_now);
begin
  if p_arrival <> 'take_out_reminder' then
    raise exception 'arrivée inconnue' using errcode = '22023';
  end if;
  if auth.uid() is null or v_household is null then
    return null;
  end if;
  return (
    with vivantes as (
      select p.id, p.dish_id, p.label, p.recipe_id, p.location, p.state, p.due_on, p.created_at,
             case p.location when 'congelateur' then 'freezer' else 'fridge' end as place,
             p.due_on <= v_today as a_jeter
        from public.portion p
       where p.household_id = v_household and p.state in ('au_frais', 'decongelee')
    ), premiers_repas as (
      -- « 2 à sortir mardi soir » : une part congelée se sort la veille de son premier repas à venir, si elle a encore
      -- deux jours devant elle ce soir-là (la règle de « Sortir »)
      select distinct on (r.portion_id) r.portion_id, v.dish_id, r.day
        from private.parts_reservees(v_household, v_now) r
        join vivantes v on v.id = r.portion_id
       where r.slot_id is not null and r.day > v_today
         and v.location = 'congelateur' and v.state = 'au_frais' and v.due_on > r.day
       order by r.portion_id, r.day
    ), a_sortir as (
      select distinct on (dish_id) dish_id, jsonb_build_object('count', count(*), 'day', day - 1) as etiquette
        from premiers_repas
       group by dish_id, day
       order by dish_id, day
    ), cartes as (
      select v.place, min(v.due_on) as plus_pressee, v.dish_id,
             jsonb_build_object(
               'dish_id', v.dish_id,
               'short_name', private.nom_court(min(v.label)),
               'image_id', (select img.id from public.recipe img
                             where img.id = (array_agg(v.recipe_id order by v.created_at, v.id)
                                               filter (where v.recipe_id is not null))[1]
                               and img.image_url is not null),
               'portions', count(*) filter (where not v.a_jeter),
               'to_discard', count(*) filter (where v.a_jeter),
               'urgency', (array_agg(private.urgence_de_la_part(v.location, v.state, v.due_on, v_today)
                                     order by v.due_on, v.id))[1],
               'take_out', case when v.place = 'freezer' then (select s.etiquette from a_sortir s
                                                                 where s.dish_id = v.dish_id) end) as carte
        from vivantes v
       group by v.place, v.dish_id
    ), produits as (
      select case s.location when 'frigo' then 'fridge' when 'congelateur' then 'freezer' else 'pantry' end as place,
             s.id, s.label, d.due_on,
             jsonb_build_object('product_id', s.id, 'label', s.label, 'quantity', s.quantity, 'unit', s.unit,
                                'due_on', d.due_on, 'to_check', coalesce(d.due_on <= v_today, false)) as produit
        from public.stock_item s
        -- la date d'un produit se lit comme celle d'une part de l'ancienne appli (0270) : `expires_at` est le dernier
        -- moment bon, `due_on` le jour où il ne l'est plus
       cross join lateral (select private.jour_de_paris(s.expires_at - interval '1 second') + 1 as due_on) d
       where s.household_id = v_household
    ), lieux as (
      select l.place,
             coalesce((select jsonb_agg(c.carte order by c.plus_pressee, c.dish_id)
                         from cartes c where c.place = l.place), '[]') as dishes,
             coalesce((select jsonb_agg(s.produit order by s.due_on nulls last, s.label, s.id)
                         from produits s where s.place = l.place), '[]') as products
        from unnest(array['fridge', 'freezer', 'pantry']) as l(place)
    )
    select jsonb_build_object(
      'server_now', v_now,
      'door', private.etat_du_frigo(v_household, v_now),
      'bubble', coalesce(
        private.chose_a_faire_du_foyer(v_household, v_now),
        (select jsonb_build_object('kind', 'eat_today', 'dish_id', m.dish_id,
                                   'dish_short_name', private.nom_court(min(p.label)),
                                   'portion_ids', to_jsonb((array_agg(m.portion_id order by m.portion_id))[1:50]))
           from private.parts_a_manger_aujourdhui(v_household, v_now) m
           join public.portion p on p.id = m.portion_id
          group by m.dish_id
          order by m.dish_id
          limit 1),
        jsonb_build_object('kind', case when p_arrival = 'take_out_reminder' then 'nothing_to_take_out'
                                        else 'all_fresh' end)),
      'places', jsonb_build_object(
        'fridge', (select jsonb_build_object('dishes', l.dishes, 'products', l.products) from lieux l
                    where l.place = 'fridge'),
        'freezer', (select jsonb_build_object('dishes', l.dishes, 'products', l.products) from lieux l
                     where l.place = 'freezer'),
        -- le placard n'a que des produits : une part est au frigo ou au congélateur
        'pantry', (select jsonb_build_object('products', l.products) from lieux l where l.place = 'pantry')))
  );
end $$;

create function public.plat_detail(p_dish uuid) returns jsonb
language plpgsql stable security definer set search_path = public, pg_temp as $$
declare
  v_household constant uuid := public.current_household();
begin
  if auth.uid() is null or v_household is null then
    return null;
  end if;
  return (
    select jsonb_build_object(
             'dish', jsonb_build_object(
               'dish_id', p_dish,
               'label', (array_agg(p.label order by p.created_at, p.id))[1],
               'short_name', private.nom_court((array_agg(p.label order by p.created_at, p.id))[1]),
               'image_id', (select img.id from public.recipe img
                             where img.id = (array_agg(p.recipe_id order by p.created_at, p.id)
                                               filter (where p.recipe_id is not null))[1]
                               and img.image_url is not null),
               'recipe_id', (array_agg(p.recipe_id order by p.created_at, p.id)
                               filter (where p.recipe_id is not null))[1],
               'bought', bool_and(p.source = 'achete'),
               'cooked_on', min(p.cooked_on)),
             'portions', (select jsonb_agg(jsonb_build_object(
                                   'portion_id', d.portion_id, 'version', d.version, 'for_person_id', d.for_person_id,
                                   'grams', d.grams, 'kcal', d.kcal, 'protein_g', d.protein_g, 'place', d.place,
                                   'state', d.state, 'due_on', d.due_on, 'urgency', d.urgency,
                                   'planned_on', d.planned_on, 'allowed', d.allowed)
                                 order by d.due_on, d.portion_id)
                            from private.parts_du_plat(v_household, p_dish, public.maintenant()) d))
      from public.portion p
     where p.household_id = v_household and p.dish_id = p_dish and p.state in ('au_frais', 'decongelee')
    having count(*) > 0
  );
end $$;

-- § 9 : « Jeter » prend les parts à jeter d'abord, puis les plus pressées (I1) : la date suffit, celle d'une part à
-- jeter est passée ; « En manger », les parts libres d'abord (les miennes, puis celles de personne, puis celles de
-- l'autre), puis celles prévues sur un repas, le plus lointain d'abord ; les autres gestes, les parts qui le
-- permettent, les miennes d'abord, puis les plus pressées.
create function public.selection_de_parts(p_dish uuid, p_gesture text, p_count integer) returns jsonb
language plpgsql stable security definer set search_path = public, pg_temp as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
begin
  if p_gesture is null or p_gesture not in ('eat', 'freeze', 'take_out', 'discard', 'correct', 'remove')
     or p_count is null or p_count not between 1 and 50 then
    raise exception 'geste ou nombre de parts invalide' using errcode = '22023';
  end if;
  if v_person is null or v_household is null then
    return null;
  end if;
  return (
    with parts as (
      select d.*, case when d.for_person_id = v_person then 0 when d.for_person_id is null then 1 else 2 end as a_qui
        from private.parts_du_plat(v_household, p_dish, public.maintenant()) d
    ), choisies as (
      select portion_id, version, row_number() over (
               order by case when p_gesture = 'eat' then planned_on is not null end,
                        case when p_gesture <> 'discard' and (p_gesture <> 'eat' or planned_on is null) then a_qui end,
                        case when p_gesture = 'eat' then planned_until end desc,
                        due_on, portion_id) as rang
        from parts
       where allowed ->> p_gesture in ('true', 'yes', 'check')
    )
    select jsonb_build_object('portions', coalesce(
             (select jsonb_agg(jsonb_build_object('portion_id', c.portion_id, 'version', c.version) order by c.rang)
                from choisies c where c.rang <= p_count), '[]'))
     where exists (select 1 from parts)
  );
end $$;

revoke all on function private.parts_du_plat(uuid, uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.frigo_etat(text), public.plat_detail(uuid), public.selection_de_parts(uuid, text, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.frigo_etat(text), public.plat_detail(uuid),
  public.selection_de_parts(uuid, text, integer) to authenticated;
