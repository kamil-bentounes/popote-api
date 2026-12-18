-- ═══════════════════════════════════════════════════════════════════════════
-- 1250 · LA CARTE D'AVANCE DIT QUAND, MÊME APRÈS LE « FAIT » DU CUISINIER (vérification finale, verif-banc T4-32 :
--        spec Cuisiner § 19, « "Fait" montre la suivante de la liste »)
--
-- Sans réseau, « Couper le feu » venait dès le « Fait » de « Faire revenir les oignons », sans « Pas avant » : le chili
-- mijote seul 20 minutes à partir de ce « Fait ». 1194 ne date pas une étape qui part d'une carte du cuisinier, pour
-- que deux lectures de la même cuisine gardent le même ETag : l'heure de ce « Fait », aucune lecture ne la connaît.
--
-- `private.cuisiner_cuisine` rend aussi dans chaque carte d'`ahead` `after_done_min` : les minutes au moins entre le
-- « Fait » de la carte en cours et elle, quand ce qu'elle attend se fait seul après ce « Fait » (nul sinon). L'écran
-- hors ligne, qui connaît l'heure de son « Fait », en tire l'heure. Comme `not_before`, le compte ne part que de ce qui
-- est sûr : une étape qui attend une autre carte du cuisinier n'en a pas. Le reste du corps est celui de 1194.
--
-- NUMÉRO : tranche 1250-1259, au-dessus de 1194, qui a retouché la fonction en dernier (règle du superviseur :
--   une migration qui remplace une fonction retouchée par un numéro plus haut prend un numéro au-dessus du plus haut).
-- DROITS : inchangés (`create or replace` les garde ; la fonction est dans `private`, sans droit pour personne).
-- VERROUS : aucun, une lecture.
-- COMPATIBLE avec l'appli en ligne : même signature ; chaque carte d'avance gagne une clé, que l'appli ignore.
-- RETOUR ARRIÈRE : rejouer `private.cuisiner_cuisine` de 1194.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Remplace dans le corps de la fonction chaque passage donné, qui doit s'y trouver une seule fois (comme 1194).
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

select pg_temp.reecrit('private.cuisiner_cuisine(uuid, int, uuid, timestamptz)', array[
  [$p$  v_ends jsonb;
$p$,
   $p$  v_ends jsonb;
  v_after jsonb := '{}';
$p$],
  [$p$      v_on_the_way := v_on_the_way || v_current_step;
    end if;
$p$,
   $p$      v_on_the_way := v_on_the_way || v_current_step;
      -- Les minutes au moins entre le « Fait » de la carte en cours et la fin de chaque étape qui en part seule.
      v_after := jsonb_build_object(v_current_step, 0);
    end if;
$p$],
  [$p$        v_on_the_way := v_on_the_way || v_started_alone;
$p$,
   $p$        select v_after || jsonb_strip_nulls(jsonb_object_agg(st.step_id, freed.after_min + st.duration_min))
          into v_after
          from public.cook_step_state st
         cross join lateral (select max((v_after ->> d.step_id)::int) as after_min
                               from unnest(st.depends_on) d (step_id)) freed
         where st.session_id = p_session and st.step_id = any (v_started_alone);
        v_on_the_way := v_on_the_way || v_started_alone;
$p$],
  [$p$                          from unnest(todo.depends_on) d (step_id)))
$p$,
   $p$                          from unnest(todo.depends_on) d (step_id)),
                      'after_done_min', (
                        select max((v_after ->> d.step_id)::int)
                          from unnest(todo.depends_on) d (step_id)
                         where d.step_id is distinct from v_current_step))
$p$]]);
