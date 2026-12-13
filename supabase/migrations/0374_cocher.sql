-- ═══════════════════════════════════════════════════════════════════════════
-- 0374 · COCHER UNE LIGNE DE LA LISTE (plan Cuisiner, voie courses, C3a ; spec § 9.2 ; critères 9, 46)
--
-- `public.cuisiner_coche(ligne, quantité prise, version)` pose un état, ce n'est pas une bascule :
--  - la quantité prise est celle que la personne avait sous les yeux : une ou deux quantités positives d'unités
--    distinctes, bornées (100 kg, 100 l, 1 000 pièces), rangées g, cl, pièce ;
--  - une ligne déjà cochée de la même quantité rend `already_done`, quelle que soit la version : deux téléphones
--    qui cochent ensemble font une coche et une entrée au placard ;
--  - une ligne cochée d'une autre quantité, une version périmée ou une ligne qui n'est plus sur la liste rendent
--    `ligne_changee` : l'écran relit la liste ;
--  - sinon la ligne retient la quantité, qui l'a cochée et quand (une ligne jamais écrite naît en version 1), et
--    l'article entre au placard, une `stock_item` par quantité, au lieu que dit son rayon ; l'entretien et
--    l'hygiène n'y entrent pas. L'entrée d'une coche qui ne compte plus (0372) reste au placard, déliée.
--  - l'état des sessions qui demandent la ligne est recalculé ; celles qui deviennent prêtes sont rendues.
--
-- Écarts au plan (issue #585) : pas de `p_op` (le `PUT` n'a pas de clé d'idempotence, `docs/normes-api.md` ; le
-- rejeu rend `already_done`) ; pas de verrou du foyer : une ligne à créer est un besoin, donc une session active
-- que le premier verrou prend, et la clé primaire refuse la seconde création (`ligne_changee`) ; un surgelé reçoit
-- la date du jour et 90 jours de péremption, comme le cochage de l'ancienne liste (0048).
--
-- VERROUS (A4) : les sessions actives du foyer par identifiant, puis la ligne, puis ses `stock_item` par
-- identifiant ; le recalcul de l'état s'appelle sous le verrou des sessions.
-- COMPATIBLE avec l'appli en ligne : deux fonctions neuves ; l'ancienne appli n'écrit pas `shopping_line`.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_coche(text, jsonb, int), private.cuisiner_quantite_prise(jsonb);`
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- La quantité prise rangée (g, cl, pièce), ou nulle si elle n'en est pas une.
create function private.cuisiner_quantite_prise(p_taken jsonb) returns jsonb
language sql immutable set search_path = '' as $$
  select case
    when jsonb_typeof(p_taken) <> 'array' or jsonb_array_length(p_taken) not between 1 and 2 then null
    when exists (select 1 from jsonb_array_elements(p_taken) q (quantity)
                  where case when jsonb_typeof(quantity) <> 'object' then true
                             when (select array_agg(k order by k) from jsonb_object_keys(quantity) k)
                                  <> array['amount', 'unit'] then true
                             when jsonb_typeof(quantity -> 'amount') <> 'number' then true
                             else not coalesce((quantity ->> 'amount')::numeric > 0
                                               and (quantity ->> 'amount')::numeric <= case quantity ->> 'unit'
                                                     when 'g' then 100000 when 'cl' then 10000 when 'piece' then 1000
                                                   end, false)
                        end)
      then null
    when (select count(distinct q ->> 'unit') from jsonb_array_elements(p_taken) q) < jsonb_array_length(p_taken)
      then null
    else (select jsonb_agg(jsonb_build_object('amount', (q ->> 'amount')::numeric, 'unit', q ->> 'unit')
                           order by array_position(array['g', 'cl', 'piece'], q ->> 'unit'))
            from jsonb_array_elements(p_taken) q)
  end
$$;

create function public.cuisiner_coche(p_line text, p_taken jsonb, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_taken constant jsonb := private.cuisiner_quantite_prise(p_taken);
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
    return case when v_line.taken = v_taken then jsonb_build_object('status', 'already_done', 'version', v_line.version)
                else jsonb_build_object('status', 'ligne_changee') end;
  end if;
  if v_line.version <> p_version then
    return jsonb_build_object('status', 'ligne_changee');
  end if;

  if v_line.version = 0 then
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

revoke all on function private.cuisiner_quantite_prise(jsonb), public.cuisiner_coche(text, jsonb, int)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_coche(text, jsonb, int) to authenticated;
