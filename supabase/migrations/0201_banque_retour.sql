-- ═══════════════════════════════════════════════════════════════════════════
-- 0201 · LA BANQUE : LE RETOUR (voie Banque K4b ; décisions D9, D16, D39)
--
-- (1) Les identités déjà branchées du foyer. Le retour de la banque ne propose pas un compte déjà branché dans le foyer (le joint branché n'est pas au choix d'un passage perso,
-- un compte perso branché n'est pas au choix du joint) : `budget_choisit_les_comptes` (0173) le refuserait de toute façon
-- (`compte_deja_branche`), l'écran ne le montre donc pas. La fonction rend, pour une demande en cours d'échange, l'identité
-- (`identity_hmac`, en hexadécimal comme dans 0200) de chaque compte choisi d'une connexion vivante du foyer de la demande, hors la
-- connexion qu'elle remplace (un renouvellement ou une reprise retrouve ses comptes). Même prédicat que le refus de 0173.
-- (2) La demande écartée. La session reçue n'est pas de la banque demandée : elle part en fermeture (jamais perdue, jamais gardée)
-- et la demande en échange devient `expired`, de sorte qu'un rechargement rend le même `404` et non une issue. Une demande dans un
-- autre état ne change pas (seul le retour qui l'a prise l'écarte) ; la session part en fermeture, sauf si la connexion est
-- déjà rangée (un rangement validé dont la réponse s'est perdue : la session sert encore, la fermer tuerait la connexion).
--
-- DROITS : `popote_api` seul, comme `budget_prend_la_demande` et `budget_termine_la_demande` dans la même route publique.
-- COMPATIBLE avec l'appli en ligne : deux fonctions nouvelles, sans appelant avant K4b.
-- RETOUR ARRIÈRE : drop function public.budget_identites_branchees(uuid);
--                  drop function public.budget_ecarte_la_demande(uuid, uuid, bytea, smallint);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function public.budget_identites_branchees(p_state_id uuid)
returns table (identity_hex text)
language sql stable security definer set search_path = '' as $$
  select distinct pg_catalog.encode(b.identity_hmac, 'hex')
    from public.budget_bank_authorization d
    join public.budget_bank_connection bc on bc.household_id = d.household_id
    join public.budget_bank_account b on b.connection_id = bc.id and b.chosen
   where d.id = p_state_id and d.state = 'exchanging'
     and bc.state in ('reading', 'connected', 'unreachable')
     and bc.id is distinct from d.supersedes_id $$;

revoke all on function public.budget_identites_branchees(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_identites_branchees(uuid) to popote_api;

create function public.budget_ecarte_la_demande(
  p_state_id uuid, p_connection_id uuid, p_session_enc bytea, p_key_id smallint
) returns void
language plpgsql security definer set search_path = '' as $$
begin
  if exists (select 1 from public.budget_bank_connection where id = p_connection_id) then
    return;
  end if;
  perform private.budget_ferme_une_session_recue(p_connection_id, p_key_id, p_session_enc);
  update public.budget_bank_authorization set state = 'expired', lease_until = null
   where id = p_state_id and state = 'exchanging';
end $$;

revoke all on function public.budget_ecarte_la_demande(uuid, uuid, bytea, smallint)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_ecarte_la_demande(uuid, uuid, bytea, smallint) to popote_api;
