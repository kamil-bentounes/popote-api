-- ═══════════════════════════════════════════════════════════════════════════
-- 0280 · LES PLATS QU'ON PEUT POSER SUR UN REPAS (plan Semaine et Frigo, W12a ; spec § 5.2)
--
-- La feuille d'un repas, « Un autre plat » : `private.plats_pour_un_repas(p_household, p_person, p_day, p_meal, p_now)`
-- rend un plat par entrée, s'il a une part libre (réservée par aucun repas ni en attente de devenir :
-- `private.parts_reservees`), vivante et encore bonne ce jour-là (`due_on` après le jour du repas). Pour chaque plat, la
-- part que le serveur poserait, comme au placement (`domain.placement`) : une part congelée sur le repas du jour (elle
-- n'a pas pu être sortie la veille) en dernier recours, puis la sienne, celle de personne, celle de l'autre, puis sortie,
-- au frigo, au congélateur, puis la plus pressée (au congélateur, la plus anciennement congelée). Le frigo d'abord, puis
-- la part la plus pressée, puis le nom. Une part congelée dit le jour où la sortir (la veille du repas) ; sur le repas du
-- jour, elle reste offerte, « encore congelée » (spec § 5.2).
--
-- `public.plats_pour_un_repas(p_day, p_meal, p_person)` en est la porte, comme `placement_etat` (0278) : `security
-- definer`, bornée à `auth.uid()` et à son foyer, à l'heure de `public.maintenant()`, `p_meal` en code de l'API
-- (`lunch`, `dinner`), `p_person` nul pour soi. Statut rendu : `ok` (`choices`), `aucun_foyer`, `introuvable` (une
-- personne d'un autre foyer ou inconnue, sans rien dire de ses plats), `cible_impossible` (un repas passé, au-delà
-- d'aujourd'hui + 6, ou qui n'est ni le midi ni le soir).
--
-- COMPATIBLE avec l'appli en ligne : fonctions neuves, en lecture seule, que rien n'appelle encore.
--
-- Retour arrière :
--   drop function public.plats_pour_un_repas(date, text, uuid);
--   drop function private.plats_pour_un_repas(uuid, uuid, date, text, timestamptz);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function private.plats_pour_un_repas(p_household uuid, p_person uuid, p_day date, p_meal text,
                                            p_now timestamptz)
returns jsonb language sql stable set search_path = public, pg_temp as $$
  with jour as (
    select private.jour_de_paris(p_now) as today
  ), reservees as (
    select r.portion_id from private.parts_reservees(p_household, p_now) r
  ), libres as (
    select p.*, p.location = 'congelateur' and p.state = 'au_frais' as congelee,
           count(*) over (partition by p.dish_id) as portions
      from public.portion p
     where p.household_id = p_household
       and p.state in ('au_frais', 'decongelee') and p.due_on > p_day
       and not exists (select 1 from reservees r where r.portion_id = p.id)
  ), choisies as (
    select distinct on (l.dish_id) l.*, l.congelee and p_day = j.today as encore_congelee
      from libres l, jour j
     order by l.dish_id,
              l.congelee and p_day = j.today,
              case when l.for_user_id = p_person then 0 when l.for_user_id is null then 1 else 2 end,
              case when l.state = 'decongelee' then 0 when l.congelee then 2 else 1 end,
              case when l.congelee then private.jour_de_paris(l.frozen_at) else l.due_on end,
              l.id
  )
  select coalesce(jsonb_agg(jsonb_build_object(
           'dish', jsonb_build_object('dish_id', c.dish_id, 'short_name', private.nom_court(c.label),
                                      'image_id', (select img.id from public.recipe img
                                                    where img.id = c.recipe_id and img.image_url is not null)),
           'place', case when c.location = 'congelateur' then 'freezer' else 'fridge' end,
           'portions', c.portions,
           'urgency', private.urgence_de_la_part(c.location, c.state, c.due_on, j.today),
           'portion_id', c.id,
           'due_on', c.due_on,
           'take_out_on', case when c.congelee and not c.encore_congelee then p_day - 1 end,
           'still_frozen', c.encore_congelee)
         order by c.location = 'congelateur', c.due_on, private.nom_court(c.label), c.dish_id), '[]')
    from choisies c, jour j
$$;
comment on function private.plats_pour_un_repas(uuid, uuid, date, text, timestamptz) is
  'Les plats qu''on peut poser sur un repas, avec la part que le serveur poserait, comme au placement. Fermée à tout rôle.';
revoke all on function private.plats_pour_un_repas(uuid, uuid, date, text, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

create function public.plats_pour_un_repas(p_day date, p_meal text, p_person uuid) returns jsonb
language plpgsql stable security definer set search_path = public, pg_temp as $$
declare
  v_me constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_meal constant text := private.repas_de_la_base(p_meal);
  v_person constant uuid := coalesce(p_person, v_me);
begin
  if v_me is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if not exists (select 1 from public.user_profile m where m.id = v_person and m.household_id = v_household) then
    return jsonb_build_object('status', 'introuvable');
  end if;
  -- Un jour d'avant aujourd'hui finit avant maintenant : la fin du repas suffit à l'écarter.
  if v_meal is null or p_day is null or p_day > private.jour_de_paris(v_now) + 6
     or private.fin_du_repas(p_day, v_meal) <= v_now then
    return jsonb_build_object('status', 'cible_impossible');
  end if;
  return jsonb_build_object('status', 'ok',
                            'choices', private.plats_pour_un_repas(v_household, v_person, p_day, v_meal, v_now));
end;
$$;
comment on function public.plats_pour_un_repas(date, text, uuid) is
  'Les plats qu''on peut poser sur un repas d''un membre du foyer de la personne connectée, à l''heure de la base ; statut rendu.';
revoke all on function public.plats_pour_un_repas(date, text, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.plats_pour_un_repas(date, text, uuid) to authenticated;
