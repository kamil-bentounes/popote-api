-- ═══════════════════════════════════════════════════════════════════════════
-- 0525 · LA DÉMONSTRATION DES NOTIFICATIONS DU BUDGET (Budget cœur C14 : « le faux déclencheur de l'essai »)
--
-- Les neuf notifications du Budget naissent d'un état réel (le 29, le 6, un accord à donner…) et leur condition est relue juste avant
-- l'envoi (0297) : le propriétaire ne peut pas les recevoir toutes sur son téléphone sans jouer des mois de budget. La route
-- `POST /internal/push/budget-demonstration`, absente en production, les lui envoie d'un coup, chacune avec son vrai texte et son écran.
--
-- `prend_la_demonstration_budget` écrit les lignes DÉJÀ PRISES (`sending`, premier essai, deux minutes) : la passe ne les prend pas et ne
-- relit aucune condition. Une ligne que la route n'a pas classée (processus tué) est reprise par `prend_les_pushs` une fois sa prise passée ;
-- la passe relit alors sa condition, fausse : écartée, jamais envoyée. Rejouée avec la même clé de démonstration, la fonction ne rend rien
-- (clé de dédoublonnage) : la route interne reste idempotente. Les types sont ceux du registre (`budget_*`) : un type de plus, une ligne de plus.
--
-- DROITS : `execute` à `popote_api` seul, comme `prend_les_pushs` (0191), l'autre fonction qui rend une adresse.
-- COMPATIBLE avec l'appli en ligne : une fonction neuve, que rien n'appelle avant le code.
-- RETOUR ARRIÈRE : drop function public.prend_la_demonstration_budget(uuid, uuid);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

create function public.prend_la_demonstration_budget(p_person uuid, p_demonstration uuid)
returns table (id uuid, kind text, subscription_id uuid, endpoint text, p256dh text, auth text, ttl_restant_s integer)
language plpgsql volatile security definer set search_path = '' as $$
begin
  if p_person is null or p_demonstration is null then
    raise exception 'personne ou démonstration absente' using errcode = 'invalid_parameter_value';
  end if;
  -- `for key share` : une fermeture de session simultanée attend, comme pour `met_en_file_push` (0190).
  return query
  with prises as (
    insert into public.push_outbox as o (subscription_id, person_id, kind, dedupe_key, state, attempts, claimed_until, deadline_at)
    select ps.id, p_person, r.kind, 'demonstration:' || p_demonstration::text, 'sending', 1,
           pg_catalog.now() + interval '2 minutes', pg_catalog.now() + interval '1 hour'
      from public.push_subscription ps
      join public.login_session s on s.id = ps.session_id
      cross join private.push_registre_sql r
     where ps.person_id = p_person and pg_catalog.starts_with(r.kind, 'budget_')
       and s.revoked_at is null and s.expires_at > pg_catalog.now() and s.absolute_expires_at > pg_catalog.now()
       for key share of ps
    on conflict do nothing
    returning o.id, o.kind, o.subscription_id, o.deadline_at
  )
  select p.id, p.kind, p.subscription_id, ps.endpoint, ps.p256dh, ps.auth,
         greatest(1, pg_catalog.ceil(extract(epoch from (p.deadline_at - pg_catalog.now())))::integer)
    from prises p join public.push_subscription ps on ps.id = p.subscription_id;
end $$;
revoke all on function public.prend_la_demonstration_budget(uuid, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.prend_la_demonstration_budget(uuid, uuid) to popote_api;
