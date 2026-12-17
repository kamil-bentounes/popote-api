-- ═══════════════════════════════════════════════════════════════════════════
-- 0887 · UN REPAS PASSÉ PAR « JE NE SAIS PLUS » SE NOTE ENCORE DEPUIS SON JOUR
--        (vérification finale, verif-parcours tour 6 : un repas laissé en « Je ne sais plus » est dit « à noter »
--        par la semaine, mais le détail du jour n'offrait pas « Noter ce repas » ; la feuille, qui cherche sa carte
--        dans les cartes du rattrapage, ne l'y trouvait pas : elles écartent les repas passés par « je ne sais plus »)
--
-- `public.repas_a_rattraper_de` prend en plus `p_day` et `p_meal` (code de l'API), donnés ensemble : la carte de ce
-- seul repas, s'il est encore à noter ou laissé en « je ne sais plus » dans les mêmes bornes que les cartes (passé, des
-- 7 derniers jours, fini après l'arrivée de la personne, hors d'un jour marqué « je ne note pas »). Une liste vide
-- sinon. Sans eux, les cartes de la bulle, comme avant : « je ne sais plus » ne les ramène pas (critère 57). Un seul
-- des deux, ou un repas inconnu : `donnees_invalides`. `public.rattrape_un_repas` répondait déjà à un repas passé par
-- « je ne sais plus » : seule la carte manquait.
--
-- Le corps est celui de 0287, la source des cartes mise à part. `catchup_skipped` n'existe que sur une case `prevu`
-- (le déclencheur de 0271 l'efface sinon) : un repas laissé n'est ni mangé ni « rien ».
--
-- NUMÉRO : tranche 0880-0889.
-- DROITS : `drop` puis `create` (la signature change) ; ceux de 0287 rappelés, `authenticated` seul.
-- COMPATIBLE avec l'appli en ligne : l'appel à un argument prend la nouvelle fonction (les deux autres ont un défaut),
-- même forme de réponse.
-- RETOUR ARRIÈRE :
--   drop function public.repas_a_rattraper_de(uuid, date, text);
--   puis la définition de 0287 et ses droits.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

drop function public.repas_a_rattraper_de(uuid);

create function public.repas_a_rattraper_de(p_person uuid default null, p_day date default null,
                                            p_meal text default null) returns jsonb
language plpgsql stable security definer set search_path = public, pg_temp as $$
declare
  v_me constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_today constant date := private.jour_de_paris(v_now);
  v_person constant uuid := coalesce(p_person, v_me);
  v_meal constant text := private.repas_de_la_base(p_meal);
begin
  if v_me is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if (p_day is null) <> (p_meal is null) or (p_meal is not null and v_meal is null) then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;
  if not exists (select 1 from public.user_profile u where u.id = v_person and u.household_id = v_household) then
    return jsonb_build_object('status', 'introuvable');
  end if;
  return jsonb_build_object('status', 'ok', 'meals', (
    select coalesce(jsonb_agg(jsonb_build_object(
             'day', r.day, 'meal', private.repas_de_l_api(r.meal), 'slot_version', r.version,
             'kind', case when p.id is not null then 'planned_portion'
                          when r.state = 'away' then 'away'
                          when r.other_label is not null then 'planned_other'
                          else 'empty' end,
             'dish', case when p.id is not null then jsonb_build_object(
                            'dish_id', p.dish_id, 'short_name', private.nom_court(p.label), 'image_id', img.id) end,
             'portion', case when p.id is not null then jsonb_build_object(
                               'portion_id', p.id, 'version', p.version, 'to_discard', p.due_on <= v_today,
                               'still_there', r.portion_id is not null
                                              and not exists (select 1 from public.meal_slot o
                                                               where o.portion_id = p.id and o.state = 'prevu'
                                                                 and o.id <> r.slot_id)) end,
             'other_label', case when p.id is null then r.other_label end)
           order by r.day, r.meal = 'diner'), '[]')
      from (select c.day, c.meal, c.slot_id, c.version, c.state, c.portion_id, c.other_label
              from private.repas_a_rattraper(v_person, v_now) c
             where p_day is null
            union all
            select e.day, e.meal, e.slot_id, e.version, e.state, e.portion_id, e.other_label
              from private.repas_effectifs(v_household, p_day, p_day, v_now) e
              join public.user_profile u on u.id = e.person_id
             where p_day is not null and e.person_id = v_person and e.meal = v_meal
               and (e.needs_noting
                    or (e.skipped and e.passed and e.day >= v_today - 7
                        and private.fin_du_repas(e.day, e.meal) > u.created_at
                        and not exists (select 1 from public.day_not_noted d
                                         where d.person_id = e.person_id and d.day = e.day)))) r
      left join public.meal_slot s on s.id = r.slot_id
      left join public.portion p on p.id = s.portion_id
      left join public.recipe img on img.id = p.recipe_id and img.image_url is not null));
end $$;
comment on function public.repas_a_rattraper_de(uuid, date, text) is
  'Les cartes de rattrapage d''un membre de mon foyer (moi par défaut), du plus ancien repas au plus récent ; '
  'avec un jour et un repas, la carte de ce seul repas, même passé par « je ne sais plus ».';

revoke all on function public.repas_a_rattraper_de(uuid, date, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.repas_a_rattraper_de(uuid, date, text) to authenticated;
