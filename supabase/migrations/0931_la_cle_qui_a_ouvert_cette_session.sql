-- ═══════════════════════════════════════════════════════════════════════════
-- 0931 · LA CLÉ QUI A OUVERT CETTE SESSION
--        (vérification monde-foyer : Sam, entré par son empreinte, la retire et se retrouve à « Entrer » sans
--        avoir été prévenu, avec « Ta session a expiré »)
--
-- Retirer une clé ferme les sessions qu'elle a ouvertes (0155), celle qui fait la requête comprise. La liste des
-- clés le dit maintenant d'avance : `public.cle_de_ma_session` rend la clé qui a ouvert la session de ce cookie
-- (`opened_with_credential`), ou null (ouverte par un code, ou cookie qui n'est pas celui de la personne). Rien
-- d'autre ne sort : ni la session, ni une clé d'une autre personne.
--
-- NUMÉRO : tranche 0930-0939.
-- COMPATIBLE avec l'appli en ligne : une fonction de plus, que l'API d'avant n'appelle pas.
-- RETOUR ARRIÈRE : drop function public.cle_de_ma_session(bytea);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

create or replace function public.cle_de_ma_session(p_token_hash bytea)
returns uuid
language plpgsql
stable
security definer
set search_path = ''
as $$
begin
  if auth.uid() is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  return (
    select s.opened_with_credential
      from public.login_session s
     where s.id = private.session_du_jeton(auth.uid(), p_token_hash)
  );
end;
$$;
comment on function public.cle_de_ma_session(bytea) is
  'La clé qui a ouvert la session de ce cookie, pour la personne du contexte ; null sinon. authenticated seul.';
revoke all on function public.cle_de_ma_session(bytea)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cle_de_ma_session(bytea) to authenticated;
