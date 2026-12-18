-- ═══════════════════════════════════════════════════════════════════════════
-- 1272 · CE QU'IL EN FAUT SE DIT COMME LE PLACARD LE COMPTE (vérification finale, verif-banc T4-41 :
--        spec Cuisiner § 9.2)
--
-- « Voir » de « Déjà chez toi » disait « Yaourt nature : il t'en faut 125 g, tu en as 4 » : le besoin gardait les
-- grammes de la recette quand le placard compte des pièces, et les deux nombres ne se comparaient pas. Quand le placard
-- n'en a qu'en pièces et que la pièce de l'aliment a un poids, un besoin pesé se dit en pièces, arrondi au-dessus
-- après la somme (« il t'en faut 1, tu en as 4 »). S'il en a aussi en grammes, le besoin reste en grammes.
--
-- NUMÉRO : tranche 1270-1279.
-- DROITS : inchangés (`create or replace` les garde).
-- VERROUS : aucun, une lecture.
-- COMPATIBLE avec l'appli en ligne : même forme de réponse ; `needed` peut dire des pièces où il disait des grammes.
-- RETOUR ARRIÈRE : le même appel, passages inversés.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Remplace dans le corps de la fonction chaque passage donné, qui doit s'y trouver une seule fois (comme 1230).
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

select pg_temp.reecrit('public.cuisiner_lit_la_liste()', array[
  [$p$         from (select n.need ->> 'unit' as unit, sum((n.need ->> 'amount')::numeric) as amount
                 from jsonb_array_elements(l.needs) n (need)
                where not exists (select 1 from public.cook_need_override o
                                   where o.session_id = (n.need ->> 'session_id')::uuid and o.food_id = l.need_id
                                     and o.mode = 'without')
                group by n.need ->> 'unit') q) needed
$p$,
   $p$         from (select said.unit, sum(said.amount) as amount
                 from jsonb_array_elements(l.needs) n (need)
                cross join lateral (
                  select case when by_piece then 'piece' else n.need ->> 'unit' end as unit,
                         case when by_piece then (n.need ->> 'amount')::numeric / l.piece_grams
                              else (n.need ->> 'amount')::numeric end as amount
                    from (select n.need ->> 'unit' = 'g' and l.piece_grams > 0
                                 and l.at_home ? 'piece' and not l.at_home ? 'g' as by_piece) stocked) said
                where not exists (select 1 from public.cook_need_override o
                                   where o.session_id = (n.need ->> 'session_id')::uuid and o.food_id = l.need_id
                                     and o.mode = 'without')
                group by said.unit) q) needed
$p$]]);
