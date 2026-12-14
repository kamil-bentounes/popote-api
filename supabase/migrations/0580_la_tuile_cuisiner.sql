-- ═══════════════════════════════════════════════════════════════════════════
-- 0580 · LA TUILE CUISINER ET SES CHOSES À FAIRE (plan Cuisiner, voie session, S5b ; spec Cuisiner § 4.2, § 5, § 14)
--
-- La tuile Cuisiner d'« Aujourd'hui » lisait l'ancien cycle (0233, 0459) et ne connaissait que trois états. Elle
-- suit désormais la bulle du monde Cuisiner, `private.cuisiner_etat` (0344) : une seule règle de priorité, huit
-- états, des codes et des nombres seuls :
--   - `ringing` (un minuteur sonne), `cooking` (`done`, `total`), `to_store` (`portions`, `since_minutes` depuis la
--     fin de la cuisine, nul si elle n'est pas notée), `paused` (`since`), `ready`, `shopping` (`to_buy`), `menu`
--     (`servings`, `target`) ;
--   - `new_session` quand rien n'est ouvert : seule elle porte la mise en avant (`highlight`, la règle de l'ancien
--     `suggest` : rien de prévu pour moi à ce repas ni dans la semaine) et le jour proposé (`suggested_day`, le jour
--     de semaine, à Paris, de la dernière cuisine lancée, dans ce monde ou dans l'ancien cycle ; le dimanche sinon).
-- `private.cuisiner_choses_a_faire(personne, heure)` rend la chose à faire de ce monde : une session à ranger depuis
-- plus d'une heure (`to_store` : ses barquettes, depuis quand), sinon une session en pause depuis plus de 24 heures
-- (`paused`, depuis quand). Un foyer a au plus une session en cuisine, en pause ou à ranger (`cook_session_une_active`,
-- 0330) : il n'y en a qu'une. `private.chose_a_faire` la rend après celle du frigo ; la bulle du frigo, qui lit
-- `private.chose_a_faire_du_foyer`, ne change pas.
--
-- VERROUS : aucun, des lectures.
-- COMPATIBLE avec l'ancienne appli, qui n'appelle aucune de ces fonctions ; les signatures ne changent pas. La forme de
-- la tuile et les deux nouvelles choses à faire sont une rupture admise du contrat de la nouvelle appli, qui n'est pas
-- en ligne : l'API d'avant, sur l'essai seulement, refuse ces formes le temps de son déploiement.
-- RETOUR ARRIÈRE : rejouer `private.etat_monde_cuisine` et `private.chose_a_faire` de 0459 avec leurs `revoke`, puis
--   drop function private.cuisiner_choses_a_faire(uuid, timestamptz);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function private.cuisiner_choses_a_faire(p_person uuid, p_now timestamptz) returns jsonb
language sql stable security invoker set search_path = '' as $$
  with active as (
    select s.id, s.state, s.ended_at
      from public.user_profile me
      join public.cook_session s on s.household_id = me.household_id
     where me.id = p_person and s.state in ('paused', 'to_store')
  )
  select coalesce(
    (select jsonb_build_object('kind', 'to_store', 'session_id', a.id,
                               'portions', private.cuisiner_barquettes_a_ranger(a.id), 'since', a.ended_at)
       from active a
      where a.state = 'to_store' and a.ended_at < p_now - interval '1 hour'),
    (select jsonb_build_object('kind', 'paused', 'session_id', a.id, 'since', p.from_at)
       from active a
       join public.cook_pause p on p.session_id = a.id and p.to_at is null
      where a.state = 'paused' and p.from_at < p_now - interval '24 hours'))
$$;

create or replace function private.chose_a_faire(p_person uuid, p_household uuid, p_now timestamptz, p_day date,
                                                 p_meal text)
returns jsonb
language sql stable security invoker set search_path = public, pg_temp as $$
  select coalesce(private.chose_a_faire_du_foyer(p_household, p_now), private.cuisiner_choses_a_faire(p_person, p_now))
$$;

create or replace function private.etat_monde_cuisine(p_person uuid, p_household uuid, p_now timestamptz, p_day date,
                                                      p_meal text)
returns jsonb
language sql stable security invoker set search_path = public, pg_temp as $$
  with bulle as (
    select private.cuisiner_etat(p_household, p_now) -> 'bubble' as b
  ), derniere_cuisine as (
    select max(lancee) as lancee
      from (select s.started_at as lancee from public.cook_session s where s.household_id = p_household
            union all
            select c.cook_at from public.cycle c where c.household_id = p_household) lancees
  )
  select case b ->> 'situation'
           when 'ringing' then jsonb_build_object('state', 'ringing')
           when 'cooking' then jsonb_build_object('state', 'cooking', 'done', b -> 'done', 'total', b -> 'total')
           when 'to_store' then jsonb_build_object(
             'state', 'to_store', 'portions', b -> 'portions',
             'since_minutes', (select floor(extract(epoch from p_now - s.ended_at) / 60)::int
                                 from public.cook_session s where s.id = (b ->> 'session_id')::uuid))
           when 'paused' then jsonb_build_object('state', 'paused', 'since', b -> 'since')
           when 'ready' then jsonb_build_object('state', 'ready')
           when 'shopping' then jsonb_build_object('state', 'shopping', 'to_buy', b -> 'to_buy')
           when 'menu' then jsonb_build_object('state', 'menu', 'servings', b -> 'servings', 'target', b -> 'target')
           else jsonb_build_object(
             'state', 'new_session',
             'highlight',
               coalesce((select r.state from private.repas_effectifs(p_household, p_day, p_day, p_now) r
                          where r.person_id = p_person and r.meal = p_meal) = 'nothing_planned'
                        and private.etat_monde_semaine(p_person, p_household, p_now, p_day, p_meal) ->> 'state'
                            = 'nothing_planned', false),
             'suggested_day',
               p_day + (coalesce(extract(isodow from d.lancee at time zone 'Europe/Paris')::int, 7)
                        - extract(isodow from p_day)::int + 7) % 7)
         end
    from bulle, derniere_cuisine d
$$;

revoke all on function private.cuisiner_choses_a_faire(uuid, timestamptz),
  private.chose_a_faire(uuid, uuid, timestamptz, date, text),
  private.etat_monde_cuisine(uuid, uuid, timestamptz, date, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
