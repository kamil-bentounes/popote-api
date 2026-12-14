-- ═══════════════════════════════════════════════════════════════════════════
-- 0408 · L'ESTIMATION D'UN MENU PROPOSÉ (plan Cuisiner, voie S, S6b ; spec § 6.2, § 13 ; K3)
--
-- « ≈ 62 € » sous le menu proposé : l'estimation de ce qu'il faut acheter pour lui, affichée seulement quand elle
-- est connue.
--  - `private.cuisiner_estimation_du_menu(foyer, session, menu)` : ce que ce menu ajoute à la liste du foyer. Les
--    besoins de toutes les sessions actives, ceux de la session remplacés par le menu (l'hypothèse de 0371), sont
--    répartis sur le placard comme la liste (0372), puis les mêmes sans la session ; la différence, aliment par
--    aliment, est estimée comme la liste (0373). Le placard sert donc d'abord ce que les autres sessions demandent,
--    et l'arrondi des achats (50 g, 10 cl, une pièce) est celui de la liste. Une pièce de poids connu se compte en
--    grammes, pour que deux lectures de la même ligne (« 2 » seules, « 400 g » avec une autre session) se
--    soustraient. Nulle dès qu'un aliment à acheter n'a pas de prix, ou que le menu ne fait rien acheter.
--  - `public.cuisiner_estime_un_menu(session, empreinte)` : l'estimation du menu que `cuisiner_propose_un_menu`
--    vient de garder sous cette empreinte (0401) ; le client ne passe pas de menu. Un menu inconnu, de plus d'une
--    heure ou d'un autre foyer est `menu_perime`.
--
-- Écart au plan (S6b) : l'estimation est le surcoût du menu pour la liste du foyer, pas le prix de tous ses
-- ingrédients : c'est ce que la personne paiera de plus si elle dit « Ça me va ».
-- Les lignes ajoutées à la main et les coches ne changent pas ce qu'un menu ajoute : elles n'entrent pas ici.
--
-- `cuisiner_estimation_du_menu` est `security invoker`, exécutable par aucun rôle de l'application, comme les
-- fonctions de la liste qu'elle appelle ; le foyer lui vient de `current_household()`.
-- VERROUS : aucun, des lectures.
-- COMPATIBLE avec l'appli en ligne : deux fonctions neuves, que seule la route neuve appelle.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_estime_un_menu(uuid, text),
--   private.cuisiner_estimation_du_menu(uuid, uuid, jsonb);`
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function private.cuisiner_estimation_du_menu(p_household uuid, p_session uuid, p_menu jsonb) returns int
language sql stable set search_path = '' as $$
  with need as materialized (
    select b.session_id, b.rank, b.food_id, b.amount, b.unit
      from private.cuisiner_besoins(p_household, jsonb_build_object('session_id', p_session, 'recipes', p_menu)) b
  ),
  -- Seuls les aliments du menu changent d'une répartition à l'autre.
  food as (
    select distinct n.food_id from need n where n.session_id = p_session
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
  pantry as (
    select coalesce(jsonb_agg(jsonb_build_object('key', 'food:' || i.food_id, 'amount', m.amount,
                                                 'unit', m.unit)), '[]') as items
      from public.stock_item i
      left join lateral private.cuisiner_en_unite_de_liste(i.quantity, i.unit) m on true
     where i.household_id = p_household and i.food_id in (select f.food_id from food f)
  ),
  piece as (
    select coalesce(jsonb_object_agg('food:' || w.food_id, w.grams), '{}') as grams
      from weight w where w.grams is not null
  ),
  override as (
    select coalesce(jsonb_agg(jsonb_build_object('session', o.session_id, 'key', 'food:' || o.food_id,
                                                 'mode', o.mode)), '[]') as items
      from public.cook_need_override o
     where o.session_id in (select n.session_id from need n) and o.food_id in (select f.food_id from food f)
  ),
  side as (
    select s.with_menu,
           coalesce(jsonb_agg(jsonb_build_object('session', n.session_id, 'rank', n.rank, 'key', 'food:' || n.food_id,
                                                 'amount', n.amount, 'unit', n.unit))
                      filter (where n.session_id is not null), '[]') as needs
      from (values (true), (false)) as s (with_menu)
      left join need n on n.food_id in (select f.food_id from food f)
                      and (s.with_menu or n.session_id <> p_session)
     group by s.with_menu
  ),
  added as (
    select r.line_key, measure.unit,
           sum(case when s.with_menu then 1 else -1 end * measure.amount) as amount
      from side s
     cross join pantry p
     cross join piece g
     cross join override o
     cross join lateral private.cuisiner_repartit(s.needs, p.items, g.grams, o.items, '[]', '[]') r
     cross join lateral jsonb_each_text(r.to_buy) as q (unit, amount)
     cross join lateral (
       select case when q.unit = 'piece' and (g.grams ->> r.line_key) is not null then 'g' else q.unit end as unit,
              q.amount::numeric * case when q.unit = 'piece' then coalesce((g.grams ->> r.line_key)::numeric, 1)
                                       else 1 end as amount
     ) measure
     group by r.line_key, measure.unit
  )
  select private.cuisiner_estimation(p_household, coalesce(jsonb_agg(jsonb_build_object(
           'food_id', w.food_id, 'to_buy', a.to_buy, 'piece_grams', w.grams)), '[]'))
    from (select d.line_key, jsonb_object_agg(d.unit, d.amount) as to_buy
            from added d where d.amount > 0 group by d.line_key) a
    join weight w on 'food:' || w.food_id = a.line_key
$$;

create function public.cuisiner_estime_un_menu(p_session uuid, p_hash text) returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_menu jsonb;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  select p.menu into v_menu
    from public.cook_menu_proposal p
    join public.cook_session s on s.id = p.session_id
   where p.session_id = p_session and p.hash = p_hash and s.household_id = v_household
     and p.expires_at > public.maintenant();
  if not found then
    return jsonb_build_object('status', 'menu_perime');
  end if;
  return jsonb_build_object('status', 'ok',
                            'estimate_cents', private.cuisiner_estimation_du_menu(v_household, p_session, v_menu));
end $$;

revoke all on function private.cuisiner_estimation_du_menu(uuid, uuid, jsonb),
  public.cuisiner_estime_un_menu(uuid, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_estime_un_menu(uuid, text) to authenticated;
