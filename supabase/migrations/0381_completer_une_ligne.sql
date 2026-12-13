-- ═══════════════════════════════════════════════════════════════════════════
-- 0381 · COMPLÉTER UNE LIGNE PRISE EN PARTIE, COCHER SANS QUANTITÉ (plan Cuisiner, voie courses ; spec § 9.2)
--
-- `public.cuisiner_coche(ligne, quantité prise, version)` (0374) apprend deux cas que l'écran des courses demande :
--  - une ligne prise en partie (`partly` : le besoin a monté après l'achat) se coche de ce qui manque, tel que la
--    liste le montre, à sa version : la prise devient la somme, unité par unité, et seul ce reste entre au placard,
--    à côté de ce que la ligne y avait mis. Rejoué à l'ancienne version, la ligne a changé (`ligne_changee`) ;
--  - une ligne qui ne dit pas combien acheter (un article ajouté sans quantité) se coche d'une prise vide, `[]` :
--    rien n'entre au placard, on ne sait pas combien. Une prise vide sur une ligne qui demande une quantité :
--    `ligne_changee`, l'écran relit la liste.
-- `private.cuisiner_garde_une_ligne` (0370) accepte donc une prise vide, et une troisième unité : la somme d'une
-- prise en grammes et d'un reste en centilitres puis en pièces.
--
-- Écarts au plan (issue #766) : le plan ne dit ni l'un ni l'autre ; ce sont les défauts les plus simples, révisables.
--
-- VERROUS (A4) : inchangés, ceux de 0374 : les sessions actives du foyer par identifiant, puis la ligne, puis ses
-- `stock_item` par identifiant.
-- COMPATIBLE avec l'appli en ligne : elle n'envoie jamais de prise vide, et sa case d'une ligne prise en partie est
-- désactivée ; la garde ne refuse rien de plus.
-- RETOUR ARRIÈRE : décocher d'abord les lignes cochées sans quantité ou en trois unités (`cuisiner_decoche`), puis
--   remettre les corps de `private.cuisiner_garde_une_ligne` (0370) et de `public.cuisiner_coche` (0374).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.cuisiner_garde_une_ligne() returns trigger
language plpgsql set search_path = '' as $$
begin
  if tg_op = 'INSERT' then
    if new.line_key like 'food:%' and new.food_id is null then
      raise exception 'une ligne d''aliment porte son aliment' using errcode = 'check_violation';
    end if;
    new.version := 1;
  else
    if new.household_id is distinct from old.household_id or new.line_key is distinct from old.line_key then
      raise exception 'le foyer et la clé d''une ligne ne changent pas' using errcode = 'check_violation';
    end if;
    if new.food_id is distinct from old.food_id
       and (new.food_id is not null or exists (select 1 from public.food f where f.id = old.food_id)) then
      raise exception 'l''aliment d''une ligne ne change pas' using errcode = 'check_violation';
    end if;
    new.version := old.version + 1;
  end if;
  if new.taken is null then
    return new;
  end if;
  if jsonb_typeof(new.taken) <> 'array' then
    raise exception 'la quantité prise est un tableau de quantités' using errcode = 'check_violation';
  end if;
  -- Une unité une fois parmi trois : le tableau a au plus trois quantités.
  if exists (select 1 from jsonb_array_elements(new.taken) q (quantity)
              where case when jsonb_typeof(quantity) <> 'object' then true
                         when (select array_agg(k order by k) from jsonb_object_keys(quantity) k)
                              <> array['amount', 'unit'] then true
                         when jsonb_typeof(quantity -> 'amount') <> 'number' then true
                         else (quantity ->> 'amount')::numeric <= 0
                              or coalesce(quantity ->> 'unit', '') not in ('g', 'cl', 'piece')
                    end)
     or (select count(distinct quantity ->> 'unit') from jsonb_array_elements(new.taken) q (quantity))
        < jsonb_array_length(new.taken) then
    raise exception 'une quantité prise est {amount > 0, unit en g, cl ou piece}, une unité une fois'
      using errcode = 'check_violation';
  end if;
  return new;
end $$;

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
  elsif v_line.version <> p_version or (v_taken = '[]' and v_line.to_buy <> '{}') then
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

revoke all on function private.cuisiner_garde_une_ligne(), public.cuisiner_coche(text, jsonb, int)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_coche(text, jsonb, int) to authenticated;
