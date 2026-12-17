-- ═══════════════════════════════════════════════════════════════════════════
-- 0933 · LE JOURNAL DES OBJECTIFS PART AVEC LE PROFIL (défaut verif-monde-foyer, tour 3)
--
-- L'écran du départ promet « Tes objectifs et tes repas notés disparaissent, même si tu reviens. » Les objectifs
-- (`nutrition_target`) suivent le profil en cascade, mais leur journal `goal_change` (0301) est relié au compte Auth,
-- qui reste 30 jours : après un départ ou un retrait, ses lignes restaient en base, et revenaient dans l'export de la
-- personne revenue par une invitation.
--
-- Un déclencheur `before delete` sur `user_profile` les efface, comme celui de l'assistant (0318) : quitter le foyer,
-- en être retirée et supprimer son compte passent tous par la suppression du profil (`private.sort_du_foyer`). Il
-- passe après `user_profile_avant_suppression` (0182, ordre alphabétique), qui prend le foyer puis la personne :
-- `regle_mes_objectifs` écrit sous le même verrou de la personne, un changement simultané attend le départ, puis ne
-- trouve plus de foyer. La copie du départ (`account_departure_archive`) est prise avant `sort_du_foyer` : elle garde
-- ces changements 30 jours, pour l'export de la personne partie.
--
-- DROITS : la fonction du déclencheur, à personne.
-- COMPATIBLE avec l'appli en ligne : l'ancienne appli n'écrit ni ne lit `goal_change`.
-- RETOUR ARRIÈRE :
--   drop trigger user_profile_oublie_ses_objectifs on public.user_profile;
--   drop function private.oublie_les_objectifs_du_profil();
--   (les lignes effacées ne reviennent pas : elles sont dans la copie du départ tant qu'elle existe).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

create function private.oublie_les_objectifs_du_profil()
returns trigger language plpgsql security definer set search_path = '' as $$
begin
  -- `replaced_by` pointe vers une ligne de la même personne : tout part dans la même instruction.
  delete from public.goal_change g where g.person_id = old.id;
  return old;
end $$;
revoke all on function private.oublie_les_objectifs_du_profil()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

create trigger user_profile_oublie_ses_objectifs before delete on public.user_profile
  for each row execute function private.oublie_les_objectifs_du_profil();

-- Les lignes laissées par les départs et les retraits d'avant ce déclencheur.
delete from public.goal_change g
 where not exists (select 1 from public.user_profile p where p.id = g.person_id);
