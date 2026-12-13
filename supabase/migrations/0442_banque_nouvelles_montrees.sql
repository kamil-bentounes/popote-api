-- ═══════════════════════════════════════════════════════════════════════════
-- 0442 · LA BANQUE : « N NOUVELLES » NE COMPTE QUE CE QUI SE MONTRE (suite de la preuve K9, #850)
--
-- `budget_range_une_lecture` (0177) comptait dans `budget_bank_read.new_count` toutes les opérations insérées, l'historique d'avant le
-- suivi compris (`history` : jamais montré, il ne sert qu'à tirer des règles, et le classement l'efface aussitôt sur le joint). Une
-- première lecture annonçait ainsi « 20 nouvelles » quand la liste n'en montrait que 9. Le compte ne retient plus que les opérations
-- `to_tell` ; la réponse le rend en `new_count`. `new_operation_ids` ne change pas : le classement (`private.budget_apres_une_lecture`)
-- reçoit toujours toutes les opérations insérées. Seul ce corps change, la signature et la réponse gardent leur forme.
--
-- DROITS : redits ci-dessous, les mêmes qu'en 0177 (`popote_api` et `service_role`, personne d'autre).
-- COMPATIBLE avec l'appli en ligne : même signature, une clé de plus dans la réponse ; l'API d'avant compte encore la longueur de
-- `new_operation_ids`, celle d'après lit `new_count`.
-- RETOUR ARRIÈRE : `create or replace` de la fonction avec son corps de 0177 (les lignes 204 à 382, `create function` devenu
-- `create or replace function`) ; les `new_count` écrits entre-temps restent justes.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Ranger une lecture, tout ou rien. `p_accounts` : `[{account_id, operations: [{op_date, amount_cents, label, dedupe_key (hex),
-- undated}], balance: {balance_kind, amount_cents, pending_debit_cents, pending_charge_ids} | null, pending_count}]`.
-- `p_person` : celui qui a réservé (nul pour le service). Rend les identifiants des nouvelles opérations (le classement les reçoit
-- toutes) et `new_count`, celles qui se montrent : l'historique d'avant le suivi n'en est pas.
create or replace function public.budget_range_une_lecture(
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
  v_montrees int := 0;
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
      returning id, state
    )
    select coalesce(pg_catalog.array_agg(id), '{}'), pg_catalog.count(*) filter (where state <> 'history')
      into v_nouvelles, v_montrees
      from ecrites;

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
         with_psu = p_with_psu, new_count = v_montrees,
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
  return jsonb_build_object('status', 'ok', 'outcome', p_outcome, 'new_operation_ids', to_jsonb(v_nouvelles),
                            'new_count', v_montrees);
end $$;

revoke all on function public.budget_range_une_lecture(uuid, uuid, jsonb, int, int, int, text, timestamptz, boolean)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_range_une_lecture(uuid, uuid, jsonb, int, int, int, text, timestamptz, boolean)
  to popote_api, service_role;
