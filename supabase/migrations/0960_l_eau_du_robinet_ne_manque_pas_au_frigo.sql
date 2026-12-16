-- ═══════════════════════════════════════════════════════════════════════════
-- 0960 · L'EAU DU ROBINET NE MANQUE PAS AU FRIGO (vérification monde-cuisine : « Avec mon frigo »)
--
-- « Soupe de carottes » sans carottes au placard disait « il manque 2 ingrédients » : l'eau du robinet (CIQUAL
-- 18066) comptait comme un manquant, et une recette à deux vrais manques plus de l'eau sortait du filtre. Elle
-- ne s'achète pas : la liste de courses l'écarte déjà (0751, ES-31) ; « Avec mon frigo » l'écarte de même.
--
-- La fonction change en place, passage par passage, comme en 0891 : une passe qui ne reconnaît pas son
-- passage, ou le trouve deux fois, lève.
--
-- NUMÉRO : tranche 0960-0969, après 0940 qui remplace la fonction en entier.
-- VERROUS : aucun (une fonction remplacée) ; ses droits ne changent pas.
-- COMPATIBLE avec l'appli en ligne : la même fonction (mêmes paramètres, mêmes colonnes rendues).
-- RETOUR ARRIÈRE : rejouer `public.cuisiner_recettes` de 0940 (avec ses `revoke` et `grant`).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

do $migration$
declare
  -- Chaque ligne : le passage d'avant, puis celui qui le remplace.
  v_remplacements constant text[][] := array[
    [$p$  v_seasonings jsonb;$p$,
     $p$  v_seasonings jsonb;
  v_tap_water uuid;$p$],
    [$p$    v_seasonings := coalesce($p$,
     $p$    -- Comme la liste de courses (0751) : l'eau du robinet ne s'achète pas, elle ne manque jamais.
    v_tap_water := (select f.id from public.food f where f.source = 'ciqual' and f.source_code = '18066');
    v_seasonings := coalesce($p$],
    [$p$               where i.food_id is not null
$p$,
     $p$               where i.food_id is not null and i.food_id is distinct from v_tap_water
$p$]
  ];
  v_fonction constant regprocedure := 'public.cuisiner_recettes(text, text[], jsonb, integer)'::regprocedure;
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
