-- ═══════════════════════════════════════════════════════════════════════════
-- 1193 · LES COCHES D'UNE SESSION AUX COURSES FINIES NE COMPTENT PLUS DANS LES COURSES SUIVANTES (vérification
--        finale, verif-monde-cuisine : spec Cuisiner § 9.2, rejeu de 1160 avec une session « Prête »)
--
-- 1160 laissait hors de `counts` et de `last_aisle_of_other` les coches gardées d'une session rangée, mais comptait
-- encore une coche dès qu'une session prête, en cuisine ou en pause était née avant elle, et toute ligne qu'une
-- telle session demande alors qu'elle la couvre déjà. Le jour où une session était rangée et une autre « Prête », la
-- nouvelle session s'ouvrait sur « 9 articles », « 4 / 9 » et « Sam est aux fruits et légumes » avant tout achat.
-- Les courses en cours sont celles des sessions au menu ou aux courses ; une coche compte si l'une d'elles l'a vue
-- naître ou la demande. Sans aucune, ce sont celles qui viennent de finir (prêtes, en cuisine) : après « J'ai fini »,
-- la liste dit encore « Tout est pris » et propose le ticket. Une ligne qui reste à acheter compte toujours.
--
-- NUMÉRO : tranche 1190-1199.
-- DROITS : inchangés (`create or replace` les garde).
-- VERROUS : aucun, une lecture.
-- COMPATIBLE avec l'appli en ligne : même forme de réponse ; `counts` et `last_aisle_of_other` laissent aussi les
--   coches d'une session aux courses finies.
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
  [$p$  line as materialized (
$p$,
   $p$  shopping_round as (
    select c.id, c.created_at
      from household h
      join public.cook_session c on c.household_id = h.id
     where c.state in ('menu', 'shopping')
        or (c.state not in ('stored', 'stopped', 'cancelled')
            and not exists (select 1 from public.cook_session o
                             where o.household_id = h.id and o.state in ('menu', 'shopping')))
  ),
  line as materialized (
$p$],
  [$p$           jsonb_array_length(l.needs) > 0 or coalesce(s.detached, false)
             or exists (select 1 from public.cook_session c
                         where c.household_id = h.id and c.created_at <= l.checked_at
                           and c.state not in ('stored', 'stopped', 'cancelled')) as listed
$p$,
   $p$           coalesce(s.detached, false)
             or exists (select 1 from jsonb_array_elements(l.needs) n
                         where (n ->> 'session_id')::uuid <> all(l.covered)
                            or (n ->> 'session_id')::uuid in (select r.id from shopping_round r))
             or exists (select 1 from shopping_round r where r.created_at <= l.checked_at) as listed
$p$]]);
