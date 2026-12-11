-- ═══════════════════════════════════════════════════════════════════════════
-- 0202 · LA BANQUE : CHOISIR LES COMPTES (voie Banque K4c ; décisions D5, D16)
--
-- La session de la banque ne décrit ses comptes que par leur `uid` et leur empreinte (ni rang ni numéro masqué) : l'application
-- retrouve l'`uid` d'un compte proposé par son identité, puis le chiffre pour le compte qui le portera (contexte
-- `budget_bank_account|uid|<compte>`), celui de la connexion remplacée lors d'un renouvellement ou d'une reprise.
--   `budget_comptes_retenus` (0173)       rend aussi l'identité du compte proposé, en hexadécimal ; `identity_hmac` reste fermé à
--                                        `authenticated` : seule cette fonction de `popote_api` le rend.
--   `budget_choisit_les_comptes` (0173)  reçoit les `uid` chiffrés indexés par le compte qui les portera, et non plus par le compte
--                                        proposé. Ce compte est recalculé sous le verrou du foyer : si la connexion remplacée l'a perdu
--                                        pendant l'appel à la banque, le choix est refusé (`comptes_changes`) au lieu de ranger un
--                                        `uid` que plus rien ne déchiffrerait.
--
-- DROITS : ceux de 0173, reposés : `budget_comptes_retenus` à `popote_api` seul, `budget_choisit_les_comptes` à `authenticated` seul.
-- COMPATIBLE avec l'appli en ligne : les deux fonctions n'ont aucun appelant avant K4c.
-- RETOUR ARRIÈRE : recréer les deux fonctions avec leur définition de 0173 (`drop function public.budget_comptes_retenus(uuid, uuid,
-- uuid[]);` d'abord : son type de retour change) et reposer leurs droits comme ci-dessous.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

drop function public.budget_comptes_retenus(uuid, uuid, uuid[]);

create function public.budget_comptes_retenus(p_person uuid, p_connection uuid, p_accounts uuid[])
returns table (proposed_id uuid, retained_id uuid, identity_hex text)
language sql stable security definer set search_path = '' as $$
  select a.id, coalesce(b.id, a.id), pg_catalog.encode(a.identity_hmac, 'hex')
    from public.budget_bank_connection c
    join public.budget_bank_account a on a.connection_id = c.id and a.id = any (p_accounts)
    left join public.budget_bank_account b
      on b.connection_id = c.supersedes_id and b.identity_hmac = a.identity_hmac and b.chosen
   where c.id = p_connection and c.granted_by = p_person and c.state = 'choosing_account' $$;

create or replace function public.budget_choisit_les_comptes(
  p_connection uuid, p_accounts uuid[], p_confirm text, p_version int, p_uids_enc jsonb, p_key_id smallint
) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_etat text;
  v_c public.budget_bank_connection;
  v_ancienne public.budget_bank_connection;
  v_a public.budget_bank_account;
  v_b public.budget_bank_account;
  v_uid bytea;
  v_attendue text;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_connection is null or p_accounts is null or p_confirm is null or p_version is null or p_key_id is null
     or p_uids_enc is null or pg_catalog.jsonb_typeof(p_uids_enc) <> 'object'
     or pg_catalog.cardinality(p_accounts) not between 1 and 50
     or (select pg_catalog.count(distinct x) from pg_catalog.unnest(p_accounts) as x) <> pg_catalog.cardinality(p_accounts) then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_c from public.budget_bank_connection
   where id = p_connection and household_id = v_foyer and granted_by = v_personne for update;
  if not found then
    return jsonb_build_object('status', 'introuvable');
  end if;
  -- Un choix déjà fait, rejoué (double clic, relance réseau) : le même résultat, rien de changé.
  if v_c.state <> 'choosing_account' then
    if v_c.state in ('reading', 'connected', 'unreachable') and v_c.version = p_version + 1 then
      return private.budget_resultat_du_choix(v_c, true);
    end if;
    return jsonb_build_object('status', 'introuvable');
  end if;
  select state into v_etat from public.budget_plan where household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'sans_plan');
  end if;
  if v_etat = 'paused' then
    return jsonb_build_object('status', 'plan_en_pause');
  end if;
  if v_c.version <> p_version then
    return jsonb_build_object('status', 'version_perimee', 'version', v_c.version);
  end if;
  v_attendue := case v_c.account_use when 'joint' then 'confirm_joint' else 'confirm_personal' end;
  if p_confirm <> v_attendue then
    return jsonb_build_object('status', 'confirmation_requise', 'expected', v_attendue);
  end if;
  if v_c.account_use = 'joint' and pg_catalog.cardinality(p_accounts) <> 1 then
    return jsonb_build_object('status', 'un_seul_compte');
  end if;
  if (select pg_catalog.count(*) from public.budget_bank_account a where a.connection_id = p_connection and a.id = any (p_accounts))
     <> pg_catalog.cardinality(p_accounts) then
    return jsonb_build_object('status', 'compte_inconnu');
  end if;
  if v_c.account_use = 'joint' and exists (
       select 1 from public.budget_bank_account a where a.id = any (p_accounts) and a.kind <> 'CACC') then
    return jsonb_build_object('status', 'compte_non_courant');
  end if;
  begin
    if (select pg_catalog.count(*) from pg_catalog.jsonb_object_keys(p_uids_enc)) <> pg_catalog.cardinality(p_accounts)
       or exists (select 1 from pg_catalog.jsonb_each(p_uids_enc) as u
                   where pg_catalog.jsonb_typeof(u.value) <> 'string'
                      or pg_catalog.octet_length(pg_catalog.decode(u.value #>> '{}', 'base64')) not between 29 and 2048) then
      return jsonb_build_object('status', 'parametre_invalide');
    end if;
  exception when others then
    return jsonb_build_object('status', 'parametre_invalide');
  end;
  -- Chaque `uid` est chiffré pour le compte qui le portera. L'application l'a calculé avant d'appeler la banque, sans ce
  -- verrou : si l'ancienne connexion a perdu ce compte depuis, le contexte de chiffrement ne correspond plus.
  if exists (
       select 1
         from public.budget_bank_account a
         left join public.budget_bank_account b
           on b.connection_id = v_c.supersedes_id and b.identity_hmac = a.identity_hmac and b.chosen
        where a.connection_id = p_connection and a.id = any (p_accounts)
          and not (p_uids_enc ? coalesce(b.id, a.id)::text)) then
    return jsonb_build_object('status', 'comptes_changes');
  end if;
  if v_c.account_use = 'joint' and exists (
       select 1 from public.budget_bank_connection
        where household_id = v_foyer and account_use = 'joint' and state in ('reading', 'connected', 'unreachable')
          and id is distinct from v_c.supersedes_id) then
    -- Le refus est définitif : la candidate et sa session ne servent plus.
    perform private.budget_ferme_la_session(p_connection);
    delete from public.budget_bank_connection where id = p_connection;
    return jsonb_build_object('status', 'connexion_existante');
  end if;
  -- Une identité déjà branchée dans le foyer, ailleurs que dans la connexion qu'on remplace : refus.
  if exists (
       select 1
         from public.budget_bank_account a
         join public.budget_bank_account b on b.identity_hmac = a.identity_hmac and b.chosen and b.id <> a.id
         join public.budget_bank_connection bc on bc.id = b.connection_id
        where a.id = any (p_accounts) and bc.household_id = v_foyer and bc.id <> p_connection
          and bc.state in ('reading', 'connected', 'unreachable')
          and bc.id is distinct from v_c.supersedes_id) then
    return jsonb_build_object('status', 'compte_deja_branche');
  end if;

  -- La connexion remplacée : révoquée (sauf si elle a déjà fini), sa session en fermeture.
  if v_c.supersedes_id is not null then
    select * into v_ancienne from public.budget_bank_connection where id = v_c.supersedes_id for update;
    if found then
      if v_ancienne.state not in ('revoked', 'expired') then
        update public.budget_bank_connection
           set state = 'revoked', revoked_at = v_now, version = version + 1
         where id = v_ancienne.id;
      end if;
      perform private.budget_ferme_la_session(v_ancienne.id);
    end if;
  end if;

  for v_a in
    select * from public.budget_bank_account a where a.connection_id = p_connection and a.id = any (p_accounts) order by a.ordinal
  loop
    select * into v_b from public.budget_bank_account b
     where b.connection_id = v_c.supersedes_id and b.identity_hmac = v_a.identity_hmac and b.chosen;
    v_uid := pg_catalog.decode(p_uids_enc ->> coalesce(v_b.id, v_a.id)::text, 'base64');
    if v_b.id is not null then
      delete from public.budget_bank_account where id = v_a.id;
      update public.budget_bank_account
         set connection_id = p_connection, ordinal = v_a.ordinal, uid_enc = v_uid, uid_key_id = p_key_id
       where id = v_b.id;
    else
      update public.budget_bank_account set chosen = true, uid_enc = v_uid, uid_key_id = p_key_id where id = v_a.id;
    end if;
  end loop;
  delete from public.budget_bank_account where connection_id = p_connection and not chosen;
  -- Les comptes de la connexion remplacée qui n'ont pas suivi : leur `uid` ne sert plus à rien.
  update public.budget_bank_account set uid_enc = null, uid_key_id = null where connection_id = v_c.supersedes_id;

  update public.budget_bank_connection set state = 'reading', version = version + 1 where id = p_connection
  returning * into v_c;
  return private.budget_resultat_du_choix(v_c, false);
end $$;

revoke all on function public.budget_comptes_retenus(uuid, uuid, uuid[]),
  public.budget_choisit_les_comptes(uuid, uuid[], text, int, jsonb, smallint)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_comptes_retenus(uuid, uuid, uuid[]) to popote_api;
grant execute on function public.budget_choisit_les_comptes(uuid, uuid[], text, int, jsonb, smallint) to authenticated;
