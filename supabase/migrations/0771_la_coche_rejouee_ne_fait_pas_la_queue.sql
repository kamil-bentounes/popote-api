-- ═══════════════════════════════════════════════════════════════════════════
-- 0771 · UNE COCHE REJOUÉE NE FAIT PAS LA QUEUE (courses sous charge, C10, popote-api #1295)
--
-- `public.cuisiner_coche` (0780) verrouille toutes les sessions ouvertes du foyer, puis la ligne, avant de lire la
-- liste ; la route relit ensuite la liste sous ces verrous. 25 « Pris » de la même ligne passaient donc un par un,
-- chacun tenant le foyer le temps de deux allers-retours vers la base : sur l'essai, plus de 3 s pour le dernier,
-- au-delà des 2 s d'attente du pool (`503 base_indisponible`).
--
-- `public.cuisiner_coche_rejouee` rend la réponse d'une coche rejouée (la ligne déjà prise de cette quantité) sans
-- rien verrouiller ni écrire : `already_done` et la version, la même décision que `cuisiner_coche`, lue sur ce qui
-- est validé. Pour tout le reste, rien (`null`) : la route joue alors `cuisiner_coche`, dans la même requête
-- (`coalesce`). Une fonction à part, et non un nouveau corps de `cuisiner_coche` : 0780, qui la redéfinit, passe
-- après 0771 sur une base neuve.
--
-- DROITS : `authenticated` seul.
-- VERROUS : aucun ; la fonction ne fait que lire.
-- COMPATIBLE avec l'appli en ligne : une fonction de plus, que seule la nouvelle route appelle.
-- RETOUR ARRIÈRE : une fois revenue la route qui ne l'appelle pas,
--   `drop function public.cuisiner_coche_rejouee(text, jsonb, int);`
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function public.cuisiner_coche_rejouee(p_line text, p_taken jsonb, p_version int) returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_line record;
  v_taken jsonb;
begin
  if auth.uid() is null or v_household is null or p_line is null or p_taken is null
     or p_version is null or p_version < 0 then
    return null;
  end if;
  v_taken := case when p_taken = '[]' then p_taken else private.cuisiner_quantite_prise(p_taken) end;
  -- Une ligne que personne n'a prise de cette quantité ne se lit pas en entier.
  if v_taken is null or not exists (select 1 from public.shopping_line l
                                     where l.household_id = v_household and l.line_key = p_line
                                       and l.taken = v_taken) then
    return null;
  end if;
  select * into v_line from private.cuisiner_liste(v_household) l where l.line_key = p_line;
  -- Une ligne prise en partie, à sa version, se complète : c'est une écriture, que `cuisiner_coche` fait.
  if not found or v_line.taken is distinct from v_taken
     or (v_line.state = 'partly' and v_line.version = p_version and v_taken <> '[]') then
    return null;
  end if;
  return jsonb_build_object('status', 'already_done', 'version', v_line.version);
end $$;

revoke all on function public.cuisiner_coche_rejouee(text, jsonb, int)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_coche_rejouee(text, jsonb, int) to authenticated;
