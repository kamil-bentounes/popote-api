-- ═══════════════════════════════════════════════════════════════════════════
-- 1194 · LA CARTE D'AVANCE ATTEND LA CUISSON PAS ENCORE PARTIE (vérification finale, verif-monde-cuisine :
--        spec Cuisiner § 19, « "Fait" montre la suivante de la liste »)
--
-- Sans réseau, l'écran montrait « Sortir · Gâteau marbré » dès le « Fait » d'avant, alors que seul le préchauffage
-- tournait : `not_before` ne lisait que le minuteur en cours de ce que la carte attend, et la cuisson, une étape qui
-- se fait seule et part à la fin du préchauffage, n'en avait pas encore.
--
-- `private.cuisiner_cuisine` rend dans `ahead.not_before` l'heure la plus tôt de ce que la carte attend : la fin d'un
-- minuteur en cours, ou, pour une étape qui se fera seule, la fin la plus tôt de ce qu'elle attend plus sa durée.
-- Seuls les minuteurs donnent une heure : une étape qui n'attend que des cartes du cuisinier n'en a pas, et l'heure
-- ne part jamais de la lecture, pour que deux lectures de la même cuisine gardent le même ETag. Le reste du corps
-- est celui de 1120.
--
-- NUMÉRO : tranche 1190-1199.
-- DROITS : inchangés (`create or replace` les garde ; la fonction est dans `private`, sans droit pour personne).
-- VERROUS : aucun, une lecture.
-- COMPATIBLE avec l'appli en ligne : même signature, même forme de réponse ; `not_before` prend une heure là où il
--   était nul.
-- RETOUR ARRIÈRE : rejouer `private.cuisiner_cuisine` de 1120.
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

select pg_temp.reecrit('private.cuisiner_cuisine(uuid, int, uuid, timestamptz)', array[
  [$p$  v_ahead text[] := '{}';
$p$,
   $p$  v_ahead text[] := '{}';
  v_ends jsonb;
$p$],
  [$p$      v_on_the_way := v_on_the_way || v_current_step;
    end if;
$p$,
   $p$      v_on_the_way := v_on_the_way || v_current_step;
    end if;
    -- L'heure la plus tôt où finit chaque étape qui finira sans le cuisinier, d'après les minuteurs en cours.
    select coalesce(jsonb_object_agg(running.step_id, running.ends_at), '{}')
      into v_ends
      from (select t.step_id, max(t.ends_at) as ends_at
              from public.cook_timer t
             where t.session_id = p_session and t.state = 'running' and t.step_id is not null
             group by t.step_id) running;
$p$],
  [$p$        v_on_the_way := v_on_the_way || v_started_alone;
$p$,
   $p$        select v_ends || jsonb_object_agg(st.step_id, freed.ends_at + make_interval(mins => st.duration_min))
          into v_ends
          from public.cook_step_state st
         cross join lateral (select max((v_ends ->> d.step_id)::timestamptz) as ends_at
                               from unnest(st.depends_on) d (step_id)) freed
         where st.session_id = p_session and st.step_id = any (v_started_alone);
        v_on_the_way := v_on_the_way || v_started_alone;
$p$],
  [$p$                        select max(t.ends_at)
                          from public.cook_timer t
                         where t.session_id = p_session and t.step_id = any (todo.depends_on)
                           and t.state = 'running'))
$p$,
   $p$                        select max((v_ends ->> d.step_id)::timestamptz)
                          from unnest(todo.depends_on) d (step_id)))
$p$]]);
