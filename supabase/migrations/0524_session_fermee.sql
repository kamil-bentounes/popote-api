-- ═══════════════════════════════════════════════════════════════════════════
-- 0524 · LA SESSION FERMÉE (revue « œil frais » du parcours Entrer, E8 ; spec § 4)
--
-- Une session refusée rendait toujours `401 pas_de_session`. L'écran « Cet appareil a été déconnecté » a besoin de
-- savoir que la session présentée a été fermée (déconnexion depuis un autre appareil, départ du foyer, retrait,
-- connexion d'une autre personne sur ce navigateur) et non simplement échue ou inconnue.
-- `public.la_session_est_fermee` le dit, pour l'empreinte du jeton présenté, quand `lit_la_session` n'a rien rendu.
--
-- CE QUE ÇA APPREND : rien à qui invente un jeton (aucune empreinte ne correspond). Seul celui qui a tenu un jeton
-- vrai apprend qu'il a été fermé, pas quand ni par qui. Une personne bannie ou supprimée garde `pas_de_session`.
-- La ligne fermée vit 30 jours (`purge_login_session`) ; ensuite le jeton est inconnu, `pas_de_session`.
--
-- COMPATIBLE avec l'appli en ligne : une fonction neuve, que seule l'API qui suit appelle.
--
-- DROITS : `popote_api` seul l'exécute (la lecture de la session se fait sous lui, avant `authenticated`).
--
-- RETOUR ARRIÈRE :
--   drop function public.la_session_est_fermee(bytea);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

create function public.la_session_est_fermee(p_hash bytea)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select exists (
    select 1
      from public.login_session s
      join auth.users u on u.id = s.person_id
     where s.token_hash = p_hash
       and s.revoked_at is not null
       and (u.banned_until is null or u.banned_until <= pg_catalog.now())
       and u.deleted_at is null);
$$;
comment on function public.la_session_est_fermee(bytea) is
  'Vrai si la session de ce jeton a été fermée (revoked_at) et que sa personne n''est ni bannie ni supprimée ; n''écrit rien. popote_api seulement.';
revoke all on function public.la_session_est_fermee(bytea)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.la_session_est_fermee(bytea) to popote_api;
