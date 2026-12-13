-- ═══════════════════════════════════════════════════════════════════════════
-- 0465 · « RANGER » EN UNE PHRASE : LES PRÉNOMS À MASQUER (plan Semaine et Frigo, W18b ; spec S10)
--
-- La phrase part au modèle sans aucun prénom du foyer : le pare-feu de la charge refuse l'appel qui en porte un,
-- et le graphe les remplace par un marqueur (`ia/charge.py`, `Pseudonyms`). Il faut donc les connaître avant de
-- lire la phrase. `public.popote_disponible_pour_moi()` (0464) les rend avec `ok` : `member_names`, les
-- `display_name` des membres du foyer de `auth.uid()` (soi compris), dans l'ordre des noms. Rien d'un autre foyer.
--
-- `create or replace` : même signature, même `security definer` ; les droits sont redits ci-dessous.
--
-- DROITS : `authenticated` seul, comme en 0464.
-- COMPATIBLE avec l'appli en ligne : une clé de plus dans la réponse `ok`, que la route d'avant ignore.
-- RETOUR ARRIÈRE : rejouer la définition de 0464 (la même, sans `member_names`) :
--   create or replace function public.popote_disponible_pour_moi() returns jsonb
--   language plpgsql stable security definer set search_path = '' as $$
--   declare
--     v_household constant uuid := public.current_household();
--     v_available boolean;
--     v_back_at timestamptz;
--   begin
--     if auth.uid() is null or v_household is null then
--       return jsonb_build_object('status', 'aucun_foyer');
--     end if;
--     select d.available, d.back_at into v_available, v_back_at
--       from private.popote_disponible(v_household, public.maintenant()) d;
--     if not v_available then
--       return jsonb_build_object('status', 'popote_au_repos', 'back_at', v_back_at);
--     end if;
--     return jsonb_build_object('status', 'ok', 'household_id', v_household);
--   end $$;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function public.popote_disponible_pour_moi() returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_available boolean;
  v_back_at timestamptz;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  select d.available, d.back_at into v_available, v_back_at
    from private.popote_disponible(v_household, public.maintenant()) d;
  if not v_available then
    return jsonb_build_object('status', 'popote_au_repos', 'back_at', v_back_at);
  end if;
  return jsonb_build_object(
    'status', 'ok',
    'household_id', v_household,
    'member_names', (select jsonb_agg(p.display_name order by p.display_name)
                       from public.user_profile p
                      where p.household_id = v_household));
end $$;

comment on function public.popote_disponible_pour_moi() is
  'Avant de lire une phrase : aucun_foyer, popote_au_repos (back_at), ou ok, le foyer et les prénoms à masquer.';

revoke all on function public.popote_disponible_pour_moi()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.popote_disponible_pour_moi() to authenticated;
