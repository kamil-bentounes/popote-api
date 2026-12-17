-- ═══════════════════════════════════════════════════════════════════════════
-- 1160 · LE COMPTEUR DES COURSES LAISSE LES COCHES GARDÉES D'UNE SESSION RANGÉE (vérification finale,
--        verif-monde-cuisine : spec Cuisiner § 9.2)
--
-- Une coche que plus rien ne demande reste « prise » un jour : la liste la montre en bas de son rayon.
-- `public.cuisiner_lit_la_liste` (0921, 0982) la comptait pourtant dans `counts` et disait son rayon dans
-- `last_aisle_of_other` : le jour où une session de 40 parts est rangée, la nouvelle session de 4 parts s'ouvrait sur
-- « 17 articles », « 11 / 17 » et « Sam est aux fruits et légumes » avant tout achat. Les compteurs et le rayon de
-- l'autre ne regardent plus que les lignes de cette liste : une ligne qu'une session demande, une ligne détachée
-- (écrite à la main, gardée par « Je repasserai »), ou une coche qu'une session encore ouverte a vue naître (une
-- recette retirée en cours de courses laisse sa coche valable, et comptée).
--
-- NUMÉRO : tranche 1160-1169.
-- DROITS : inchangés (`create or replace` les garde).
-- VERROUS : aucun, une lecture.
-- COMPATIBLE avec l'appli en ligne : même forme de réponse ; `counts` et `last_aisle_of_other` laissent les coches
--   gardées.
-- RETOUR ARRIÈRE : rejouer `public.cuisiner_lit_la_liste` de 0921 (avec son `revoke` et son `grant`), puis le bloc 3
--   de 0982.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Remplace dans le corps de la fonction chaque passage donné, qui doit s'y trouver une seule fois (comme 0982).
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
  [$p$    select l.*, s.added_by, s.checked_aisle
$p$,
   $p$    select l.*, s.added_by, s.checked_aisle,
           jsonb_array_length(l.needs) > 0 or coalesce(s.detached, false)
             or exists (select 1 from public.cook_session c
                         where c.household_id = h.id and c.created_at <= l.checked_at
                           and c.state not in ('stored', 'stopped', 'cancelled')) as listed
$p$],
  [$p$'total', count(*) filter (where l.state <> 'at_home'))
                        from line l)$p$,
   $p$'total', count(*) filter (where l.state <> 'at_home'))
                        from line l
                       where l.listed)$p$],
  [$p$where l.checked_by <> auth.uid()$p$, $p$where l.listed and l.checked_by <> auth.uid()$p$]]);
