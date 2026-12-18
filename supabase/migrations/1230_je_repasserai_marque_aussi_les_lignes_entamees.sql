-- ═══════════════════════════════════════════════════════════════════════════
-- 1230 · « JE REPASSERAI » MARQUE AUSSI « À REPRENDRE » LES LIGNES DÉJÀ PRISES EN PARTIE (vérification finale,
--        verif-monde-cuisine : spec Cuisiner § 9.4 et § 9.5)
--
-- « J'ai fini » › « Je repasserai » (`public.cuisiner_finit_les_courses`, 0700) ne détache pas une ligne prise en
-- partie : sa coche compte encore, elle retient la session et ne reçoit que `resume_later`. « Pas trouvé » ›
-- « Je repasserai » fait de même sur une seule ligne. Mais `private.cuisiner_liste` (0751) ne dit `to_resume` que
-- d'une ligne à acheter : la ligne prise en partie restait `partly`, sans la marque « à reprendre ». Après « 7
-- articles restent à reprendre », la liste n'en marquait que 4 ; « Pas trouvé » › « Je repasserai » sur une ligne
-- entamée ne laissait aucune marque non plus.
-- `public.cuisiner_lit_la_liste` dit désormais `to_resume` d'une ligne `partly` gardée pour plus tard ; `to_buy` y
-- reste ce qui manque. `private.cuisiner_liste` ne change pas : la coche (0771) complète une ligne `partly` de son
-- reste, et « Je repasserai » ne détache jamais une ligne prise en partie.
--
-- NUMÉRO : tranche 1230-1239 (la fonction est réécrite par 1193, au-dessus de la tranche 1130-1139).
-- DROITS : inchangés (`create or replace` les garde).
-- VERROUS : aucun, une lecture.
-- COMPATIBLE avec l'appli en ligne : même forme de réponse ; une ligne entamée gardée pour plus tard se lit
--   `to_resume` (marquée « à reprendre ») au lieu de `partly`, que l'écran traitait déjà comme une ligne à acheter.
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

select pg_temp.reecrit('public.cuisiner_lit_la_liste()', array[
  [$p$    select l.*, s.added_by, s.checked_aisle,
$p$,
   $p$    select l.*, s.added_by, s.checked_aisle, coalesce(s.resume_later, false) as resume_later,
$p$],
  [$p$'state', l.state, 'to_buy'$p$,
   $p$'state', case when l.state = 'partly' and l.resume_later then 'to_resume' else l.state end, 'to_buy'$p$]]);
