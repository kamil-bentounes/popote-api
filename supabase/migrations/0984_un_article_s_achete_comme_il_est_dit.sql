-- ═══════════════════════════════════════════════════════════════════════════
-- 0984 · UN ARTICLE S'ACHÈTE COMME IL EST DIT (spec Cuisiner § 9.1 et § 9.3 ; vu à la vérification finale)
--
-- Léa ajoute « Crème fraîche épaisse », 25 cl (un pot de 25 cl) : la ligne gardait 25 cl, mais
-- `private.cuisiner_repartit` (0372) arrondissait le manque des sessions et les lignes détachées ensemble, au pas
-- de 10 cl, 50 g ou une pièce, et la liste disait « 30 cl » chez Léa comme chez Sam (120 g devenaient 150 g).
-- L'arrondi « à une quantité qui s'achète » vaut pour ce qui manque aux recettes (§ 9.1) ; la quantité d'un article
-- ajouté est celle qu'on donne (§ 9.3). Le manque des sessions s'arrondit donc seul, puis la quantité des lignes
-- détachées s'y ajoute telle quelle. Une ligne gardée par « Je repasserai » ou « Garde-les » ne change pas : elle
-- garde ce que la ligne disait, déjà arrondi.
--
-- `private.cuisiner_repartit` change en place, comme `private.cuisiner_liste` en 0875 : un seul passage, qui lève
-- s'il n'est pas reconnu une seule fois.
--
-- NUMÉRO : tranche 0980-0989.
-- DROITS : inchangés (fonction remplacée).
-- VERROUS : aucun.
-- COMPATIBLE avec l'appli en ligne : même signature, mêmes colonnes ; une quantité ajoutée à la main n'est plus
--   arrondie ; 12 cl qui manquent à une recette et 25 cl ajoutés sur la même ligne font 45 cl, et non 40.
-- RETOUR ARRIÈRE : rendre le passage remplacé à son texte d'avant (le même bloc, colonnes inversées).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

do $migration$
declare
  v_fonction constant regprocedure :=
    'private.cuisiner_repartit(jsonb, jsonb, jsonb, jsonb, jsonb, jsonb)'::regprocedure;
  -- Chaque ligne : le passage d'avant, puis celui qui le remplace.
  v_remplacements constant text[][] := array[
    [$p$  missing as (
    select m.key, m.dimension, sum(m.amount) as amount
      from (select key, dimension, amount - served as amount from served
            union all
            select key, dimension, base from counted_extra) m
     group by m.key, m.dimension
  ),
  to_buy as (
    select m.key, jsonb_object_agg(d.unit, ceil(m.amount / (s.factor * step.size)) * step.size) as quantities
      from missing m
      join display d on d.key = m.key and d.dimension = m.dimension
      join scale s on s.key = d.key and s.unit = d.unit
      join (values ('g', 50), ('cl', 10), ('piece', 1)) as step (unit, size) on step.unit = d.unit
     where m.amount > 0
     group by m.key
  ),$p$,
     $p$  -- Ce qui manque aux sessions s'arrondit à ce qui s'achète ; une ligne détachée s'achète comme elle est dite.
  missing as (
    select m.key, m.dimension,
           coalesce(sum(m.amount) filter (where m.rounded), 0) as rounded,
           coalesce(sum(m.amount) filter (where not m.rounded), 0) as said
      from (select key, dimension, amount - served as amount, true as rounded from served
            union all
            select key, dimension, base, false from counted_extra) m
     group by m.key, m.dimension
  ),
  to_buy as (
    select m.key,
           jsonb_object_agg(d.unit, ceil(m.rounded / (s.factor * step.size)) * step.size
                                    + trim_scale(m.said / s.factor)) as quantities
      from missing m
      join display d on d.key = m.key and d.dimension = m.dimension
      join scale s on s.key = d.key and s.unit = d.unit
      join (values ('g', 50), ('cl', 10), ('piece', 1)) as step (unit, size) on step.unit = d.unit
     where m.rounded + m.said > 0
     group by m.key
  ),$p$]
  ];
  v_corps text := pg_get_functiondef(v_fonction);
  v_avant text;
begin
  for i in 1 .. array_length(v_remplacements, 1) loop
    v_avant := v_remplacements[i][1];
    if (length(v_corps) - length(replace(v_corps, v_avant, ''))) / length(v_avant) <> 1 then
      raise exception '% : le passage % n''a pas été reconnu', v_fonction, i;
    end if;
    v_corps := replace(v_corps, v_avant, v_remplacements[i][2]);
  end loop;
  execute v_corps;
end $migration$;
