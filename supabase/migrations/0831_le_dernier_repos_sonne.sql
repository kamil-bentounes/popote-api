-- ═══════════════════════════════════════════════════════════════════════════
-- 0831 · LE DERNIER REPOS SONNE (rappels de la cuisine, 0395 ; issue #1249)
--
-- Le job `cuisiner-fin-des-cuissons` (0390) ferme une session dont la dernière étape est un repos dès que son
-- minuteur finit : il passe ce minuteur à `done` (`done_at = ends_at`). Le trigger de 0395 retirait alors tout ce
-- qui restait en file pour ce minuteur, y compris « Un minuteur a sonné. » : le job passe avant l'envoi dans la
-- minute, ce dernier repos ne sonnait jamais.
-- Désormais, un minuteur qui s'arrête à son terme ou après (`done_at >= ends_at` : fin de la cuisine, « Sorti »
-- en retard) a sonné : `cook_timer_rang` reste en file, seul `cook_timer_forgotten` est retiré. Un arrêt avant le
-- terme (« Sorti » tôt, annulation d'un « Fait », session arrêtée : `cancelled`) et « + 5 min » retirent les deux,
-- comme avant.
--
-- VERROUS : aucun de plus que l'effet, comme 0395.
--
-- COMPATIBLE avec l'appli en ligne : le même trigger, une ligne de moins retirée.
-- RETOUR ARRIÈRE : rejouer la définition de `private.tg_cuisiner_rappels_du_minuteur` de 0395.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.tg_cuisiner_rappels_du_minuteur() returns trigger
language plpgsql set search_path = '' as $$
declare
  v_key text;
begin
  if tg_op = 'UPDATE' and old.state = 'running'
     and (new.state <> 'running' or new.generation <> old.generation) then
    v_key := 'timer:' || old.id || ':' || old.generation;
    if new.state = 'done' and new.generation = old.generation and new.done_at >= old.ends_at then
      perform private.cuisiner_retire_de_la_file(array['cook_timer_forgotten'], array[v_key || ':forgot']);
    else
      perform private.cuisiner_retire_de_la_file(array['cook_timer_rang', 'cook_timer_forgotten'],
                                                 array[v_key, v_key || ':forgot']);
    end if;
  end if;
  if new.state = 'running' and (tg_op = 'INSERT' or new.generation <> old.generation) then
    v_key := 'timer:' || new.id || ':' || new.generation;
    perform private.cuisiner_rappelle(new.session_id, 'cook_timer_rang', v_key, new.ends_at, 3600);
    perform private.cuisiner_rappelle(new.session_id, 'cook_timer_forgotten', v_key || ':forgot',
                                      new.ends_at + interval '10 minutes', 3600);
  end if;
  return null;
end $$;

revoke all on function private.tg_cuisiner_rappels_du_minuteur()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
