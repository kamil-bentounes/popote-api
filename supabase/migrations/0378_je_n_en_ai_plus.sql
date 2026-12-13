-- ═══════════════════════════════════════════════════════════════════════════
-- 0378 · « JE N'EN AI PLUS » (plan Cuisiner, voie courses, C4c ; spec § 9.2 ; K8 ; T17)
--
-- `public.cuisiner_sort_du_placard(ligne, version)` : « Plus d'oignons ? Je les retire de ton placard et je les
-- mets sur la liste. » sur une ligne de « Déjà chez toi ».
--  - Toutes les entrées de l'aliment quittent le placard, quels que soient leur lieu, leur quantité et leur source ;
--    les `cook_need_override` qui le disent couvert (`have`, `kept`) dans les sessions qui le demandent sont levés,
--    `without` reste. La ligne repasse à acheter d'elle-même : la liste se dérive du placard et de ces overrides.
--    Une session prête redevient `shopping` (T17).
--  - Rien de l'aliment au placard ni d'override qui le couvre : `already_done`, quelle que soit la version.
--  - Une ligne absente de la liste, qui n'est plus dans « Déjà chez toi » (cochée, ou que le placard ne couvre plus
--    qu'en partie) ou dont la version est périmée : `ligne_changee`, rien ne sort. La ligne n'est pas écrite :
--    sa version ne change pas.
--
-- Écart au plan (issue #609) : pas de journal « par source », aucune table ne journalise le placard.
--
-- VERROUS (A4) : les sessions actives du foyer par identifiant, puis la ligne, puis les `stock_item` de l'aliment par
-- identifiant ; le recalcul de l'état s'appelle sous le verrou des sessions.
-- COMPATIBLE avec l'appli en ligne : une fonction neuve.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_sort_du_placard(text, int);`
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function public.cuisiner_sort_du_placard(p_line text, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_line record;
  v_session uuid;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_line is null or p_version is null or p_version < 0 then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;

  perform 1 from public.cook_session s
   where s.household_id = v_household and s.state in ('menu', 'shopping', 'ready', 'cooking', 'paused', 'to_store')
   order by s.id
     for update;
  perform 1 from public.shopping_line l where l.household_id = v_household and l.line_key = p_line for update;

  select * into v_line from private.cuisiner_liste(v_household) l where l.line_key = p_line;
  if not found then
    return jsonb_build_object('status', 'ligne_changee');
  end if;
  if not exists (select 1 from public.stock_item i
                  where i.household_id = v_household and i.food_id = v_line.food_id)
     and not exists (select 1 from public.cook_need_override o
                      where o.session_id = any(v_line.sessions) and o.food_id = v_line.food_id and o.mode in ('have', 'kept')) then
    return jsonb_build_object('status', 'already_done', 'version', v_line.version);
  end if;
  if v_line.state <> 'at_home' or v_line.version <> p_version then
    return jsonb_build_object('status', 'ligne_changee');
  end if;

  perform 1 from public.stock_item i
   where i.household_id = v_household and i.food_id = v_line.food_id
   order by i.id
     for update;
  delete from public.stock_item i where i.household_id = v_household and i.food_id = v_line.food_id;
  delete from public.cook_need_override o
   where o.session_id = any(v_line.sessions) and o.food_id = v_line.food_id and o.mode in ('have', 'kept');

  foreach v_session in array v_line.sessions loop
    perform private.cuisiner_recalcule_l_etat(v_session);
  end loop;
  return jsonb_build_object('status', 'ok', 'version', v_line.version);
end $$;
comment on function public.cuisiner_sort_du_placard(text, int) is
  '« Je n''en ai plus » : l''aliment d''une ligne de « Déjà chez toi » quitte le placard et repasse à acheter.';

revoke all on function public.cuisiner_sort_du_placard(text, int)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_sort_du_placard(text, int) to authenticated;
