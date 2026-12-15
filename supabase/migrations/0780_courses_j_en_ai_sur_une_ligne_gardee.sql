-- ═══════════════════════════════════════════════════════════════════════════
-- 0780 · « NON, J'EN AI » SUR UNE LIGNE À REPRENDRE, ET PAS DE COCHE SUR CE QUI EST DÉJÀ CHEZ SOI (défauts du second
-- passage de test, popote-api #1255)
--
-- 1. `public.cuisiner_en_ai` (le corps de 0700) : « J'ai fini » en gardant les articles pour plus tard (`keep_them`,
--    0380) compte la session comme servie (`cook_need_override.mode = 'kept'`) et laisse sur la liste un reste
--    détaché, à reprendre. « Non, j'en ai » sur cette ligne ne trouvait donc plus de session ouverte et rendait
--    `pas_une_recette`, alors que la question « Je les enlève du menu ? » venait de nommer la recette. Les sessions qui
--    ont gardé la ligne pour plus tard passent maintenant à « je l'ai » avec les sessions ouvertes, et le reste gardé
--    quitte la liste (une ligne habituelle garde son reste : elle s'achète à chaque fois). La ligne change, sa version
--    monte : l'écran qui tenait l'ancienne le voit. La ligne se verrouille comme dans les autres gestes.
-- 2. `public.cuisiner_coche` (le corps de 0381) : une ligne que la liste dit déjà chez soi (`at_home`, par « Non,
--    j'en ai » ou par le placard) ne se coche plus : `ligne_changee`, comme une version périmée. Une coche lancée avec
--    la version lue avant « Non, j'en ai » (qui ne fait pas monter la version d'une ligne sans rangée) faisait entrer
--    l'article au placard une seconde fois.
--
-- DROITS : `authenticated` seul, redit ici pour les deux fonctions.
-- VERROUS : ceux de 0381 pour la coche ; « Non, j'en ai » prend en plus la ligne après les sessions, dans le même
-- ordre que la coche et « Pas trouvé ».
-- COMPATIBLE avec l'appli en ligne : mêmes signatures, mêmes statuts ; l'écran ne propose pas de cocher une ligne
-- déjà chez soi, et lit déjà `version` dans la réponse de « Non, j'en ai ».
-- RETOUR ARRIÈRE : rejouer `public.cuisiner_en_ai` de 0700 et `public.cuisiner_coche` de 0381 (`create or replace`,
--   avec leurs `revoke` et `grant`). Une ligne gardée pour plus tard puis dite « j'en ai » reste chez soi.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── 1. « Non, j'en ai » ─────────────────────────────────────────────────────
create or replace function public.cuisiner_en_ai(p_line text, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_line record;
  v_open uuid[];
  v_waiting uuid[];
  v_session uuid;
  v_version int;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_line is null or p_version is null or p_version < 0 then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;

  perform 1 from public.cook_session s
   where s.household_id = v_household and s.state in ('menu', 'shopping', 'ready', 'cooking', 'paused', 'to_store')
   order by s.id
     for update;
  perform 1 from public.shopping_line l where l.household_id = v_household and l.line_key = p_line for update;

  select * into v_line from private.cuisiner_liste(v_household) l where l.line_key = p_line;
  if found and v_line.state = 'at_home' then
    return jsonb_build_object('status', 'already_done', 'version', v_line.version);
  end if;
  if not found or v_line.state not in ('to_buy', 'to_resume', 'partly') or v_line.version <> p_version then
    return jsonb_build_object('status', 'ligne_changee');
  end if;
  v_open := array((select s from unnest(v_line.sessions) s except select c from unnest(v_line.covered) c)
                  union
                  select o.session_id from public.cook_need_override o
                   where o.session_id = any(v_line.sessions) and o.food_id = v_line.need_id and o.mode = 'kept');
  if cardinality(v_open) = 0 then
    return jsonb_build_object('status', 'pas_une_recette');
  end if;

  v_waiting := array(select s.id from public.cook_session s where s.id = any(v_open) and s.state <> 'ready');
  insert into public.cook_need_override (session_id, food_id, mode)
  select s, v_line.need_id, 'have' from unnest(v_open) s
  on conflict (session_id, food_id) do update set mode = 'have';
  update public.shopping_line l
     set resume_later = false, detached = l.recurring,
         detached_amount = case when l.recurring then l.detached_amount end,
         detached_unit = case when l.recurring then l.detached_unit end
   where l.household_id = v_household and l.line_key = p_line and l.resume_later
  returning l.version into v_version;
  foreach v_session in array v_open loop
    perform private.cuisiner_recalcule_l_etat(v_session);
  end loop;
  return jsonb_build_object('status', 'ok', 'version', coalesce(v_version, v_line.version),
    'ready', to_jsonb(array(select s.id from public.cook_session s
                             where s.id = any(v_waiting) and s.state = 'ready' order by s.id)));
end $$;

-- ── 2. La coche ─────────────────────────────────────────────────────────────
create or replace function public.cuisiner_coche(p_line text, p_taken jsonb, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_taken constant jsonb := case when p_taken = '[]' then p_taken else private.cuisiner_quantite_prise(p_taken) end;
  v_now constant timestamptz := public.maintenant();
  v_line record;
  v_version int;
  v_location text;
  v_waiting uuid[];
  v_session uuid;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_line is null or v_taken is null or p_version is null or p_version < 0 then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;

  perform 1 from public.cook_session s
   where s.household_id = v_household and s.state in ('menu', 'shopping', 'ready', 'cooking', 'paused', 'to_store')
   order by s.id
     for update;
  perform 1 from public.shopping_line l where l.household_id = v_household and l.line_key = p_line for update;

  select * into v_line from private.cuisiner_liste(v_household) l where l.line_key = p_line;
  if not found then
    return jsonb_build_object('status', 'ligne_changee');
  end if;
  if v_line.taken is not null then
    -- Le reste d'une ligne prise en partie se lit à sa version : la même quantité peut avoir été prise avant.
    if v_line.state = 'partly' and v_line.version = p_version and v_taken <> '[]' then
      update public.shopping_line l
         set taken = (select jsonb_agg(jsonb_build_object('amount', t.amount, 'unit', t.unit)
                                       order by array_position(array['g', 'cl', 'piece'], t.unit))
                        from (select q ->> 'unit' as unit, sum((q ->> 'amount')::numeric) as amount
                                from jsonb_array_elements(v_line.taken || v_taken) q
                               group by q ->> 'unit') t),
             checked_by = auth.uid(), checked_at = v_now
       where l.household_id = v_household and l.line_key = p_line
      returning l.version into v_version;
    else
      return case when v_line.taken = v_taken
                  then jsonb_build_object('status', 'already_done', 'version', v_line.version)
                  else jsonb_build_object('status', 'ligne_changee') end;
    end if;
  elsif v_line.version <> p_version or v_line.state not in ('to_buy', 'to_resume')
        or (v_taken = '[]' and v_line.to_buy <> '{}') then
    return jsonb_build_object('status', 'ligne_changee');
  elsif v_line.version = 0 then
    -- Une ligne retirée (C4) se lit en version 0 sans être neuve : la clé primaire refuse de la recréer.
    insert into public.shopping_line (household_id, line_key, food_id, label, taken, checked_by, checked_at)
    values (v_household, p_line, v_line.food_id, left(v_line.label, 80), v_taken, auth.uid(), v_now)
    on conflict (household_id, line_key) do nothing
    returning version into v_version;
    if v_version is null then
      return jsonb_build_object('status', 'ligne_changee');
    end if;
  else
    update public.shopping_line l set taken = v_taken, checked_by = auth.uid(), checked_at = v_now
     where l.household_id = v_household and l.line_key = p_line
    returning l.version into v_version;
    perform 1 from public.stock_item i
     where i.household_id = v_household and i.shopping_line_id = p_line
     order by i.id
       for update;
    update public.stock_item i set shopping_line_id = null
     where i.household_id = v_household and i.shopping_line_id = p_line;
  end if;

  if coalesce(v_line.aisle, 'other') not in ('cleaning', 'hygiene') then
    v_location := case when v_line.aisle = 'frozen' then 'congelateur'
                       when v_line.aisle in ('produce', 'butcher_fish', 'chilled') then 'frigo'
                       else 'placard' end;
    insert into public.stock_item (household_id, label, food_id, quantity, unit, location, source, shopping_line_id,
                                   frozen_at, expires_at)
    select v_household, v_line.label, v_line.food_id, (q ->> 'amount')::numeric,
           case q ->> 'unit' when 'piece' then 'u' else q ->> 'unit' end, v_location, 'courses', p_line,
           case when v_location = 'congelateur' then v_now end,
           case when v_location = 'congelateur' then v_now + interval '90 days' end
      from jsonb_array_elements(v_taken) q;
  end if;

  v_waiting := array(select s.id from public.cook_session s where s.id = any(v_line.sessions) and s.state <> 'ready');
  foreach v_session in array v_line.sessions loop
    perform private.cuisiner_recalcule_l_etat(v_session);
  end loop;
  return jsonb_build_object('status', 'ok', 'version', v_version,
    'ready', to_jsonb(array(select s.id from public.cook_session s
                             where s.id = any(v_waiting) and s.state = 'ready' order by s.id)));
end $$;

revoke all on function public.cuisiner_en_ai(text, int), public.cuisiner_coche(text, jsonb, int)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_en_ai(text, int), public.cuisiner_coche(text, jsonb, int) to authenticated;
