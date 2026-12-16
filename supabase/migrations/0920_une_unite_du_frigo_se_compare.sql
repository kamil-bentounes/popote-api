-- ═══════════════════════════════════════════════════════════════════════════
-- 0920 · UNE UNITÉ ÉCRITE AU FRIGO SE COMPARE À CELLE DES RECETTES
--        (vérification monde Cuisiner, verif-monde-cuisine : « Œufs 6 pièce » rachetés aux courses ;
--        « Ail 3 gousses » que l'arrêt de la session ne sait pas compter)
--
-- Le Frigo laisse écrire l'unité librement (« pièce », « gousses », « Kg »). La liste ne lisait comme une pièce
-- qu'une unité nulle ou `u`, et le retrait du placard (0870) de même : six œufs « pièce » étaient « tu en as,
-- quantité inconnue », et la liste les faisait racheter. `private.cuisiner_unite_comparable` écrit une unité
-- comme elle se compare : en minuscules, au singulier, une mesure par son symbole (« grammes » : `g`), `u` pour
-- une pièce (« pièce(s) », « unité(s) », « pc », rien) ; l'API compare de même (`domain/rangement.py`,
-- `comparable_unit`).
--  - La table des mesures de la liste (`private.cuisiner_en_unite_de_liste`, 0371) lit l'unité comparable : le
--    placard couvre la liste en pièces comme en grammes. Les unités des recettes y sont déjà comparables.
--  - Le retrait du placard compte une unité nommée comme l'API la compte : un retrait `count` porte l'unité de
--    son compte (`unit`, nulle pour des pièces) et ne prend que des lignes de cette unité (« 3 gousses » d'ail
--    au placard, 2 prises par une recette, il en reste une). Un retrait `mass` ne porte pas d'unité.
--
-- NUMÉRO : tranche 0920-0929 ; après 0870 (le corps du retrait repris).
-- DROITS : les fonctions, à personne (seules les fonctions `security definer` de la liste et du rangement les
--   appellent).
-- VERROUS : inchangés (0412) : les lignes du placard de l'aliment par identifiant, sous ceux de l'appelant.
-- COMPATIBLE avec l'appli en ligne : mêmes signatures publiques ; un retrait sans `unit` compte des pièces, comme
--   avant ; une ligne du placard en « pièce » se lit désormais comme une pièce.
-- RETOUR ARRIÈRE : rejouer `private.cuisiner_en_unite_de_liste` de 0371, `private.cuisiner_par_mesure(text, text)`
--   et `private.cuisiner_debite_le_placard` de 0870 (avec leur `revoke`), puis
--   `drop function private.cuisiner_par_mesure(text, text, text), private.cuisiner_unite_comparable(text);`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function private.cuisiner_unite_comparable(p_unit text)
returns text
language sql immutable set search_path = '' as $$
  with written as (
    select regexp_replace(lower(regexp_replace(coalesce(p_unit, ''), '^\s+|\s+$', '', 'g')), '\.$', '') as unit
  ),
  singular as (
    select case when length(w.unit) > 2 and w.unit ~ '[^ .]s$' then left(w.unit, -1) else w.unit end as unit
      from written w
  )
  select case when s.unit in ('', 'u', 'pièce', 'piece', 'unité', 'unite', 'pc') then 'u'
              else coalesce((select m.symbol
                               from (values ('gr', 'g'), ('gramme', 'g'), ('milligramme', 'mg'), ('kilo', 'kg'),
                                            ('kilogramme', 'kg'), ('millilitre', 'ml'), ('centilitre', 'cl'),
                                            ('décilitre', 'dl'), ('decilitre', 'dl'), ('litre', 'l'))
                                    as m (word, symbol)
                              where m.word = s.unit), s.unit) end
    from singular s
$$;

create or replace function private.cuisiner_en_unite_de_liste(p_amount numeric, p_unit text)
returns table (amount numeric, unit text)
language sql immutable set search_path = '' as $$
  select p_amount * measure.factor, measure.unit
    from (values ('mg', 0.001, 'g'), ('g', 1, 'g'), ('kg', 1000, 'g'),
                 ('ml', 0.1, 'cl'), ('cl', 1, 'cl'), ('dl', 10, 'cl'), ('l', 100, 'cl'),
                 ('u', 1, 'piece')) as measure (label, factor, unit)
   -- Une unité déjà comparable (celles des recettes, presque tout le placard) ne passe pas par l'écriture
   -- comparable : appelée d'ici, à chaque ligne, elle coûte la milliseconde qui ferait sortir la liste de son
   -- temps (p95 sous 100 ms, tests/db/courses-liste.test.ts).
   where measure.label = case when p_unit is null then 'u'
                              when p_unit in ('mg', 'g', 'kg', 'ml', 'cl', 'dl', 'l', 'u') then p_unit
                              else private.cuisiner_unite_comparable(p_unit) end
$$;

-- Ce que vaut une unité d'une ligne du placard dans la mesure d'un retrait : des grammes pour `mass`, une unité
-- du compte pour `count` (`p_count_unit`, nulle pour des pièces) ; nul quand la ligne ne se compte pas ainsi.
create function private.cuisiner_par_mesure(p_measure text, p_count_unit text, p_unit text)
returns numeric
language sql immutable set search_path = '' as $$
  select case p_measure
           when 'mass' then (select m.grams
                               from (values ('mg', 0.001), ('g', 1), ('kg', 1000),
                                            ('ml', 1), ('cl', 10), ('dl', 100), ('l', 1000)) as m (unit, grams)
                              where m.unit = private.cuisiner_unite_comparable(p_unit))
           when 'count' then case when private.cuisiner_unite_comparable(p_unit)
                                       = private.cuisiner_unite_comparable(p_count_unit) then 1 end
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
    select d.kind, d.food_id, d.measure, d.unit, d.remove, d.remaining
      from jsonb_to_recordset(p_debits)
           as d(kind text, food_id uuid, measure text, unit text, remove numeric, remaining numeric)
     order by d.food_id
  loop
    if v_debit.food_id is null or v_debit.measure not in ('mass', 'count')
       or v_debit.measure = 'mass' and v_debit.unit is not null
       or not (v_debit.kind = 'consume' and v_debit.remove >= 0 and v_debit.remaining is null
               or v_debit.kind = 'set_to' and v_debit.remaining >= 0 and v_debit.remove is null) then
      raise exception 'retrait du placard mal formé' using errcode = 'invalid_parameter_value';
    end if;
    perform 1 from public.stock_item s
     where s.household_id = p_household and s.food_id = v_debit.food_id
     order by s.id for update;
    select coalesce(sum(s.quantity * private.cuisiner_par_mesure(v_debit.measure, v_debit.unit, s.unit)), 0)
      into v_held
      from public.stock_item s
     where s.household_id = p_household and s.food_id = v_debit.food_id and s.quantity is not null;
    v_left := case v_debit.kind when 'consume' then least(v_debit.remove, v_held)
                                else greatest(v_held - v_debit.remaining, 0) end;
    if v_left > 0 then
      insert into public.cook_pantry_debit (session_id, food_id, measure, removed)
      values (p_session, v_debit.food_id, v_debit.measure, v_left);
    end if;
    for v_line in
      select s.id, s.quantity, private.cuisiner_par_mesure(v_debit.measure, v_debit.unit, s.unit) as per_unit
        from public.stock_item s
       where s.household_id = p_household and s.food_id = v_debit.food_id and s.quantity is not null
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

drop function private.cuisiner_par_mesure(text, text);

revoke all on function private.cuisiner_unite_comparable(text), private.cuisiner_en_unite_de_liste(numeric, text),
                       private.cuisiner_par_mesure(text, text, text),
                       private.cuisiner_debite_le_placard(uuid, uuid, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
