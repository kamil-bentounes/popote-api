-- ═══════════════════════════════════════════════════════════════════════════
-- 1131 · L'HUILE S'ACHÈTE EN CENTILITRES
--        (vérification finale, verif-monde-cuisine tour 4 : menu de 40 parts, la liste disait « Huile d'olive vierge
--        extra 150 g »)
--
-- Une recette écrit l'huile en cuillères : `private.cuisiner_besoins_par_recette` (0751, passages de 0981) n'en a
-- que les grammes de référence, et la liste la demandait en grammes. Elle s'achète en bouteille, au litre : le
-- placard la range en centilitres et son prix est au litre. Une masse et un volume ne se compensent pas dans
-- `private.cuisiner_repartit` (0372) : la bouteille au placard ne couvrait donc jamais les cuillères de la recette,
-- et l'estimation ne trouvait pas son prix. Le besoin en grammes d'une huile se dit désormais en centilitres, un
-- millilitre pour un gramme, comme au retrait du placard (0870).
-- Une huile : un aliment du sous-groupe « huiles et graisses végétales » dont le nom commence par « Huile », sauf
-- « Huile ou graisse… » et « Huile ou beurre… », qui sont solides et se vendent au poids.
--
-- NUMÉRO : tranche 1130-1139 (au-dessus de 0981, qui retouche la fonction ; règle du superviseur du 16/12 17:10).
-- DROITS : inchangés (`create or replace` garde ceux de 0379 : la fonction à personne).
-- COMPATIBLE avec l'appli en ligne : même signature ; une ligne d'huile passe des grammes aux centilitres. Une
--   huile rangée au placard en grammes avant ce jour ne couvre plus ces besoins : elle se relit à la main.
-- RETOUR ARRIÈRE : rejouer `private.cuisiner_besoins_par_recette` de 0751, puis les passages de 0981 qui la
--   concernent.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

do $migration$
declare
  v_corps text := pg_get_functiondef('private.cuisiner_besoins_par_recette(uuid, jsonb)'::regprocedure);
  v_avant constant text := $p$           quantity.amount, quantity.unit
      from menu m$p$;
  v_apres constant text := $p$           case when liquid.oil then quantity.amount / 10 else quantity.amount end as amount,
           case when liquid.oil then 'cl' else quantity.unit end as unit
      from menu m$p$;
  v_lecture_avant constant text := $p$     ) quantity
$p$;
  v_lecture_apres constant text := $p$     ) quantity
     cross join lateral (
       -- Une huile s'achète en bouteille : ses grammes se disent en centilitres (un millilitre pour un gramme).
       select quantity.unit = 'g'
              and f.ciqual_subgroup = 'huiles et graisses végétales'
              and f.name ~ '^Huile\M' and f.name !~ '^Huile ou (graisse|beurre)\M'
              as oil
     ) liquid
$p$;
begin
  if (length(v_corps) - length(replace(v_corps, v_avant, ''))) / length(v_avant) <> 1
     or (length(v_corps) - length(replace(v_corps, v_lecture_avant, ''))) / length(v_lecture_avant) <> 1 then
    raise exception 'private.cuisiner_besoins_par_recette : un passage n''a pas été reconnu';
  end if;
  execute replace(replace(v_corps, v_avant, v_apres), v_lecture_avant, v_lecture_apres);
end $migration$;
