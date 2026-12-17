-- ═══════════════════════════════════════════════════════════════════════════
-- 0934 · LA COULEUR LUE SE VÉRIFIE (défaut verif-monde-foyer, tour 3)
--
-- Sam met Léa en Ciel pendant que Léa se met en Rose : les deux écritures passaient, la dernière gagnait, et l'écran
-- de celle qui avait écrit la première gardait « Ça te va bien ! » sur une couleur qui n'était plus la sienne.
--
-- `public.regle_la_couleur` prend un troisième paramètre, facultatif : la couleur du membre que l'écran a lue. Si
-- elle a changé depuis, rien ne s'écrit et la fonction rend `couleur_changee` avec la grille du foyer, pour que
-- l'écran relise au lieu d'écraser. La vérification se fait sous les verrous déjà pris (foyer, puis les profils).
-- Une couleur déjà celle demandée reste `already_done`, même lue avant : le résultat est celui voulu (un rejeu
-- sans sa clé d'idempotence, ou les deux qui choisissent la même).
-- Sans le paramètre (l'assistant, 0541, et l'API en ligne), rien ne change : le dernier qui écrit gagne.
--
-- DROITS : inchangés, à `authenticated` seul.
-- COMPATIBLE avec l'appli en ligne : l'appel à deux paramètres prend la valeur par défaut.
-- RETOUR ARRIÈRE : recréer la fonction de 0303 (§ 6) après
--   drop function public.regle_la_couleur(uuid, integer, integer);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

drop function public.regle_la_couleur(uuid, integer);

create function public.regle_la_couleur(p_member uuid, p_color integer, p_expected_color integer default null)
returns table (o_status text, o_colors jsonb)
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_household constant uuid := public.current_household();
  v_current_color smallint;
begin
  -- Un nul libérerait la couleur.
  if p_color is null or p_color not between 1 and 6 then
    return query select 'couleur_invalide'::text, null::jsonb;
    return;
  end if;
  if v_household is null then
    return query select 'aucun_foyer'::text, null::jsonb;
    return;
  end if;
  perform public.verrou_du_foyer(v_household);
  perform 1 from public.user_profile u where u.household_id = v_household order by u.id for update;
  select u.color_slot into v_current_color from public.user_profile u
   where u.id = p_member and u.household_id = v_household;
  if not found then
    return query select 'membre_introuvable'::text, null::jsonb;
    return;
  end if;
  if v_current_color = p_color then
    o_status := 'already_done';
  elsif p_expected_color is not null and v_current_color is distinct from p_expected_color then
    o_status := 'couleur_changee';
  elsif exists (select 1 from public.user_profile u where u.household_id = v_household and u.color_slot = p_color) then
    o_status := 'couleur_prise';
  else
    update public.user_profile u set color_slot = p_color where u.id = p_member;
    o_status := 'ok';
  end if;
  return query
    select o_status, pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object('member_id', u.id, 'color_slot', u.color_slot)
                                          order by u.id)
      from public.user_profile u
     where u.household_id = v_household;
end;
$$;
revoke all on function public.regle_la_couleur(uuid, integer, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.regle_la_couleur(uuid, integer, integer) to authenticated;
