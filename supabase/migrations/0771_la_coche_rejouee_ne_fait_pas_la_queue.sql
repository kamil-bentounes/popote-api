-- ═══════════════════════════════════════════════════════════════════════════
-- 0771 · UNE COCHE REJOUÉE NE FAIT PAS LA QUEUE (courses sous charge, C10, popote-api #1295)
--
-- `public.cuisiner_coche` (le corps de 0780) verrouille toutes les sessions ouvertes du foyer, puis la ligne, avant
-- de lire la liste ; la route relit ensuite la liste sous ces verrous. 25 « Pris » de la même ligne passaient donc
-- un par un, chacun tenant le foyer le temps de deux allers-retours vers la base : sur l'essai, plus de 3 s pour le
-- dernier, au-delà des 2 s d'attente du pool (`503 base_indisponible`). Une coche rejouée (la ligne déjà prise de
-- cette quantité) ne fait que lire : elle rend `already_done` de ce qui est validé, sans verrou. Le reste ne change
-- pas : la première coche, une autre quantité et le complément d'une ligne prise en partie prennent les verrous
-- comme avant, et une ligne qui n'est plus sur la liste rend toujours `ligne_changee`.
--
-- DROITS : `authenticated` seul, redit ici.
-- VERROUS : ceux de 0381 pour tout ce qui écrit ; la lecture sans verrou n'écrit rien.
-- COMPATIBLE avec l'appli en ligne : même signature, mêmes statuts, même réponse.
-- RETOUR ARRIÈRE : rejouer `public.cuisiner_coche` de 0780 (`create or replace`, avec son `revoke` et son `grant`).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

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

  -- Une coche rejouée ne fait que lire : elle répond de ce qui est validé, sans prendre les verrous du foyer. La
  -- même décision que plus bas, sur une seule image de la base (`cuisiner_liste` est `stable`).
  if exists (select 1 from public.shopping_line l
              where l.household_id = v_household and l.line_key = p_line and l.taken = v_taken) then
    select * into v_line from private.cuisiner_liste(v_household) l where l.line_key = p_line;
    if found and v_line.taken = v_taken
       and not (v_line.state = 'partly' and v_line.version = p_version and v_taken <> '[]') then
      return jsonb_build_object('status', 'already_done', 'version', v_line.version);
    end if;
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

revoke all on function public.cuisiner_coche(text, jsonb, int)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_coche(text, jsonb, int) to authenticated;
