-- ═══════════════════════════════════════════════════════════════════════════
-- 1281 · LES LIGNES À LA MAIN COCHÉES AUX COURSES D'AVANT NE COMPTENT PLUS DANS LES COURSES SUIVANTES (vérification
--        finale, verif-banc T4-11 : spec Cuisiner § 9.2, suite de 1160 et 1193)
--
-- 1160 et 1193 laissaient hors de `counts` et de `last_aisle_of_other` les coches gardées des courses d'avant, mais
-- une ligne détachée (écrite à la main, ou gardée par « Je repasserai ») comptait toujours, même prise. Après des
-- courses avec cinq lignes à la main cochées et une session rangée, la session suivante s'ouvrait sur « 12 articles »,
-- « 5 / 12 » avant tout achat. Une ligne détachée compte tant qu'elle reste à prendre (§ 9.2 : elle reste sur la
-- liste jusqu'à ce qu'on la prenne) ; prise, sa coche compte comme celle d'une recette : quand les courses en cours
-- l'ont vue naître. Sans courses en cours, une coche compte si aucune session n'a commencé ni fini depuis : la liste
-- n'est alors que celle écrite à la main.
--
-- APRÈS 1271 : 1271 faisait déjà taire une ligne détachée cochée avant les courses en cours ; 1281 reprend son passage
--   (une ligne détachée compte tant qu'elle reste à prendre) et y ajoute le cas sans courses en cours.
-- NUMÉRO : tranche 1280-1289.
-- DROITS : inchangés (`create or replace` les garde).
-- VERROUS : aucun, une lecture.
-- COMPATIBLE avec l'appli en ligne : même forme de réponse ; `counts` et `last_aisle_of_other` laissent aussi les
--   lignes à la main prises aux courses d'avant.
-- RETOUR ARRIÈRE : le même appel, passages inversés.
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

select pg_temp.reecrit('public.cuisiner_lit_la_liste()', array[
  [$p$           (coalesce(s.detached, false)
              and (l.checked_at is null or not exists (select 1 from shopping_round)))
             or exists (select 1 from jsonb_array_elements(l.needs) n
$p$,
   $p$           (coalesce(s.detached, false) and l.state <> 'checked')
             or exists (select 1 from jsonb_array_elements(l.needs) n
$p$],
  [$p$             or exists (select 1 from shopping_round r where r.created_at <= l.checked_at) as listed
$p$,
   $p$             or exists (select 1 from shopping_round r where r.created_at <= l.checked_at)
             or (not exists (select 1 from shopping_round)
                 and not exists (select 1 from public.cook_session c
                                  where c.household_id = h.id
                                    and (c.created_at > l.checked_at or c.ended_at > l.checked_at))) as listed
$p$]]);
