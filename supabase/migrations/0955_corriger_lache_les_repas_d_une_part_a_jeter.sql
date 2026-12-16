-- ═══════════════════════════════════════════════════════════════════════════
-- 0955 · CORRIGER LE JOUR DE CUISSON LÂCHE LES REPAS OÙ LA PART SERAIT DÉJÀ À JETER (spec Semaine § 4.2, § 9 ; vu à la
-- vérification du monde Semaine)
--
-- Reculer le jour de cuisson (`private.corrige_les_parts`, 0285) rapproche la date à manger d'une part qui suivait la
-- règle. Une part prévue sur un repas de ce jour-là ou d'après y restait, à jeter, et la semaine montrait le repas
-- « rien de prévu » sans qu'il soit libre. Une part à jeter n'est jamais placée (§ 4.2) : chaque case prévue d'une part
-- corrigée, du jour de sa nouvelle date en avant, la lâche, et la réponse les rend (`released_meals`, comme « Jeter »,
-- « Sortir » et « Il y en a moins »).
--
-- `private.lache_les_cases_a_jeter(p_household, p_ids)` : comme `private.lache_les_cases` (0752), mais le seuil est la
-- date de chaque part, pas une seule date pour toutes. Le cœur de la correction change en place, comme en 0954 : un
-- passage qui n'est pas reconnu une fois exactement lève.
--
-- COMPATIBLE : même signature ; la réponse gagne `released_meals`. L'appli en ligne n'appelle pas la correction.
--
-- RETOUR ARRIÈRE : le même bloc, colonnes inversées, puis
--   drop function private.lache_les_cases_a_jeter(uuid, uuid[]) ;
--   les repas lâchés le restent.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

create function private.lache_les_cases_a_jeter(p_household uuid, p_ids uuid[]) returns jsonb
language sql volatile set search_path = public, pg_temp as $$
  with lachees as (
    update public.meal_slot s set portion_id = null
      from public.portion p
     where s.household_id = p_household and s.portion_id = p.id and p.id = any(p_ids) and s.state = 'prevu'
       and s.day >= p.due_on
    returning s.user_profile_id, s.day, s.meal
  )
  select coalesce(jsonb_agg(jsonb_build_object('day', l.day, 'meal', private.repas_de_l_api(l.meal),
                                               'person_id', l.user_profile_id)
                            order by l.day, l.meal = 'diner', l.user_profile_id), '[]')
    from lachees l
   where l.meal in ('dejeuner', 'diner')
$$;
revoke all on function private.lache_les_cases_a_jeter(uuid, uuid[])
  from public, anon, authenticated, service_role, popote_api, popote_internal;

do $migration$
declare
  v_fonction constant regprocedure := 'private.corrige_les_parts(uuid, uuid, jsonb, jsonb, timestamptz)';
  v_avant constant text := $p$  perform set_config('popote.geste', '', true);

  return jsonb_build_object('status', 'ok');$p$;
  v_apres constant text := $p$  perform set_config('popote.geste', '', true);

  return jsonb_build_object('status', 'ok', 'released_meals', private.lache_les_cases_a_jeter(p_household, v_ids));$p$;
  v_corps text := pg_get_functiondef(v_fonction);
begin
  if (length(v_corps) - length(replace(v_corps, v_avant, ''))) / length(v_avant) <> 1 then
    raise exception '% : le passage n''a pas été reconnu', v_fonction;
  end if;
  execute replace(v_corps, v_avant, v_apres);
end $migration$;
