-- ═══════════════════════════════════════════════════════════════════════════
-- 0267 · LES QUOTAS DU MOIS DE CUISINER (plan Cuisiner, voie recettes, R7 ; spec § 4.7, § 8.6, K-C10)
--
-- Lire une recette, en inventer une, lire un ticket : chaque foyer en a un nombre par mois de Paris
-- (`public.cook_quota`, 0261). Deux fonctions `security definer`, réservées à `popote_api` (l'API les appelle hors de
-- toute transaction d'une personne, avant et après l'appel au modèle) :
--  - `private.cuisiner_prend_un_quota` compte un usage s'il en reste sous le plafond, en une seule écriture : deux
--    lectures simultanées ne passent jamais toutes les deux le dernier (le verrou de la ligne les ordonne). Le
--    plafond vient de l'API (sa configuration), jamais d'ici.
--  - `private.cuisiner_rend_un_quota` rend un usage : un échec du modèle ne consomme pas le quota (spec § 8.6).
-- Le foyer vient de la session, jamais de la requête : ces fonctions ne sont exécutables par aucun rôle de
-- l'appli connecté au nom d'une personne.
--
-- COMPATIBLE avec l'appli en ligne : deux fonctions neuves que rien n'appelle encore.
-- RETOUR ARRIÈRE : `drop function private.cuisiner_prend_un_quota(uuid, text, integer, date),
-- private.cuisiner_rend_un_quota(uuid, text, date);`
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function private.cuisiner_prend_un_quota(p_household uuid, p_kind text, p_limit integer, p_month date)
returns table (ok boolean, used integer)
language plpgsql volatile security definer set search_path = '' as $$
begin
  if p_household is null or p_kind is null or p_limit is null or p_limit < 0 or p_month is null then
    raise exception 'cuisiner_prend_un_quota : paramètre invalide' using errcode = '22023';
  end if;
  insert into public.cook_quota (household_id, month, kind) values (p_household, p_month, p_kind)
  on conflict do nothing;
  -- Le compte et le contrôle du plafond dans la même écriture : lire puis écrire laisserait passer deux lectures
  -- sur le dernier usage.
  return query
    with taken as (
      update public.cook_quota q set used = q.used + 1
       where q.household_id = p_household and q.month = p_month and q.kind = p_kind and q.used < p_limit
      returning q.used
    )
    select true, taken.used from taken
    union all
    select false, q.used from public.cook_quota q
     where q.household_id = p_household and q.month = p_month and q.kind = p_kind
       and not exists (select from taken);
end $$;

create function private.cuisiner_rend_un_quota(p_household uuid, p_kind text, p_month date)
returns void
language sql volatile security definer set search_path = '' as $$
  update public.cook_quota set used = greatest(used - 1, 0)
   where household_id = p_household and month = p_month and kind = p_kind;
$$;

revoke all on function private.cuisiner_prend_un_quota(uuid, text, integer, date),
  private.cuisiner_rend_un_quota(uuid, text, date)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function private.cuisiner_prend_un_quota(uuid, text, integer, date),
  private.cuisiner_rend_un_quota(uuid, text, date) to popote_api;
