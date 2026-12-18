-- ═══════════════════════════════════════════════════════════════════════════
-- 1252 · « IL ME MANQUE UN INGRÉDIENT » NOMME LE REMPLAÇANT ET LE COMPTE COMME LES COURSES (vérification finale,
--        verif-banc T4-31 : spec Cuisiner § 11.2)
--
-- En cuisine, le remplaçant proposé pour un oignon se disait « Oignon, surgelé, cru, 2 ⅓ » : le nom brut de la table
-- CIQUAL, et des pièces en fraction. « Pas trouvé » aux courses dit « Oignon surgelé, 3 » : son nom passe par
-- `private.cuisiner_nom_d_un_aliment`, et une pièce entamée se prend entière. La proposition de
-- `public.cuisiner_signale_un_manque` fait de même ; les grammes et les centilitres restent ceux de la recette, qu'on
-- pèse en cuisine. Le remplacement noté garde la quantité exacte, qui se répartit entre les recettes.
--
-- NUMÉRO : tranche 1250-1259, au-dessus de 1171, la dernière à retoucher la fonction.
-- DROITS : inchangés (`create or replace` les garde).
-- VERROUS : aucun, une fonction.
-- COMPATIBLE avec l'appli en ligne : même forme de réponse.
-- RETOUR ARRIÈRE : le même appel, passages inversés.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Remplace dans le corps de la fonction chaque passage donné, qui doit s'y trouver une seule fois (comme 1221).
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

select pg_temp.reecrit('public.cuisiner_signale_un_manque(uuid, uuid, text, uuid, text, uuid)', array[
  [$p$'food_id', candidate.food_id, 'name', candidate.name,$p$,
   $p$'food_id', candidate.food_id, 'name', private.cuisiner_nom_d_un_aliment(candidate.name),$p$],
  [$p$jsonb_build_object('amount', q.amount, 'unit', q.unit)$p$,
   $p$jsonb_build_object('amount', case when q.unit in ('g', 'cl') then q.amount
                                                                     else ceil(q.amount) end,
                                                          'unit', q.unit)$p$]
]);
