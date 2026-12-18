-- ═══════════════════════════════════════════════════════════════════════════
-- 1200 · L'ACHAT À CONFIRMER SUIT SA RECETTE (vérification finale, verif-monde-cuisine : spec Cuisiner § 9.2, § 12.4)
--
-- Une ligne de recette dont l'aliment est à confirmer s'achète sous sa propre clé (`label:a-confirmer--<ligne>`,
-- 0700) : cochée, elle entrait au placard sans aliment ni date, et ni l'arrêt ni le rangement ne la débitaient.
-- « 4 pavés de saumon » cuits et mangés restaient au placard. Désormais :
-- 1. cochée, elle entre au frigo : son aliment est inconnu, et le frais y va sans date comme le reste ;
-- 2. le dressage gèle l'id de chaque ligne (`ingredient_id`), que le rangement relit après coup ;
-- 3. `private.cuisiner_debite_le_placard` reçoit, au lieu d'un `food_id`, l'`ingredient_id` d'une ligne à confirmer,
--    et n'en retire que ce que sa ligne de la liste a fait entrer. Le journal la note sans aliment.
-- Un dressage gelé avant cette migration n'a pas d'`ingredient_id` : ses lignes à confirmer restent hors du placard.
--
-- NUMÉRO : tranche 1200-1209.
-- DROITS : inchangés (`create or replace` les garde ; `private.cuisiner_debite_le_placard` reste fermée).
-- VERROUS : aucun sur les tables ; les fonctions se remplacent.
-- COMPATIBLE avec l'appli en ligne : mêmes signatures ; un débit qui nomme un `food_id` se lit comme avant, et la
--   clé de plus du dressage est ignorée par l'API d'avant.
-- RETOUR ARRIÈRE : rejouer chaque `pg_temp.reecrit` en échangeant ses deux passages, puis redire
--   `private.cuisiner_debite_le_placard` d'après 0920. Les débits déjà notés sans aliment restent au journal.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Remplace dans le corps de la fonction chaque passage donné, qui doit s'y trouver une seule fois (comme 1160).
create or replace function pg_temp.reecrit(p_function regprocedure, p_replacements text[][]) returns void
language plpgsql as $$
declare
  v_body text := pg_get_functiondef(p_function);
  v_pair text[];
begin
  foreach v_pair slice 1 in array p_replacements loop
    if (length(v_body) - length(replace(v_body, v_pair[1], ''))) / length(v_pair[1]) <> 1 then
      raise exception '% : le passage « % » n''a pas été reconnu', p_function, v_pair[1];
    end if;
    v_body := replace(v_body, v_pair[1], v_pair[2]);
  end loop;
  execute v_body;
end $$;

-- ── 1. Cochée, une ligne à confirmer entre au frigo ──────────────────────────
select pg_temp.reecrit('public.cuisiner_coche(text, jsonb, integer)', array[
  [$p$when v_line.aisle in ('produce', 'butcher_fish', 'chilled') then 'frigo'$p$,
   $p$when v_line.aisle in ('produce', 'butcher_fish', 'chilled') or p_line like 'label:a-confirmer--%' then 'frigo'$p$]]);

-- ── 2. Le dressage gèle l'id de chaque ligne ─────────────────────────────────
select pg_temp.reecrit('private.cuisiner_prepare_le_dressage(uuid)', array[
  [$p$'food_id', i.food_id, 'ciqual_subgroup'$p$,
   $p$'ingredient_id', i.id, 'food_id', i.food_id, 'ciqual_subgroup'$p$]]);

-- ── 3. Le débit d'une ligne à confirmer ──────────────────────────────────────
create or replace function private.cuisiner_debite_le_placard(p_household uuid, p_session uuid, p_debits jsonb)
returns void
language plpgsql security definer set search_path = '' as $$
declare
  v_debit record;
  v_items uuid[];
  v_line record;
  v_held numeric;
  v_left numeric;
  v_take numeric;
begin
  if (select count(coalesce(d.food_id, d.ingredient_id)) <> count(distinct coalesce(d.food_id, d.ingredient_id))
        from jsonb_to_recordset(p_debits) as d(food_id uuid, ingredient_id uuid)) then
    raise exception 'un aliment retiré deux fois du placard' using errcode = 'invalid_parameter_value';
  end if;
  for v_debit in
    select d.kind, d.food_id, d.ingredient_id, d.measure, d.unit, d.remove, d.remaining
      from jsonb_to_recordset(p_debits)
           as d(kind text, food_id uuid, ingredient_id uuid, measure text, unit text, remove numeric, remaining numeric)
     order by coalesce(d.food_id, d.ingredient_id)
  loop
    if num_nonnulls(v_debit.food_id, v_debit.ingredient_id) <> 1 or v_debit.measure not in ('mass', 'count')
       or v_debit.measure = 'mass' and v_debit.unit is not null
       or not (v_debit.kind = 'consume' and v_debit.remove >= 0 and v_debit.remaining is null
               or v_debit.kind = 'set_to' and v_debit.remaining >= 0 and v_debit.remove is null) then
      raise exception 'retrait du placard mal formé' using errcode = 'invalid_parameter_value';
    end if;
    -- Une ligne à confirmer n'a pas d'aliment : le placard n'en tient que ce que sa ligne de la liste a fait entrer.
    v_items := array(select s.id from public.stock_item s
                      where s.household_id = p_household
                        and (s.food_id = v_debit.food_id
                             or s.food_id is null
                                and s.shopping_line_id = private.cuisiner_cle_a_confirmer(v_debit.ingredient_id))
                      order by s.id for update);
    select coalesce(sum(s.quantity * private.cuisiner_par_mesure(v_debit.measure, v_debit.unit, s.unit)), 0)
      into v_held
      from public.stock_item s
     where s.id = any(v_items) and s.quantity is not null;
    v_left := case v_debit.kind when 'consume' then least(v_debit.remove, v_held)
                                else greatest(v_held - v_debit.remaining, 0) end;
    if v_left > 0 then
      insert into public.cook_pantry_debit (session_id, food_id, measure, removed)
      values (p_session, v_debit.food_id, v_debit.measure, v_left);
    end if;
    for v_line in
      select s.id, s.quantity, private.cuisiner_par_mesure(v_debit.measure, v_debit.unit, s.unit) as per_unit
        from public.stock_item s
       where s.id = any(v_items) and s.quantity is not null
         and private.cuisiner_par_mesure(v_debit.measure, v_debit.unit, s.unit) is not null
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
