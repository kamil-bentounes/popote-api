-- ═══════════════════════════════════════════════════════════════════════════
-- 1221 · UN POT DE YAOURT SE COMPTE COMME UN YAOURT, ET LE YAOURT S'APPELLE « YAOURT NATURE » (vérification
--        finale, verif-monde-cuisine : spec Cuisiner § 9.2)
--
-- « 2 pots (125 g) de yaourt » contre « Yaourt nature, 4 pièces » au frigo donnaient « 1 pot · tu en as, quantité
-- inconnue », à acheter : le pot était un contenant sans poids, qui ne se compare qu'à lui-même, alors que la pièce de
-- cet aliment est justement pesée « pot de yaourt » (125 g). Quand le poids retenu pour la pièce d'un aliment porte le
-- nom d'un contenant, ce contenant est sa pièce : dans les besoins et au placard, il se compte en pièces. Les besoins
-- rendus à l'écran gardent l'unité de la recette ; une ligne ajoutée à la main garde l'unité dite.
-- La ligne s'appelait « Yaourt ou spécialité laitière nature » : « ou spécialité laitière (type yaourt) » et « ou
-- assimilé » disent « ou un équivalent », le nom courant les laisse (« Yaourt nature », « Beurre allégé »).
--
-- NUMÉRO : tranche 1220-1229.
-- DROITS : inchangés (`create or replace` les garde).
-- VERROUS : aucun, des lectures.
-- COMPATIBLE avec l'appli en ligne : même forme de réponse ; un tel aliment se compte en pièces (`piece`).
-- RETOUR ARRIÈRE : le même appel, passages inversés.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Remplace dans le corps de la fonction chaque passage donné, qui doit s'y trouver une seule fois (comme 1193).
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

select pg_temp.reecrit('private.cuisiner_liste(uuid)', array[
  [$p$  weight as (
    select f.food_id,
           coalesce((select h.grams from public.household_unit_weight h
                      where h.household_id = p_household and h.food_id = f.food_id and h.actif
                      order by h.observations desc, h.unit_label limit 1),
                    (select w.grams from public.unit_weight w
                      where w.food_id = f.food_id order by w.confidence desc, w.label limit 1)) as grams
      from food f
  ),
$p$,
   $p$  -- Le poids de la pièce, et le contenant qu'est cette pièce quand son poids en porte le nom (« pot de yaourt »).
  weight as (
    select f.food_id, coalesce(h.grams, w.grams) as grams,
           (select m.unit
              from private.cuisiner_en_unite_de_liste(1, split_part(case when h.grams is not null then h.unit_label
                                                                         else w.label end, ' ', 1)) m
             where m.unit = any(private.cuisiner_contenants())) as container
      from food f
      left join lateral (select h.grams, h.unit_label from public.household_unit_weight h
                          where h.household_id = p_household and h.food_id = f.food_id and h.actif
                          order by h.observations desc, h.unit_label limit 1) h on true
      left join lateral (select w.grams, w.label from public.unit_weight w
                          where w.food_id = f.food_id order by w.confidence desc, w.label limit 1) w on true
  ),
$p$],
  [$p$                                                           'amount', n.amount, 'unit', n.unit)), '[]')
                from need n),
$p$,
   $p$                                                           'amount', n.amount,
                                                           'unit', case when n.unit = w.container then 'piece'
                                                                        else n.unit end)), '[]')
                from need n
                left join weight w on w.food_id = n.food_id),
$p$],
  [$p$                                                           'amount', m.amount, 'unit', m.unit)), '[]')
                from public.stock_item i
                left join lateral private.cuisiner_en_unite_de_liste(i.quantity, i.unit) m on true
$p$,
   $p$                                                           'amount', m.amount,
                                                           'unit', case when m.unit = w.container then 'piece'
                                                                        else m.unit end)), '[]')
                from public.stock_item i
                left join lateral private.cuisiner_en_unite_de_liste(i.quantity, i.unit) m on true
                left join weight w on w.food_id = i.food_id
$p$]]);

select pg_temp.reecrit('private.cuisiner_nom_d_un_aliment(text)', array[
  [$p$    select regexp_replace(
             btrim(split_part(u.name, ', ', 1)),
$p$,
   $p$    select regexp_replace(regexp_replace(
             btrim(split_part(u.name, ', ', 1)),
$p$],
  [$p$             '|\s+à\s+(moins de\s+)?[0-9]+\s*%\s*(de\s+)?cacao(\s+minimum)?$',
             '') as name
$p$,
   $p$             '|\s+à\s+(moins de\s+)?[0-9]+\s*%\s*(de\s+)?cacao(\s+minimum)?$',
             ''),
             '\s+ou\s+(spécialité laitière(\s+type yaourt)?|assimilé)\M', '') as name
$p$]]);
