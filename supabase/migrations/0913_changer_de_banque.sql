-- ═══════════════════════════════════════════════════════════════════════════
-- 0913 · CHANGER DE BANQUE
--        (vérification du monde Budget : les réglages n'offraient pas « Changer de banque », § 11.2 et § 12)
--
-- L'accès appartient à celui qui l'a donné : lui seul le renouvelle, change de banque ou le débranche (§ 11.2). Changer de
-- banque est un accord neuf chez une autre banque (`aspsp`) qui remplace le consentement en place (`supersedes`), avec les
-- droits d'un renouvellement : le donneur seul (`acces_d_un_autre` sinon). Une fois le compte choisi, la connexion remplacée
-- est révoquée et sa session fermée (0202) ; ses comptes, qui ne suivent pas, perdent ce qu'un débranchement efface (0176 :
-- les opérations non validées et les soldes ; tout, pour un perso). Les opérations validées du joint restent.
--   `budget_bank_authorization.purpose`  admet `change_bank` ;
--   `budget_demarre_un_accord` (0173)    l'accepte, au donneur seul. Même corps hormis ces deux lignes.
--
-- NUMÉRO : tranche 0910-0919.
-- DROITS : inchangés, rappelés ci-dessous (`authenticated` seul).
-- COMPATIBLE avec l'appli en ligne : un but de plus, qu'elle n'envoie pas ; les trois autres se comportent comme avant.
-- RETOUR ARRIÈRE : expirer les demandes `change_bank` vivantes, recréer `budget_demarre_un_accord` avec sa définition de
--   0173 et remettre la contrainte `purpose in ('new', 'renew', 'take_over')` (les demandes `change_bank` consommées
--   d'abord supprimées : elles ne servent plus une fois leur connexion choisie).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.budget_bank_authorization
  drop constraint budget_bank_authorization_purpose_check,
  add constraint budget_bank_authorization_purpose_check check (purpose in ('new', 'renew', 'take_over', 'change_bank'));

create or replace function public.budget_demarre_un_accord(
  p_id uuid, p_purpose text, p_account_use text, p_aspsp_name text, p_country text, p_supersedes uuid, p_secret_hash bytea
) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_etat text;
  v_ancienne public.budget_bank_connection;
  v_demande public.budget_bank_authorization;
  v_adhesion timestamptz;
  v_candidate uuid;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_id is null or p_purpose is null or p_purpose not in ('new', 'renew', 'take_over', 'change_bank')
     or p_account_use is null or p_account_use not in ('joint', 'personal')
     or p_aspsp_name is null or pg_catalog.char_length(p_aspsp_name) not between 1 and 120
     or p_country is null or p_country !~ '^[A-Z]{2}$'
     or p_secret_hash is null or pg_catalog.octet_length(p_secret_hash) <> 32
     or (p_purpose = 'new') <> (p_supersedes is null) then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  if p_purpose = 'take_over' and p_account_use <> 'joint' then
    return jsonb_build_object('status', 'reprise_impossible');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select state into v_etat from public.budget_plan where household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'sans_plan');
  end if;
  if v_etat = 'paused' then
    return jsonb_build_object('status', 'plan_en_pause');
  end if;

  select * into v_demande from public.budget_bank_authorization where id = p_id;
  if found then
    if v_demande.person_id = v_personne and v_demande.household_id = v_foyer and v_demande.purpose = p_purpose
       and v_demande.account_use = p_account_use and v_demande.aspsp_name = p_aspsp_name
       and v_demande.aspsp_country = p_country and v_demande.supersedes_id is not distinct from p_supersedes
       and private.budget_egaux_en_temps_constant(v_demande.secret_hash, p_secret_hash)
       and v_demande.state = 'pending' and v_demande.expires_at > v_now then
      return jsonb_build_object('status', 'ok', 'replay', true, 'id', v_demande.id, 'expires_at', v_demande.expires_at);
    end if;
    return jsonb_build_object('status', 'identifiant_pris');
  end if;

  perform private.budget_expire_les_demandes(v_foyer, v_now);

  if p_purpose = 'new' then
    if p_account_use = 'joint' and exists (
         select 1 from public.budget_bank_connection
          where household_id = v_foyer and account_use = 'joint' and state in ('reading', 'connected', 'unreachable')) then
      return jsonb_build_object('status', 'connexion_existante');
    end if;
  else
    select * into v_ancienne from public.budget_bank_connection
     where id = p_supersedes and household_id = v_foyer and account_use = p_account_use
       and state in ('reading', 'connected', 'unreachable', 'expired');
    if not found then
      return jsonb_build_object('status', 'introuvable');
    end if;
    if p_purpose in ('renew', 'change_bank') and v_ancienne.granted_by is distinct from v_personne then
      return jsonb_build_object('status', 'acces_d_un_autre');
    end if;
    if p_purpose = 'take_over' and v_ancienne.granted_by = v_personne then
      return jsonb_build_object('status', 'reprise_de_soi');
    end if;
  end if;

  -- Une seule demande vivante pour le joint du foyer, une par personne pour ses comptes : celle d'un autre n'est jamais écrasée.
  if p_account_use = 'joint' and exists (
       select 1 from public.budget_bank_authorization
        where household_id = v_foyer and account_use = 'joint' and state in ('pending', 'exchanging') and person_id <> v_personne) then
    return jsonb_build_object('status', 'demande_en_cours');
  end if;
  update public.budget_bank_authorization set state = 'expired', lease_until = null
   where person_id = v_personne and account_use = p_account_use and state in ('pending', 'exchanging');

  -- Les candidates abandonnées de CETTE personne et de CET usage : leur session part en fermeture, leurs comptes avec elles.
  for v_candidate in
    select id from public.budget_bank_connection
     where household_id = v_foyer and granted_by = v_personne and account_use = p_account_use and state = 'choosing_account'
  loop
    perform private.budget_ferme_la_session(v_candidate);
    delete from public.budget_bank_connection where id = v_candidate;
  end loop;

  select u.created_at into v_adhesion from public.user_profile u where u.id = v_personne and u.household_id = v_foyer;
  insert into public.budget_bank_authorization
    (id, household_id, person_id, account_use, purpose, supersedes_id, aspsp_name, aspsp_country, secret_hash,
     membership_at, state, expires_at, created_at)
  values (p_id, v_foyer, v_personne, p_account_use, p_purpose, p_supersedes, p_aspsp_name, p_country, p_secret_hash,
          v_adhesion, 'pending', v_now + interval '900 seconds', v_now);
  return jsonb_build_object('status', 'ok', 'replay', false, 'id', p_id, 'expires_at', v_now + interval '900 seconds');
end $$;

revoke all on function public.budget_demarre_un_accord(uuid, text, text, text, text, uuid, bytea)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_demarre_un_accord(uuid, text, text, text, text, uuid, bytea) to authenticated;
