-- ═══════════════════════════════════════════════════════════════════════════
-- 1170 · UN ALIMENT DEVINÉ N'EST PAS UN RESTE (vérification finale, verif-monde-cuisine : spec Cuisiner § 6.2, § 9.1)
--
-- `public.cuisiner_entrees_du_menu` (0982) : « Avec ce qui reste » lisait chaque aliment des lignes de la recette,
-- même deviné sans certitude (« 4 pavés de saumon », à confirmer). La liste ne prend jamais au placard un aliment
-- pas sûr (0700) : le menu promettait le saumon du congélateur, la liste le faisait acheter. Seule une ligne sûre
-- (`private.aliment_sur`) dit un reste ; le rangement ne débite pas non plus une ligne pas sûre.
--
-- NUMÉRO : tranche 1170-1179.
-- DROITS : inchangés (`create or replace` les garde).
-- VERROUS : aucun.
-- COMPATIBLE avec l'appli en ligne : même signature ; moins de « Avec ce qui reste ».
-- RETOUR ARRIÈRE : rejouer le bloc 2 de 0982, qui redit `public.cuisiner_entrees_du_menu` d'après 0723 et 0894.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Remplace dans le corps de la fonction chaque passage donné, qui doit s'y trouver une seule fois. Une base neuve
-- joue toutes les migrations dans la même session : 0982 y a déjà laissé cette fonction temporaire.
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

select pg_temp.reecrit('public.cuisiner_entrees_du_menu(uuid)', array[
  [$p$from (select distinct l.recipe_id, l.food_id from lines l where l.food_id is not null) used$p$,
   $p$from (select distinct l.recipe_id, l.food_id from lines l where l.food_id is not null and not l.doubtful) used$p$]]);
