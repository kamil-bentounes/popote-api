-- ═══════════════════════════════════════════════════════════════════════════
-- 0200 · LA BANQUE : CE QU'IL FAUT POUR LIRE (voie Banque K5c ; décisions D5, D7)
--
-- `budget_secret_pour_lire` et `budget_secret_du_service` (0177) rendent aussi la connexion (le contexte du chiffrement de la session),
-- l'identité du compte en hexadécimal (la clé de dédoublonnage porte l'identité, qui survit à un nouveau branchement, jamais l'identifiant
-- local) et la fin de la dernière lecture COMPLÈTE du compte (`ok`, jamais `partial` : une lecture coupée n'avance pas le jour d'où l'on relit ;
-- une lecture d'un autre compte ne compte pas).
--
-- DROITS : ceux de 0177, un rôle par fonction. COMPATIBLE avec l'appli en ligne : les deux fonctions n'ont aucun appelant avant K5c.
-- RETOUR ARRIÈRE : recréer les deux fonctions avec la définition de 0177.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

drop function public.budget_secret_pour_lire(uuid, uuid);
drop function public.budget_secret_du_service(uuid);

create function public.budget_secret_pour_lire(p_person uuid, p_read uuid)
returns table (
  key_id smallint, session_enc bytea, connection_id uuid, account_id uuid, account_use text, uid_enc bytea, uid_key_id smallint,
  identity_hex text, last_complete_read_at timestamptz
)
language sql stable security definer set search_path = '' as $$
  select s.key_id, s.session_enc, r.connection_id, a.id, a.account_use, a.uid_enc, a.uid_key_id,
         pg_catalog.encode(a.identity_hmac, 'hex'),
         (select max(f.finished_at) from public.budget_bank_read f
           where f.connection_id = r.connection_id and f.outcome = 'ok' and f.id <> r.id
             and (f.account_id is null or f.account_id = a.id))
    from public.budget_bank_read r
    join public.budget_bank_secret s on s.connection_id = r.connection_id
    join public.budget_bank_account a on a.connection_id = r.connection_id and a.chosen
   where r.id = p_read and r.outcome = 'running' and r.requested_by = p_person
     and (r.account_id is null or r.account_id = a.id) $$;

create function public.budget_secret_du_service(p_read uuid)
returns table (
  key_id smallint, session_enc bytea, connection_id uuid, account_id uuid, account_use text, uid_enc bytea, uid_key_id smallint,
  identity_hex text, last_complete_read_at timestamptz
)
language sql stable security definer set search_path = '' as $$
  select s.key_id, s.session_enc, r.connection_id, a.id, a.account_use, a.uid_enc, a.uid_key_id,
         pg_catalog.encode(a.identity_hmac, 'hex'),
         (select max(f.finished_at) from public.budget_bank_read f
           where f.connection_id = r.connection_id and f.outcome = 'ok' and f.id <> r.id
             and (f.account_id is null or f.account_id = a.id))
    from public.budget_bank_read r
    join public.budget_bank_secret s on s.connection_id = r.connection_id
    join public.budget_bank_account a on a.connection_id = r.connection_id and a.chosen
   where r.id = p_read and r.outcome = 'running' and r.requested_by is null
     and (r.account_id is null or r.account_id = a.id) $$;

revoke all on function public.budget_secret_pour_lire(uuid, uuid), public.budget_secret_du_service(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_secret_pour_lire(uuid, uuid) to popote_api;
grant execute on function public.budget_secret_du_service(uuid) to service_role;
