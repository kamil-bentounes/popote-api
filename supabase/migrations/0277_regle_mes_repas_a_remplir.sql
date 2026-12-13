-- ═══════════════════════════════════════════════════════════════════════════
-- 0277 · LES REPAS QU'UNE PERSONNE REMPLIT (plan Semaine et Frigo, W11a, S2 ; spec § 5.1, critère 56)
-- `public.regle_mes_repas_a_remplir(midi, soir)` écrit le réglage de la personne connectée, et d'elle seule
-- (`meal_fill_setting`, 0271, lu par `private.repas_vides`, 0273). Nommée autrement que la
-- `regle_les_repas_a_remplir` du plan « Foyer et réglages », qui range ce réglage au foyer (écart n° 9, à trancher) :
-- aucune des deux ne masque l'autre. Ni midi ni soir est un choix : ce n'est pas « rien réglé ».
-- Le profil est lu `for key share` : un départ qui l'efface attend la fin de l'écriture, ou passe avant et la
-- fonction rend `aucun_foyer` ; jamais une violation de clé étrangère. Aucun autre verrou. Le réglage suit la
-- personne : écrit depuis un nouveau foyer, il y passe.
-- COMPATIBLE avec l'appli en ligne : fonction neuve.
-- Retour arrière : drop function public.regle_mes_repas_a_remplir(boolean, boolean); (les réglages écrits restent,
--   inoffensifs.)
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

create function public.regle_mes_repas_a_remplir(p_lunch boolean, p_dinner boolean)
returns jsonb
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_moi constant uuid := auth.uid();
  v_foyer uuid;
begin
  if v_moi is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  if p_lunch is null or p_dinner is null then
    raise exception 'Le midi et le soir sont obligatoires.' using errcode = 'invalid_parameter_value';
  end if;
  select p.household_id into v_foyer from public.user_profile p where p.id = v_moi for key share;
  if v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  insert into public.meal_fill_setting (person_id, household_id, lunch, dinner, updated_at)
  values (v_moi, v_foyer, p_lunch, p_dinner, public.maintenant())
  on conflict (person_id) do update
    set household_id = excluded.household_id, lunch = excluded.lunch, dinner = excluded.dinner,
        updated_at = excluded.updated_at;
  return jsonb_build_object('status', 'ok', 'lunch', p_lunch, 'dinner', p_dinner);
end;
$$;
comment on function public.regle_mes_repas_a_remplir(boolean, boolean) is
  'Les repas que la personne connectée remplit (midi, soir) : `ok` avec le réglage écrit, ou `aucun_foyer`.';
revoke all on function public.regle_mes_repas_a_remplir(boolean, boolean)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.regle_mes_repas_a_remplir(boolean, boolean) to authenticated;
