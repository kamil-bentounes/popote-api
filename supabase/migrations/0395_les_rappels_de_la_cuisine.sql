-- ═══════════════════════════════════════════════════════════════════════════
-- 0395 · LES RAPPELS DE LA CUISINE (plan Cuisiner, voie session, S9c ; spec § 11.3 et § 16 ; plan commun § 5)
--
-- Les pushs de la cuisine sont mis en file par deux triggers, dans la transaction de l'effet :
--  - un minuteur qui démarre : `cook_timer_rang` à sa fin et `cook_timer_forgotten` 10 minutes après, de clés
--    `timer:<id>:<génération>` et `…:forgot`. « + 5 min » ouvre la génération suivante, donc des lignes neuves,
--    et retire celles de la précédente ; « Sorti », l'annulation d'un « Fait » et la fin de la cuisine retirent
--    celles du minuteur qu'elles arrêtent ;
--  - « C'est parti ! » : `cook_started` aux autres cuisiniers (clé `start:<session>`) ;
--  - la fin de la cuisine (`to_store`) : `cook_to_store` une heure après `ended_at` (clé `store:<session>`),
--    retiré quand la session quitte `to_store` (« Tout ranger », voie C).
-- Retirer, c'est passer à `dropped` ce qui est encore `queued` : une ligne déjà prise ou partie n'est pas
-- rattrapée (« annulation tardive » : son texte constant ne dit rien de faux qui soit intime).
--
-- Choix pris seuls, écrits :
--  - Des triggers plutôt qu'un appel dans chaque geste : tout chemin qui démarre, arrête ou rallonge un minuteur
--    (en ligne, hors ligne, `pg_cron` de fin, et ceux à venir) tient la file à jour sans y penser.
--  - Un rappel va à chaque cuisinier présent, avec compte et toujours membre du foyer de la session : un prénom
--    sans compte n'a pas d'appareil, un ancien membre n'a plus à savoir que le foyer cuisine.
--  - Une ligne qui serait déjà échue (un geste hors ligne rejoué tard, une fin rattrapée) n'est pas écrite :
--    `met_en_file_push` la refuserait, et le geste échouerait pour un rappel devenu inutile.
--  - Durées de vie : 1 h pour les minuteurs, 15 min pour le départ, 1 h pour ranger (un plat cuit se range dans
--    les deux heures). Elles sont aussi dans le registre du code (`push/types.py`).
--
-- VERROUS : aucun de plus que l'effet ; `met_en_file_push` prend les abonnements en `for key share`.
--
-- COMPATIBLE avec l'appli en ligne : des objets neufs ; tant que le code ne connaît pas ces types, la passe
-- classe leurs lignes `abandoned` sans rien envoyer.
-- RETOUR ARRIÈRE :
--   drop trigger cook_timer_rappels on public.cook_timer;
--   drop trigger cook_session_rappels on public.cook_session;
--   drop function private.tg_cuisiner_rappels_du_minuteur(), private.tg_cuisiner_rappels_de_la_session(),
--     private.cuisiner_rappelle(uuid, text, text, timestamptz, integer, uuid),
--     private.cuisiner_retire_de_la_file(text[], text[]);
--   drop index public.push_outbox_en_file_par_cle;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- Retirer un rappel cherche ses lignes par clé à chaque geste, sous le verrou du foyer.
create index push_outbox_en_file_par_cle on public.push_outbox (dedupe_key)
  where state = 'queued' and dedupe_key is not null;

create function private.cuisiner_rappelle(p_session uuid, p_kind text, p_key text, p_send_at timestamptz,
  p_ttl_s integer, p_except uuid default null)
returns void
language plpgsql set search_path = '' as $$
declare
  v_person uuid;
begin
  if p_send_at + pg_catalog.make_interval(secs => p_ttl_s) <= pg_catalog.now() then
    return;
  end if;
  for v_person in
    select c.person_id
      from public.cook_session_cook c
      join public.cook_session s on s.id = c.session_id
      join public.user_profile p on p.id = c.person_id and p.household_id = s.household_id
     where c.session_id = p_session and c.present and c.departed_at is null
       and c.person_id is distinct from p_except
  loop
    perform private.met_en_file_push(p_kind, v_person, p_key, p_send_at, p_ttl_s);
  end loop;
end $$;

create function private.cuisiner_retire_de_la_file(p_kinds text[], p_keys text[])
returns void
language sql set search_path = '' as $$
  update public.push_outbox o
     set state = 'dropped', ended_at = pg_catalog.now()
   where o.state = 'queued' and o.dedupe_key = any (p_keys) and o.kind = any (p_kinds);
$$;

create function private.tg_cuisiner_rappels_du_minuteur() returns trigger
language plpgsql set search_path = '' as $$
declare
  v_key text;
begin
  if tg_op = 'UPDATE' and old.state = 'running'
     and (new.state <> 'running' or new.generation <> old.generation) then
    v_key := 'timer:' || old.id || ':' || old.generation;
    perform private.cuisiner_retire_de_la_file(array['cook_timer_rang', 'cook_timer_forgotten'],
                                               array[v_key, v_key || ':forgot']);
  end if;
  if new.state = 'running' and (tg_op = 'INSERT' or new.generation <> old.generation) then
    v_key := 'timer:' || new.id || ':' || new.generation;
    perform private.cuisiner_rappelle(new.session_id, 'cook_timer_rang', v_key, new.ends_at, 3600);
    perform private.cuisiner_rappelle(new.session_id, 'cook_timer_forgotten', v_key || ':forgot',
                                      new.ends_at + interval '10 minutes', 3600);
  end if;
  return null;
end $$;

-- `auth.uid()` : qui a dit « C'est parti ! » le sait déjà. L'état n'impose pas `started_at` ni `ended_at` :
-- sans eux, le rappel part de l'instant du changement plutôt que de faire échouer la mise à jour.
create function private.tg_cuisiner_rappels_de_la_session() returns trigger
language plpgsql set search_path = '' as $$
begin
  if old.state = 'ready' and new.state = 'cooking' then
    perform private.cuisiner_rappelle(new.id, 'cook_started', 'start:' || new.id,
                                      coalesce(new.started_at, pg_catalog.now()), 900, auth.uid());
  elsif new.state = 'to_store' then
    perform private.cuisiner_rappelle(new.id, 'cook_to_store', 'store:' || new.id,
                                      coalesce(new.ended_at, pg_catalog.now()) + interval '1 hour', 3600);
  elsif old.state = 'to_store' then
    perform private.cuisiner_retire_de_la_file(array['cook_to_store'], array['store:' || old.id]);
  end if;
  return null;
end $$;

create trigger cook_timer_rappels after insert or update of state, generation on public.cook_timer
  for each row execute function private.tg_cuisiner_rappels_du_minuteur();
create trigger cook_session_rappels after update of state on public.cook_session
  for each row when (old.state is distinct from new.state)
  execute function private.tg_cuisiner_rappels_de_la_session();

revoke all on function private.cuisiner_rappelle(uuid, text, text, timestamptz, integer, uuid),
                       private.cuisiner_retire_de_la_file(text[], text[]),
                       private.tg_cuisiner_rappels_du_minuteur(),
                       private.tg_cuisiner_rappels_de_la_session()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
