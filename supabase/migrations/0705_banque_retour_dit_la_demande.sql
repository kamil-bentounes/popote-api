-- ═══════════════════════════════════════════════════════════════════════════
-- 0705 · LE RETOUR DE LA BANQUE DIT QUELLE DEMANDE IL TERMINE (spec Budget § 11.6 ; défaut l.100, corr-budget-web)
--
-- Après un refus chez la banque, l'écran relance le parcours d'où la personne venait (« Brancher un compte perso »,
-- « Renouveler ») et, après un renouvellement, dit « C'est reparti ! Jusqu'au … » du bon accès. La route ne rendait que
-- l'issue. `public.budget_prend_la_demande` (0173) rend désormais la demande aussi quand elle rejoue une issue
-- (recharger la page) ; la route en tire `account_use`, `purpose` et `supersedes`. Seule la personne qui tient le
-- `state` (ou sa propre session) les lit, comme l'issue ; une demande introuvable rend toujours le même `404`.
--
-- Le reste du corps est celui de 0173, à l'identique.
--
-- DROITS : `popote_api` seul, comme dans 0173 ; redits.
-- COMPATIBLE avec l'appli en ligne : même signature ; le rejeu gagne une clé `request` que l'ancienne appli ignore.
-- RETOUR ARRIÈRE : remettre le corps de `public.budget_prend_la_demande` de 0173.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function public.budget_prend_la_demande(
  p_state_id uuid, p_secret_hash bytea, p_session_person uuid, p_now timestamptz
) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_demande public.budget_bank_authorization;
  v_introuvable constant jsonb := jsonb_build_object('status', 'introuvable');
  v_requete jsonb;
begin
  if p_state_id is null or p_secret_hash is null or p_now is null then
    return v_introuvable;
  end if;
  select * into v_demande from public.budget_bank_authorization where id = p_state_id for update;
  if not found then
    return v_introuvable;
  end if;
  if p_session_person is not null and p_session_person <> v_demande.person_id then
    return v_introuvable;
  end if;
  if not private.budget_egaux_en_temps_constant(v_demande.secret_hash, p_secret_hash) or v_demande.expires_at <= p_now then
    return v_introuvable;
  end if;
  if not exists (
       select 1 from public.user_profile u
        where u.id = v_demande.person_id and u.household_id = v_demande.household_id and u.created_at = v_demande.membership_at) then
    return v_introuvable;
  end if;
  v_requete := jsonb_build_object(
    'id', v_demande.id, 'person_id', v_demande.person_id, 'household_id', v_demande.household_id,
    'account_use', v_demande.account_use, 'purpose', v_demande.purpose, 'supersedes_id', v_demande.supersedes_id,
    'aspsp_name', v_demande.aspsp_name, 'aspsp_country', v_demande.aspsp_country,
    'disclosure_version', v_demande.disclosure_version);
  if v_demande.state = 'pending' then
    update public.budget_bank_authorization set state = 'exchanging', lease_until = p_now + interval '60 seconds'
     where id = v_demande.id;
    return jsonb_build_object('status', 'ok', 'replay', false, 'request', v_requete);
  end if;
  if v_demande.state in ('consumed', 'refused', 'no_accounts') then
    return jsonb_build_object('status', 'ok', 'replay', true, 'outcome', v_demande.state, 'request', v_requete);
  end if;
  return v_introuvable;
end $$;

revoke all on function public.budget_prend_la_demande(uuid, bytea, uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_internal;
grant execute on function public.budget_prend_la_demande(uuid, bytea, uuid, timestamptz) to popote_api;
