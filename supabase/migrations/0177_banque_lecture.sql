-- ═══════════════════════════════════════════════════════════════════════════
-- 0177 · LA BANQUE : RÉSERVER, LIRE ET RANGER UNE LECTURE (voie Banque K5b2, migration K-M2 ; spec Budget § 11.3 ; décisions D5, D7, D8, D29, D44)
--
-- Cinq fonctions autour de `budget_bank_read` (0176) :
--   `budget_reserve_une_lecture`            (authenticated)  « Actualiser » : la personne lit un consentement, ou un seul de ses comptes, avec ses en-têtes ;
--   `budget_reserve_une_lecture_de_service` (service_role)   le tour planifié du matin, du soir ou une reprise, sans personne ;
--   `budget_secret_pour_lire`               (popote_api)     la session et les `uid` de la lecture réservée par cette personne ;
--   `budget_secret_du_service`              (service_role)   la même chose pour un tour planifié ;
--   `budget_range_une_lecture`              (popote_api, service_role)  tout ou rien : écrit les opérations et les soldes, ferme la lecture, met à jour le consentement.
--
-- Le quota (D7) se compte par PERSONNE et par BANQUE (donc à travers les renouvellements et les nouveaux branchements), en requêtes, sur 24 heures
-- glissantes, hors lectures avec la personne : 4. Le tour planifié du matin et du soir n'est jamais refusé par la fenêtre ni par la pause ;
-- ils gouvernent les reprises et « Actualiser ». « Actualiser » sans les en-têtes de la personne compte dans le quota. La pause de 10 minutes
-- suit une lecture réussie, PAR COMPTE. Une banque qui a limité le débit (`rate_limited`) n'est plus lue sans la personne pendant 6 heures.
-- Les refus se disent par statut, jamais par exception : `banque_non_branchee`, `acces_arrete`, `lecture_en_cours`, `lecture_en_pause` et
-- `lecture_bloquee` (avec `retry_after_s`), `lecture_hors_quota`, `compte_d_un_autre` (le perso d'un autre), `introuvable`.
--
-- Rotation : la liste des comptes à lire commence par celui dont la dernière lecture réussie est la plus ancienne (jamais lu : d'abord).
-- Une opération avant le début du suivi est `history` (elle ne sert qu'à tirer des règles) ; après, elle est `to_tell` en attendant que
-- `private.budget_apres_une_lecture` (classement, C6) la range. Cette dernière ne perd jamais une lecture : son échec est signalé par un avertissement.
-- Une lecture qui perd l'accès arrête le consentement (`expired`) et supprime sa session (elle n'est plus valable chez la banque).
--
-- DROITS : par fonction, un rôle (voir ci-dessus), `private.*` à personne ; `public`, `anon`, `popote_internal` : rien.
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves que rien n'appelle encore.
-- RETOUR ARRIÈRE : `drop function` des cinq fonctions publiques ci-dessous, puis de `private.budget_cree_la_lecture`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Le geste commun de la réservation : les refus, le quota, la rotation, la ligne `running`.
-- `p_person` : celui qui lit (nul pour un tour planifié) ; `p_account` : un seul compte (nul : tout le consentement).
create function private.budget_cree_la_lecture(
  p_read uuid, p_connection uuid, p_account uuid, p_person uuid, p_kind text, p_with_psu boolean, p_now timestamptz
) returns jsonb
language plpgsql set search_path = '' as $$
declare
  c_quota constant int := 4;
  c_pause constant int := 600;
  v_c public.budget_bank_connection;
  v_en_cours public.budget_bank_read;
  v_derniere timestamptz;
  v_bloque_jusqu timestamptz;
  v_utilisees int;
  v_cout int;
  v_comptes jsonb;
begin
  select * into v_c from public.budget_bank_connection where id = p_connection for update;
  if not found or v_c.state in ('choosing_account', 'revoked') then
    return jsonb_build_object('status', 'banque_non_branchee');
  end if;
  if v_c.state = 'expired' then
    return jsonb_build_object('status', 'acces_arrete');
  end if;
  if p_account is not null and not exists (
       select 1 from public.budget_bank_account a where a.id = p_account and a.connection_id = p_connection and a.chosen) then
    return jsonb_build_object('status', 'introuvable');
  end if;

  -- Une lecture déjà en cours (récente) : on ne double pas ; une lecture oubliée plus de 2 minutes est close en échec.
  select * into v_en_cours from public.budget_bank_read where connection_id = p_connection and outcome = 'running';
  if found then
    if v_en_cours.started_at > p_now - interval '120 seconds' then
      return jsonb_build_object('status', 'lecture_en_cours', 'read_id', v_en_cours.id);
    end if;
    update public.budget_bank_read set outcome = 'failed', finished_at = p_now where id = v_en_cours.id;
  end if;

  -- Une banque qui a limité le débit ne reçoit plus de lecture sans la personne avant la fin du blocage.
  -- Le blocage et le quota suivent la personne et la banque, pas la connexion : renouveler ou rebrancher ne les remet pas à zéro.
  select max(c.background_blocked_until) into v_bloque_jusqu
    from public.budget_bank_connection c
   where c.household_id = v_c.household_id and c.aspsp_name = v_c.aspsp_name and c.aspsp_country = v_c.aspsp_country
     and c.granted_by is not distinct from v_c.granted_by;
  if not p_with_psu and v_bloque_jusqu is not null and v_bloque_jusqu > p_now then
    return jsonb_build_object('status', 'lecture_bloquee',
                              'retry_after_s', ceil(extract(epoch from v_bloque_jusqu - p_now))::int);
  end if;

  -- Un tour du matin ou du soir ne se répète pas dans son créneau : un planificateur qui boucle ne martèle pas la banque.
  if p_kind in ('morning', 'evening') and exists (
       select 1 from public.budget_bank_read r
        where r.connection_id = p_connection and r.kind = p_kind and r.started_at > p_now - interval '5 hours') then
    return jsonb_build_object('status', 'tour_deja_fait');
  end if;

  -- La pause de 10 minutes suit une lecture réussie du compte (un tour du consentement vaut pour tous ses comptes). Les tours du matin et du
  -- soir ne l'attendent pas : un « Actualiser » de 6 h 55 ne doit pas retarder celui de 7 h.
  if p_kind in ('user', 'retry') then
    select max(r.finished_at) into v_derniere
      from public.budget_bank_read r
     where r.connection_id = p_connection and r.outcome in ('ok', 'partial')
       and (p_account is null or r.account_id is null or r.account_id = p_account);
    if v_derniere is not null and v_derniere > p_now - make_interval(secs => c_pause) then
      return jsonb_build_object('status', 'lecture_en_pause',
                                'retry_after_s', ceil(extract(epoch from v_derniere + make_interval(secs => c_pause) - p_now))::int);
    end if;
  end if;

  -- Le quota : des requêtes sans la personne, sur 24 heures glissantes. Le tour du matin ou du soir n'est jamais refusé.
  select case when p_account is null then count(*) else 1 end + case when v_c.account_use = 'joint' then 1 else 0 end
    into v_cout from public.budget_bank_account a where a.connection_id = p_connection and a.chosen;
  if not p_with_psu and p_kind in ('user', 'retry') then
    -- La banque compte par personne et par banque, pas par connexion : un renouvellement ou un nouveau branchement ne remet rien à zéro.
    select coalesce(sum(r.request_count), 0) into v_utilisees
      from public.budget_bank_read r join public.budget_bank_connection c on c.id = r.connection_id
     where c.household_id = v_c.household_id and c.aspsp_name = v_c.aspsp_name and c.aspsp_country = v_c.aspsp_country
       and c.granted_by is not distinct from v_c.granted_by
       and not r.with_psu and r.started_at > p_now - interval '24 hours';
    if v_utilisees + v_cout > c_quota then
      return jsonb_build_object('status', 'lecture_hors_quota', 'used', v_utilisees);
    end if;
  end if;

  -- Les en-têtes de la personne ne se disent pas à la réservation (n'importe quel membre peut l'appeler) : la lecture se compte comme sans eux,
  -- avec son coût estimé, jusqu'à ce que `budget_range_une_lecture` (rôle de l'application) pose ce qui a vraiment été envoyé.
  insert into public.budget_bank_read (id, connection_id, account_id, requested_by, kind, with_psu, started_at, request_count)
  values (p_read, p_connection, p_account, p_person, p_kind, false, p_now, least(v_cout, 100));

  -- Les comptes à lire dans ce tour : la dernière lecture réussie la plus ancienne d'abord.
  select coalesce(jsonb_agg(jsonb_build_object('id', a.id, 'ordinal', a.ordinal, 'last4', a.last4, 'kind', a.kind,
                                               'account_use', a.account_use) order by d.derniere nulls first, a.ordinal), '[]'::jsonb)
    into v_comptes
    from public.budget_bank_account a
    left join lateral (
      select max(r.finished_at) as derniere from public.budget_bank_read r
       where r.connection_id = p_connection and r.outcome in ('ok', 'partial') and (r.account_id = a.id or r.account_id is null)
    ) d on true
   where a.connection_id = p_connection and a.chosen and (p_account is null or a.id = p_account);
  return jsonb_build_object('status', 'ok', 'replay', false, 'read_id', p_read, 'with_psu', p_with_psu,
                            'required_psu_headers', to_jsonb(v_c.required_psu_headers), 'accounts', v_comptes);
end $$;

-- « Actualiser » : seule la personne qui lit. `p_with_psu` dit que l'application compte fournir les en-têtes de la personne : il ne sert qu'à
-- la fenêtre du quota, et la lecture n'est exemptée que si `budget_range_une_lecture` le confirme.
-- Le compte perso d'un autre : `compte_d_un_autre`. Rejouée avec le même `p_read` par la même personne : la même lecture.
create function public.budget_reserve_une_lecture(
  p_read uuid, p_connection uuid, p_account uuid, p_with_psu boolean
) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_c public.budget_bank_connection;
  v_lecture public.budget_bank_read;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_read is null or p_connection is null or p_with_psu is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_c from public.budget_bank_connection where id = p_connection and household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'introuvable');
  end if;
  if v_c.account_use = 'personal' and v_c.granted_by is distinct from v_personne then
    return jsonb_build_object('status', 'compte_d_un_autre');
  end if;
  select * into v_lecture from public.budget_bank_read where id = p_read;
  if found then
    if v_lecture.connection_id = p_connection and v_lecture.requested_by = v_personne
       and v_lecture.account_id is not distinct from p_account then
      return jsonb_build_object('status', 'ok', 'replay', true, 'read_id', p_read, 'outcome', v_lecture.outcome);
    end if;
    return jsonb_build_object('status', 'identifiant_pris');
  end if;
  return private.budget_cree_la_lecture(p_read, p_connection, p_account, v_personne, 'user', p_with_psu, v_now);
end $$;

-- Le tour planifié (service) : sans personne, sans les en-têtes, une lecture tirée ici. Rejoué : `lecture_en_cours`.
create function public.budget_reserve_une_lecture_de_service(p_connection uuid, p_kind text, p_now timestamptz) returns jsonb
language plpgsql security definer set search_path = '' as $$
begin
  if p_connection is null or p_now is null or p_kind is null or p_kind not in ('morning', 'evening', 'retry') then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer((select household_id from public.budget_bank_connection where id = p_connection));
  return private.budget_cree_la_lecture(gen_random_uuid(), p_connection, null, null, p_kind, false, p_now);
end $$;

-- Ce qu'il faut à l'application pour lire : la session de la connexion et, par compte, son `uid` chiffré. Sans réservation à soi : rien.
create function public.budget_secret_pour_lire(p_person uuid, p_read uuid)
returns table (key_id smallint, session_enc bytea, account_id uuid, account_use text, uid_enc bytea, uid_key_id smallint)
language sql stable security definer set search_path = '' as $$
  select s.key_id, s.session_enc, a.id, a.account_use, a.uid_enc, a.uid_key_id
    from public.budget_bank_read r
    join public.budget_bank_secret s on s.connection_id = r.connection_id
    join public.budget_bank_account a on a.connection_id = r.connection_id and a.chosen
   where r.id = p_read and r.outcome = 'running' and r.requested_by = p_person
     and (r.account_id is null or r.account_id = a.id) $$;

create function public.budget_secret_du_service(p_read uuid)
returns table (key_id smallint, session_enc bytea, account_id uuid, account_use text, uid_enc bytea, uid_key_id smallint)
language sql stable security definer set search_path = '' as $$
  select s.key_id, s.session_enc, a.id, a.account_use, a.uid_enc, a.uid_key_id
    from public.budget_bank_read r
    join public.budget_bank_secret s on s.connection_id = r.connection_id
    join public.budget_bank_account a on a.connection_id = r.connection_id and a.chosen
   where r.id = p_read and r.outcome = 'running' and r.requested_by is null
     and (r.account_id is null or r.account_id = a.id) $$;

-- Ranger une lecture, tout ou rien. `p_accounts` : `[{account_id, operations: [{op_date, amount_cents, label, dedupe_key (hex),
-- undated}], balance: {balance_kind, amount_cents, pending_debit_cents, pending_charge_ids} | null, pending_count}]`.
-- `p_person` : celui qui a réservé (nul pour le service). Rend les identifiants des nouvelles opérations.
create function public.budget_range_une_lecture(
  p_person uuid, p_read uuid, p_accounts jsonb, p_requests int, p_fetches int, p_pages int, p_outcome text, p_now timestamptz,
  p_with_psu boolean
) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_lecture public.budget_bank_read;
  v_c public.budget_bank_connection;
  v_suivi_depuis date;
  v_valides boolean := true;
  v_depuis timestamptz;
  v_nouvelles uuid[];
  v_compte record;
begin
  if p_read is null or p_now is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  -- Le foyer d'abord, comme partout ailleurs : le verrou se prend avant les lignes.
  perform public.verrou_du_foyer((select c.household_id from public.budget_bank_read r
                                    join public.budget_bank_connection c on c.id = r.connection_id where r.id = p_read));
  select * into v_lecture from public.budget_bank_read where id = p_read for update;
  if not found or v_lecture.outcome <> 'running' or v_lecture.requested_by is distinct from p_person then
    return jsonb_build_object('status', 'introuvable');
  end if;
  select * into v_c from public.budget_bank_connection where id = v_lecture.connection_id for update;

  if p_outcome is null or p_outcome not in ('ok', 'partial', 'unreachable', 'rate_limited', 'lost_access', 'failed')
     or p_requests is null or p_requests not between 0 and 1000 or p_fetches is null or p_fetches not between 0 and 1000
     or p_pages is null or p_pages not between 0 and 1000 or p_with_psu is null then
    update public.budget_bank_read
       set outcome = 'failed', finished_at = p_now, request_count = least(greatest(coalesce(p_requests, 0), 0), 1000),
           fetch_count = least(greatest(coalesce(p_fetches, 0), 0), 1000), pages = least(greatest(coalesce(p_pages, 0), 0), 1000),
           with_psu = coalesce(p_with_psu, false)
     where id = p_read;
    return jsonb_build_object('status', 'parametre_invalide');
  end if;

  if p_outcome in ('ok', 'partial') then
    begin
      v_valides := p_accounts is not null and pg_catalog.jsonb_typeof(p_accounts) = 'array'
        and not exists (
          select 1
            from pg_catalog.jsonb_array_elements(p_accounts) e
           where pg_catalog.jsonb_typeof(e.value) <> 'object'
              or not exists (select 1 from public.budget_bank_account a
                              where a.id = (e.value ->> 'account_id')::uuid and a.connection_id = v_c.id and a.chosen)
              or (v_lecture.account_id is not null and (e.value ->> 'account_id')::uuid <> v_lecture.account_id)
              or pg_catalog.jsonb_typeof(e.value -> 'operations') <> 'array'
              or coalesce(e.value ->> 'pending_count', '0') !~ '^[0-9]{1,6}$'
              or (pg_catalog.jsonb_typeof(e.value -> 'balance') = 'object'
                  and (not exists (select 1 from public.budget_bank_account a
                                    where a.id = (e.value ->> 'account_id')::uuid and a.account_use = 'joint')
                       or coalesce(e.value -> 'balance' ->> 'amount_cents', 'x') !~ '^-?[0-9]{1,15}$'
                       or coalesce(e.value -> 'balance' ->> 'pending_debit_cents', '0') !~ '^[0-9]{1,15}$'
                       or coalesce(e.value -> 'balance' ->> 'balance_kind', 'x') not in ('ITBD', 'CLBD', 'OPBD', 'ITAV', 'CLAV')
                       or (e.value -> 'balance' -> 'pending_charge_ids' is not null
                           and (pg_catalog.jsonb_typeof(e.value -> 'balance' -> 'pending_charge_ids') <> 'array'
                                or exists (
                                  select 1 from pg_catalog.jsonb_array_elements_text(e.value -> 'balance' -> 'pending_charge_ids') x
                                   where x !~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
                                      or not exists (select 1 from public.budget_charge ch
                                                      where ch.id = x::uuid and ch.household_id = v_c.household_id)))))
                  or (e.value -> 'balance' is not null and pg_catalog.jsonb_typeof(e.value -> 'balance') not in ('object', 'null')))
              or exists (
                select 1 from pg_catalog.jsonb_to_recordset(e.value -> 'operations')
                         as o (op_date date, amount_cents bigint, label text, dedupe_key text, undated boolean)
                 where o.op_date is null or o.amount_cents is null or o.label is null or pg_catalog.char_length(o.label) > 140
                    or o.dedupe_key !~ '^[0-9a-f]{64}$')
        );
    exception when others then
      v_valides := false;
    end;
    if not v_valides then
      -- Les requêtes sont parties : la lecture se ferme en échec avec leur compte, elle ne reste pas en cours.
      update public.budget_bank_read
         set outcome = 'failed', finished_at = p_now, request_count = p_requests, fetch_count = p_fetches, pages = p_pages,
             with_psu = p_with_psu
       where id = p_read;
      update public.budget_bank_connection set last_error_at = p_now where id = v_c.id;
      return jsonb_build_object('status', 'parametre_invalide');
    end if;

    -- Le suivi d'un perso part de son premier branchement chez cette banque : un renouvellement ne le fait pas reculer.
    with recursive chaine (id, supersedes_id, created_at) as (
      select c.id, c.supersedes_id, c.created_at from public.budget_bank_connection c where c.id = v_c.id
      union all
      select c.id, c.supersedes_id, c.created_at from public.budget_bank_connection c join chaine on c.id = chaine.supersedes_id
    )
    select min(created_at) into v_depuis from chaine;
    v_suivi_depuis := case v_c.account_use
      when 'joint' then (select p.tracking_from from public.budget_plan p where p.household_id = v_c.household_id)
      else (v_depuis at time zone 'Europe/Paris')::date - ((extract(day from v_depuis at time zone 'Europe/Paris'))::int - 1)
    end;

    with brutes as (
      select (e.value ->> 'account_id')::uuid as account_id, o.*
        from pg_catalog.jsonb_array_elements(p_accounts) e,
             pg_catalog.jsonb_to_recordset(e.value -> 'operations')
               as o (op_date date, amount_cents bigint, label text, dedupe_key text, undated boolean)
    ), ecrites as (
      insert into public.budget_operation
        (household_id, account_id, scope, owner_person_id, op_date, amount_cents, label, dedupe_key, read_id, state, undated)
      select v_c.household_id, b.account_id, case v_c.account_use when 'joint' then 'household' else 'personal' end,
             case v_c.account_use when 'personal' then v_c.granted_by end,
             b.op_date, b.amount_cents, b.label, pg_catalog.decode(b.dedupe_key, 'hex'), p_read,
             case when v_suivi_depuis is null or b.op_date < v_suivi_depuis then 'history' else 'to_tell' end,
             coalesce(b.undated, false)
        from brutes b
      on conflict do nothing
      returning id
    )
    select coalesce(pg_catalog.array_agg(id), '{}') into v_nouvelles from ecrites;

    for v_compte in
      select (e.value ->> 'account_id')::uuid as account_id, e.value -> 'balance' as solde
        from pg_catalog.jsonb_array_elements(p_accounts) e
    loop
      if v_compte.solde is not null and pg_catalog.jsonb_typeof(v_compte.solde) = 'object' then
        insert into public.budget_balance (account_id, balance_cents, pending_debit_cents, pending_charge_ids, balance_kind, read_at)
        values (v_compte.account_id, (v_compte.solde ->> 'amount_cents')::bigint,
                coalesce((v_compte.solde ->> 'pending_debit_cents')::bigint, 0),
                coalesce((select pg_catalog.array_agg(x::uuid) from pg_catalog.jsonb_array_elements_text(v_compte.solde -> 'pending_charge_ids') x), '{}'),
                v_compte.solde ->> 'balance_kind', p_now)
        on conflict (account_id) do update
          set balance_cents = excluded.balance_cents, pending_debit_cents = excluded.pending_debit_cents,
              pending_charge_ids = excluded.pending_charge_ids, balance_kind = excluded.balance_kind, read_at = excluded.read_at;
      end if;
    end loop;
  else
    v_nouvelles := '{}';
  end if;

  update public.budget_bank_read
     set outcome = p_outcome, finished_at = p_now, request_count = p_requests, fetch_count = p_fetches, pages = p_pages,
         with_psu = p_with_psu, new_count = pg_catalog.cardinality(v_nouvelles),
         pending_count = coalesce((select pg_catalog.sum((e.value ->> 'pending_count')::int)::int
                                     from pg_catalog.jsonb_array_elements(case when p_outcome in ('ok', 'partial') then p_accounts else '[]'::jsonb end) e), 0)
   where id = p_read;

  -- Ce que la lecture dit du consentement.
  if p_outcome in ('ok', 'partial') then
    update public.budget_bank_connection
       set last_ok_read_at = p_now, unreachable_since = null, last_error_at = null,
           state = case when state in ('reading', 'unreachable') then 'connected' else state end,
           version = case when state in ('reading', 'unreachable') then version + 1 else version end
     where id = v_c.id;
  elsif p_outcome = 'unreachable' then
    update public.budget_bank_connection
       set last_error_at = p_now, unreachable_since = coalesce(unreachable_since, p_now),
           state = case when state in ('reading', 'connected') then 'unreachable' else state end,
           version = case when state in ('reading', 'connected') then version + 1 else version end
     where id = v_c.id;
  elsif p_outcome = 'rate_limited' then
    update public.budget_bank_connection
       set last_error_at = p_now, background_blocked_until = p_now + interval '6 hours' where id = v_c.id;
  elsif p_outcome = 'lost_access' then
    update public.budget_bank_connection
       set last_error_at = p_now,
           state = case when state in ('reading', 'connected', 'unreachable') then 'expired' else state end,
           version = case when state in ('reading', 'connected', 'unreachable') then version + 1 else version end
     where id = v_c.id;
    delete from public.budget_bank_secret where connection_id = v_c.id;
  else
    update public.budget_bank_connection set last_error_at = p_now where id = v_c.id;
  end if;

  -- Le classement ne perd jamais une lecture.
  if pg_catalog.cardinality(v_nouvelles) > 0 then
    begin
      perform private.budget_apres_une_lecture(v_c.household_id, p_read, v_nouvelles);
    exception when others then
      raise warning 'classement en panne (%)', sqlstate;
    end;
  end if;
  return jsonb_build_object('status', 'ok', 'outcome', p_outcome, 'new_operation_ids', to_jsonb(v_nouvelles));
end $$;

revoke all on function private.budget_cree_la_lecture(uuid, uuid, uuid, uuid, text, boolean, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function
  public.budget_reserve_une_lecture(uuid, uuid, uuid, boolean),
  public.budget_reserve_une_lecture_de_service(uuid, text, timestamptz),
  public.budget_secret_pour_lire(uuid, uuid),
  public.budget_secret_du_service(uuid),
  public.budget_range_une_lecture(uuid, uuid, jsonb, int, int, int, text, timestamptz, boolean)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_reserve_une_lecture(uuid, uuid, uuid, boolean) to authenticated;
grant execute on function public.budget_reserve_une_lecture_de_service(uuid, text, timestamptz) to service_role;
grant execute on function public.budget_secret_pour_lire(uuid, uuid) to popote_api;
grant execute on function public.budget_secret_du_service(uuid) to service_role;
grant execute on function public.budget_range_une_lecture(uuid, uuid, jsonb, int, int, int, text, timestamptz, boolean) to popote_api, service_role;
