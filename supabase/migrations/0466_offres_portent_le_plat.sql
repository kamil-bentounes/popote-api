-- ═══════════════════════════════════════════════════════════════════════════
-- 0466 · LES OFFRES DE REMPLACEMENT PORTENT LEUR PLAT (plan Semaine et Frigo, D21 ; demande du front, N7f)
--
--  `private.offres_de_remplacement` ajoute à chaque offre le plat de la part offerte (`dish_id`) et son nom court
--  (`short_name`, `private.nom_court`, comme la bulle `replacement` de 0274) : « Je te mets une part de gratin lundi
--  soir ? » se dit sans relire le frigo. La part offerte peut être d'un autre plat que celle perdue.
--
-- COMPATIBLE avec l'appli en ligne : même signature, chaque offre gagne deux clés que l'ancienne appli ignore.
--
-- RETOUR ARRIÈRE : rejouer `private.offres_de_remplacement` de 0450 (`create or replace`, mêmes droits).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Pour chaque repas perdu encore à venir, dans l'ordre du jour, une part libre (qu'aucun repas ne réserve, ni déjà
-- offerte), bonne ce jour-là et pas gardée pour un autre : du même plat d'abord, du frigo d'abord, la plus pressée
-- d'abord (l'ordre du remplacement de la bulle, 0274). Une part par repas, tant qu'il en reste.
create or replace function private.offres_de_remplacement(p_household uuid, p_lost jsonb, p_now timestamptz)
returns jsonb
language plpgsql stable set search_path = public, pg_temp as $$
declare
  v_taken uuid[] := array(select r.portion_id from private.parts_reservees(p_household, p_now) r);
  v_offers jsonb := '[]';
  v_portion record;
  m record;
begin
  for m in select x.day, x.meal, x.person_id, x.dish_id
             from jsonb_to_recordset(p_lost) as x (day date, meal text, person_id uuid, dish_id uuid)
            where private.fin_du_repas(x.day, x.meal) > p_now
            order by x.day, x.meal = 'diner', x.person_id
  loop
    select p.id, p.dish_id, p.label into v_portion
      from public.portion p
     where p.household_id = p_household and p.state in ('au_frais', 'decongelee') and p.due_on > m.day
       and (p.for_user_id is null or p.for_user_id = m.person_id)
       and not p.id = any(v_taken)
     order by p.dish_id = m.dish_id desc, p.location = 'frigo' desc, p.due_on, p.created_at, p.id
     limit 1;
    continue when not found;
    v_taken := v_taken || v_portion.id;
    v_offers := v_offers || jsonb_build_object(
      'portion_id', v_portion.id, 'day', m.day, 'meal', private.repas_de_l_api(m.meal), 'person_id', m.person_id,
      'slot_version', (select s.version from public.meal_slot s
                        where s.household_id = p_household and s.user_profile_id = m.person_id and s.day = m.day
                          and s.meal = m.meal),
      'dish_id', v_portion.dish_id, 'short_name', private.nom_court(v_portion.label));
  end loop;
  return v_offers;
end $$;
comment on function private.offres_de_remplacement(uuid, jsonb, timestamptz) is
  'D21 : une part libre à poser sur chaque repas à venir qui a perdu la sienne, avec son plat.';

revoke all on function private.offres_de_remplacement(uuid, jsonb, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
