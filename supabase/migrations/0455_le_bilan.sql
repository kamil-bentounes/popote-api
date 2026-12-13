-- ═══════════════════════════════════════════════════════════════════════════
-- 0455 · LE BILAN DES DERNIERS JOURS (plan Semaine et Frigo, W9, MS9 ; spec § 4.5 et § 7 ; D13, D22, A-9 ;
-- critères 9, 10, 53, 54 et 55)
--
-- `public.bilan_jours(p_person, p_period)` rend, pour soi ou pour l'autre membre du foyer courant (en lecture), les
-- 7 ou 28 jours de Paris jusqu'à hier : aujourd'hui n'est jamais jugé avant d'être fini. Pour chaque jour :
--  - `complete` : le midi et le soir sont chacun notés, mangés ou « rien » (`saute`), et le jour n'est pas marqué ;
--    « pas là » et « je ne sais plus » restent des cases prévues, donc pas des notes ;
--  - `marked` : « Je ne note pas ce jour » (D22) ;
--  - l'énergie, les protéines et l'objectif valable ce jour-là, par `private.journee_calculee` (0302), le calcul
--    d'« Aujourd'hui » et des jauges de l'autre : le plan prévoyait `journee_du_membre_au_jour`, que les fonctions
--    datées de 0302 rendent inutile.
-- S'y ajoutent la série d'aujourd'hui et les parts du FOYER jetées dans la période (« Jeter », « À la poubelle », le
-- « Non » de « Tu l'as mangée ? » : tout ce qui passe la part à `jetee` ; « Il y en a moins » et « Je l'ai mangée »
-- la suppriment). La moyenne, le « sur N » et la phrase sont calculés par l'API (`domain/review.py`).
-- Rien si la personne n'est ni soi ni l'autre membre du foyer : la route rend 404, sans dire pourquoi.
--
-- A-9 : la série compte un repas noté « rien » comme un repas mangé. Le calcul passe dans
-- `private.serie_calculee(personne, foyer, jour)`, sans garde, comme ceux de 0302 ; `private.serie_de` le prend, garde
-- comprise. L'index `meal_slot_note_par_personne` (0271) couvre ces deux états.
--
-- COMPATIBLE avec l'appli en ligne : lecture neuve ; la série d'« Aujourd'hui » compte désormais les jours de « rien »
-- (A-9, voulu ; l'ancienne appli ne lit pas cette série).
--
-- RETOUR ARRIÈRE :
--   drop function public.bilan_jours(uuid, text);
--   redéfinir private.serie_de(uuid, date) avec le corps de 0231 ;
--   drop function private.serie_calculee(uuid, uuid, date).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. La série (A-9), sans garde : chaque appelant borne la personne et le foyer ──────────────────────────
create function private.serie_calculee(p_person uuid, p_household uuid, p_day date)
returns table (days int, counts_today boolean)
language sql stable security invoker set search_path = '' as $$
  with jours as (
    select distinct s.day
      from public.meal_slot s
     where s.user_profile_id = p_person and s.state in ('mange', 'saute') and s.day between p_day - 365 and p_day
       and s.household_id = p_household
  ), ancre as (
    select case when exists (select 1 from jours where day = p_day) then p_day else p_day - 1 end as fin
  ), suite as (
    -- Les îlots : en descendant depuis l'ancre, le rang d'un jour égale son écart tant qu'aucun jour ne manque.
    select (select fin from ancre) - j.day as ecart,
           row_number() over (order by j.day desc) - 1 as rang
      from jours j
     where j.day <= (select fin from ancre)
  )
  select (select count(*)::int from suite where ecart = rang),
         exists (select 1 from jours where day = p_day)
$$;

create or replace function private.serie_de(p_person uuid, p_day date)
returns table (days int, counts_today boolean)
language sql stable security invoker set search_path = public, pg_temp as $$
  select s.* from private.serie_calculee(p_person, public.current_household(), p_day) s
   where p_person = auth.uid()
$$;

-- ── 2. Le bilan ─────────────────────────────────────────────────────────────────────────────────────────────
create function public.bilan_jours(p_person uuid, p_period text)
returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_days constant int := case p_period when 'last_7_days' then 7 when 'last_28_days' then 28 end;
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_today constant date := private.jour_de_paris(v_now);
begin
  if v_days is null then
    raise exception 'Période inconnue : %.', p_period using errcode = 'invalid_parameter_value';
  end if;
  if v_household is null
     or (p_person is distinct from auth.uid() and not private.est_l_autre_membre(p_person)) then
    return null;
  end if;

  return (
    with periode as (
      select v_today - n as day from generate_series(v_days, 1, -1) as n
    ), notes as (
      select s.day
        from public.meal_slot s
       where s.user_profile_id = p_person and s.household_id = v_household
         and s.day between v_today - v_days and v_today - 1
         and s.meal in ('dejeuner', 'diner') and s.state in ('mange', 'saute')
       group by s.day
      having count(*) = 2
    ), marques as (
      select m.day
        from public.day_not_noted m
       where m.person_id = p_person and m.day between v_today - v_days and v_today - 1
    )
    select jsonb_build_object(
      'person_id', p_person,
      'period', p_period,
      'days', (
        select jsonb_agg(jsonb_build_object(
                 'day', p.day,
                 'complete', n.day is not null and m.day is null,
                 'marked', m.day is not null,
                 'energy_kcal', j.energy,
                 'protein_g', j.protein,
                 'goal', case when j.goals_set
                              then jsonb_build_object('energy_kcal', j.energy_goal, 'protein_g', j.protein_goal) end
               ) order by p.day)
          from periode p
          left join notes n on n.day = p.day
          left join marques m on m.day = p.day
          cross join lateral private.journee_calculee(p_person, v_household, p.day) j
      ),
      'streak', (
        select jsonb_build_object('days', s.days, 'counts_today', s.counts_today)
          from private.serie_calculee(p_person, v_household, v_today) s
      ),
      'discarded', (
        select count(*)
          from public.portion p
         where p.household_id = v_household and p.state = 'jetee'
           and p.discarded_at >= (v_today - v_days)::timestamp at time zone 'Europe/Paris'
           and p.discarded_at < v_today::timestamp at time zone 'Europe/Paris'
      ),
      'server_now', v_now
    )
  );
end $$;

revoke all on function private.serie_calculee(uuid, uuid, date), private.serie_de(uuid, date),
  public.bilan_jours(uuid, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.bilan_jours(uuid, text) to authenticated;
