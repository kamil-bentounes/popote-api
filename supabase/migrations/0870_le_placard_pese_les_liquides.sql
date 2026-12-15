-- ═══════════════════════════════════════════════════════════════════════════
-- 0870 · LE PLACARD PÈSE CE QUE LA LISTE Y RANGE, LIQUIDES COMPRIS
--        (vérification finale, verif-parcours : « Je retire du placard… », lait de coco 40 cl)
--
-- `private.cuisiner_debite_le_placard` (0412) ne retirait une masse que des lignes en `g` ou en `ml`. La liste range
-- pourtant un liquide en centilitres (`cl`, 0374 et 0780) et une personne écrit `kg` ou `l` : ces lignes n'étaient
-- jamais retirées, et l'API les disait « un ingrédient que je ne sais pas compter ». Une masse se retire désormais
-- de toute ligne dans une mesure de la liste (`private.cuisiner_en_unite_de_liste`, 0371 : mg, g, kg, ml, cl, dl,
-- l ; un millilitre pour un gramme), chaque ligne dans sa propre unité : 600 g pris sur 40 cl puis 1 l laissent
-- 0,8 l. `private.cuisiner_par_mesure` dit ce que vaut une unité de ligne dans la mesure du retrait ; l'API compte
-- de même (`domain/rangement.py`, `GRAMS_PER_UNIT`).
--
-- NUMÉRO : tranche 0870-0879 ; après 0412 (le corps repris).
-- DROITS : les deux fonctions, à personne (seule `public.cuisiner_range_la_session` les appelle).
-- VERROUS : inchangés (0412) : les lignes du placard de l'aliment par identifiant, sous ceux de l'appelant.
-- COMPATIBLE avec l'appli en ligne : même signature ; une masse retire aussi des lignes en mg, kg, cl, dl et l.
-- RETOUR ARRIÈRE : rejouer `private.cuisiner_debite_le_placard` de 0412 (`create or replace`, avec son `revoke`),
--   puis `drop function private.cuisiner_par_mesure(text, text);`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Ce que vaut une unité d'une ligne du placard dans la mesure d'un retrait : des grammes pour `mass`, une pièce pour
-- `count` ; nul quand la ligne ne se compte pas dans cette mesure (« pot », « boîte », ou l'autre mesure).
create function private.cuisiner_par_mesure(p_measure text, p_unit text)
returns numeric
language sql immutable set search_path = '' as $$
  select case p_measure
           when 'mass' then (select m.grams
                               from (values ('mg', 0.001), ('g', 1), ('kg', 1000),
                                            ('ml', 1), ('cl', 10), ('dl', 100), ('l', 1000)) as m (unit, grams)
                              where m.unit = p_unit)
           when 'count' then case when p_unit is null or p_unit = 'u' then 1 end
         end
$$;

create or replace function private.cuisiner_debite_le_placard(p_household uuid, p_session uuid, p_debits jsonb)
returns void
language plpgsql security definer set search_path = '' as $$
declare
  v_debit record;
  v_line record;
  v_held numeric;
  v_left numeric;
  v_take numeric;
begin
  if (select count(*) <> count(distinct d.food_id) from jsonb_to_recordset(p_debits) as d(food_id uuid)) then
    raise exception 'un aliment retiré deux fois du placard' using errcode = 'invalid_parameter_value';
  end if;
  for v_debit in
    select d.kind, d.food_id, d.measure, d.remove, d.remaining
      from jsonb_to_recordset(p_debits) as d(kind text, food_id uuid, measure text, remove numeric, remaining numeric)
     order by d.food_id
  loop
    if v_debit.food_id is null or v_debit.measure not in ('mass', 'count')
       or not (v_debit.kind = 'consume' and v_debit.remove >= 0 and v_debit.remaining is null
               or v_debit.kind = 'set_to' and v_debit.remaining >= 0 and v_debit.remove is null) then
      raise exception 'retrait du placard mal formé' using errcode = 'invalid_parameter_value';
    end if;
    perform 1 from public.stock_item s
     where s.household_id = p_household and s.food_id = v_debit.food_id
     order by s.id for update;
    select coalesce(sum(s.quantity * private.cuisiner_par_mesure(v_debit.measure, s.unit)), 0) into v_held
      from public.stock_item s
     where s.household_id = p_household and s.food_id = v_debit.food_id and s.quantity is not null;
    v_left := case v_debit.kind when 'consume' then least(v_debit.remove, v_held)
                                else greatest(v_held - v_debit.remaining, 0) end;
    if v_left > 0 then
      insert into public.cook_pantry_debit (session_id, food_id, measure, removed)
      values (p_session, v_debit.food_id, v_debit.measure, v_left);
    end if;
    for v_line in
      select s.id, s.quantity, private.cuisiner_par_mesure(v_debit.measure, s.unit) as per_unit
        from public.stock_item s
       where s.household_id = p_household and s.food_id = v_debit.food_id and s.quantity is not null
         and private.cuisiner_par_mesure(v_debit.measure, s.unit) is not null
       order by s.created_at, s.id
    loop
      exit when v_left <= 0;
      v_take := least(v_line.quantity * v_line.per_unit, v_left);
      if v_take = v_line.quantity * v_line.per_unit then
        delete from public.stock_item s where s.id = v_line.id;
      else
        update public.stock_item s set quantity = s.quantity - v_take / v_line.per_unit where s.id = v_line.id;
      end if;
      v_left := v_left - v_take;
    end loop;
  end loop;
end $$;

revoke all on function private.cuisiner_par_mesure(text, text), private.cuisiner_debite_le_placard(uuid, uuid, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
