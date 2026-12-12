-- ═══════════════════════════════════════════════════════════════════════════
-- 0337 · LES TRAVAUX DU PLAN ET LEUR BAIL (plan Cuisiner, voie session, S7a ; spec § 10 ; amendements A9, A10,
-- A23, T3, T6, T12)
--
-- Un plan se calcule hors de la requête : la demande met un travail en file, un travailleur (`popote_api`) le prend
-- sous un bail, le renouvelle tant qu'il calcule, puis pose le plan ou dit pourquoi il a échoué.
--  - `public.cook_job` : un travail `plan`, `replan` ou `preview` d'une session, pour une époque de ses entrées
--    (`inputs_epoch`, T3). Il ne porte AUCUNE entrée venue du client : la demande s'appelle en direct par PostgREST,
--    le travailleur relit donc la session à cette époque. Les mêmes entrées donnent la même époque, et le même
--    travail (A9). Une demande pour des entrées plus neuves remplace les travaux en attente ou en cours (`superseded`) :
--    le travailleur l'apprend en renouvelant son bail. Un foyer a un seul travail en cours (T12), une session un seul
--    travail en attente par genre (A10). Le foyer lit ses travaux ; aucun rôle de l'appli n'y écrit en direct.
--  - `public.cuisiner_demande_un_plan(p_job, p_session, p_epoch)` (`authenticated`) : l'époque que la route a lue
--    (`entrees_perimees` sinon) ; une session `shopping` ou `ready` seulement ; un plan déjà à jour (`plan_version`
--    non nul : toute écriture de la session le remet à nul) se rend sans travail (`plan_a_jour`). La clé `p_job` est
--    choisie par le client (A23) : rejouée, elle rend son travail sans rien écrire.
--  - `public.cuisiner_prend_un_travail(p_job, p_lease_s)`, `cuisiner_renouvelle_le_bail(p_job, p_attempt, p_lease_s)`,
--    `cuisiner_abandonne_le_travail(p_job, p_attempt, p_error_code)` (`popote_api` seul) : la prise, ciblée (la reprise
--    à la lecture) ou la plus ancienne d'un foyer sans travail en cours ; trois essais au plus, puis
--    `calcul_abandonne`. Un travail dont la session a changé d'époque depuis la demande est remplacé, jamais pris :
--    son plan serait refusé à la pose. Le numéro d'essai rendu à la prise garde le bail : un travailleur dont le
--    bail a été repris ne renouvelle ni n'abandonne plus rien.
--
-- Écarts au plan, repris des amendements qui priment ou de la sécurité :
--  - Pas de colonne `inputs` ni d'index `(session_id, inputs_hash)` : des entrées venues du client seraient
--    falsifiables. L'époque les remplace ; S7b ajoute les colonnes que le travailleur écrit (empreinte, version de
--    base, plan rendu) avec `cook_plan`, dont les étapes sont un `jsonb` (A12) et non une table `cook_plan_step`.
--  - `result` (l'aperçu) vient avec S6b.
--  - Les fonctions du travailleur sont dans `public`, exécutables par `popote_api` seul : aucun rôle n'a l'usage de
--    `private`.
--
-- VERROUS (T6) : la ligne de la session, puis ses travaux. La prise ne tient que le travail qu'elle prend, sans
-- attendre ceux qu'un autre travailleur tient ; deux prises simultanées de deux travaux d'un même foyer se départagent
-- par l'index unique des travaux en cours.
--
-- COMPATIBLE avec l'appli en ligne : une table et des fonctions neuves que rien n'appelle encore, une clé de plus dans
-- l'export.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_demande_un_plan(uuid, uuid, bigint),
-- public.cuisiner_prend_un_travail(uuid, integer), public.cuisiner_renouvelle_le_bail(uuid, integer, integer),
-- public.cuisiner_abandonne_le_travail(uuid, integer, text), private.cuisiner_statut_du_travail(text, uuid);`
-- `drop table public.cook_job;` (les travaux en file partent avec : une demande les remet), puis
-- `create or replace public.export_my_data()` avec sa définition d'avant cette migration, sans le dernier objet.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create table public.cook_job (
  id           uuid primary key,
  session_id   uuid not null references public.cook_session (id) on delete cascade,
  household_id uuid not null references public.household (id) on delete cascade,
  kind         text not null check (kind in ('plan', 'replan', 'preview')),
  inputs_epoch bigint not null check (inputs_epoch >= 0),
  state        text not null default 'queued' check (state in ('queued', 'running', 'done', 'failed', 'superseded')),
  locked_until timestamptz,
  attempts     int not null default 0 check (attempts between 0 and 3),
  error_code   text check (error_code in ('trop_gros', 'calcul_abandonne', 'calcul_trop_long', 'entree_invalide')),
  created_at   timestamptz not null default now(),
  finished_at  timestamptz,
  check ((state = 'running') = (locked_until is not null)),
  check ((state = 'failed') = (error_code is not null)),
  check ((state in ('done', 'failed', 'superseded')) = (finished_at is not null))
);

create unique index cook_job_un_en_attente on public.cook_job (session_id, kind) where state = 'queued';
create unique index cook_job_un_en_cours_par_foyer on public.cook_job (household_id) where state = 'running';
create index cook_job_par_session on public.cook_job (session_id, kind, inputs_epoch);
create index cook_job_a_prendre on public.cook_job (created_at, id) where state in ('queued', 'running');

alter table public.cook_job enable row level security;
alter table public.cook_job force row level security;
create policy cook_job_lecture on public.cook_job for select to authenticated
  using (household_id = (select public.current_household()));

revoke all on table public.cook_job from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.cook_job to authenticated;

create function private.cuisiner_statut_du_travail(p_status text, p_job uuid) returns jsonb
language sql stable set search_path = '' as $$
  select jsonb_build_object('status', p_status,
           'job', jsonb_build_object('id', j.id, 'state', j.state, 'error_code', j.error_code))
    from public.cook_job j
   where j.id = p_job
$$;

create function public.cuisiner_demande_un_plan(p_job uuid, p_session uuid, p_epoch bigint) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_session public.cook_session%rowtype;
  v_job_session uuid;
  v_job_kind text;
  v_active uuid;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_job is null or p_session is null or p_epoch is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  select * into v_session from public.cook_session s
   where s.id = p_session and s.household_id = v_household
     for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  select j.session_id, j.kind into v_job_session, v_job_kind from public.cook_job j where j.id = p_job;
  if found then
    if v_job_session = p_session and v_job_kind = 'plan' then
      return private.cuisiner_statut_du_travail('replay', p_job);
    end if;
    return jsonb_build_object('status', 'identifiant_pris');
  end if;
  if v_session.state not in ('shopping', 'ready') then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_session.state);
  end if;
  if v_session.inputs_epoch <> p_epoch then
    return jsonb_build_object('status', 'entrees_perimees', 'epoch', v_session.inputs_epoch);
  end if;
  if v_session.plan_version is not null then
    return jsonb_build_object('status', 'plan_a_jour', 'version', v_session.plan_version);
  end if;
  select j.id into v_active from public.cook_job j
   where j.session_id = p_session and j.kind = 'plan' and j.inputs_epoch = p_epoch
     and j.state in ('queued', 'running');
  if found then
    return private.cuisiner_statut_du_travail('ok', v_active);
  end if;
  begin
    update public.cook_job j
       set state = 'superseded', locked_until = null, finished_at = pg_catalog.now()
     where j.session_id = p_session and j.kind = 'plan' and j.state in ('queued', 'running');
    insert into public.cook_job (id, session_id, household_id, kind, inputs_epoch)
    values (p_job, p_session, v_household, 'plan', p_epoch);
  exception when unique_violation then
    -- La même clé, prise au même instant pour une autre session : rien ne reste de cette demande.
    return jsonb_build_object('status', 'identifiant_pris');
  end;
  return private.cuisiner_statut_du_travail('ok', p_job);
end $$;

-- Rend le travail pris, ou nul. Les instructions sont séparées : un travail périmé est remplacé, puis un travail échu
-- au troisième essai abandonné, avant la recherche, qui ne prend donc qu'un travail à jour à qui il reste un essai.
create function public.cuisiner_prend_un_travail(p_job uuid, p_lease_s int) returns jsonb
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_job uuid;
  v_taken jsonb;
begin
  if p_lease_s is null or p_lease_s not between 10 and 300 then
    raise exception 'bail hors bornes' using errcode = 'invalid_parameter_value';
  end if;
  update public.cook_job j
     set state = 'superseded', locked_until = null, finished_at = pg_catalog.now()
    from public.cook_session s
   where s.id = j.session_id and s.inputs_epoch <> j.inputs_epoch
     and (j.state = 'queued' or (j.state = 'running' and j.locked_until <= pg_catalog.now()))
     and (p_job is null or j.id = p_job);
  update public.cook_job j
     set state = 'failed', error_code = 'calcul_abandonne', locked_until = null, finished_at = pg_catalog.now()
   where j.state = 'running' and j.locked_until <= pg_catalog.now() and j.attempts >= 3
     and (p_job is null or j.id = p_job);
  loop
    select j.id into v_job from public.cook_job j
     where (p_job is null or j.id = p_job)
       and ((j.state = 'queued'
             and not exists (select 1 from public.cook_job r where r.household_id = j.household_id and r.state = 'running'))
         or (j.state = 'running' and j.locked_until <= pg_catalog.now()))
     order by j.created_at, j.id
     limit 1
       for update of j skip locked;
    if not found then
      return null;
    end if;
    begin
      update public.cook_job j
         set state = 'running', attempts = j.attempts + 1,
             locked_until = pg_catalog.now() + pg_catalog.make_interval(secs => p_lease_s)
       where j.id = v_job
      returning jsonb_build_object('id', j.id, 'session_id', j.session_id, 'kind', j.kind,
                                   'inputs_epoch', j.inputs_epoch, 'attempt', j.attempts)
        into v_taken;
      return v_taken;
    exception when unique_violation then
      -- Un autre travailleur vient de prendre un travail de ce foyer : la recherche suivante écarte le foyer.
      if p_job is not null then
        return null;
      end if;
    end;
  end loop;
end $$;

create function public.cuisiner_renouvelle_le_bail(p_job uuid, p_attempt int, p_lease_s int) returns boolean
language plpgsql volatile security definer set search_path = '' as $$
begin
  if p_lease_s is null or p_lease_s not between 10 and 300 then
    raise exception 'bail hors bornes' using errcode = 'invalid_parameter_value';
  end if;
  update public.cook_job j
     set locked_until = pg_catalog.now() + pg_catalog.make_interval(secs => p_lease_s)
   where j.id = p_job and j.state = 'running' and j.attempts = p_attempt;
  return found;
end $$;

-- `calcul_abandonne` n'est pas un code du travailleur : la prise le pose après le dernier essai.
create function public.cuisiner_abandonne_le_travail(p_job uuid, p_attempt int, p_error_code text) returns boolean
language plpgsql volatile security definer set search_path = '' as $$
begin
  if p_error_code is null or p_error_code not in ('trop_gros', 'calcul_trop_long', 'entree_invalide') then
    raise exception 'code d''échec inconnu' using errcode = 'invalid_parameter_value';
  end if;
  update public.cook_job j
     set state = 'failed', error_code = p_error_code, locked_until = null, finished_at = pg_catalog.now()
   where j.id = p_job and j.state = 'running' and j.attempts = p_attempt;
  return found;
end $$;

revoke all on function private.cuisiner_statut_du_travail(text, uuid),
  public.cuisiner_demande_un_plan(uuid, uuid, bigint), public.cuisiner_prend_un_travail(uuid, integer),
  public.cuisiner_renouvelle_le_bail(uuid, integer, integer), public.cuisiner_abandonne_le_travail(uuid, integer, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_demande_un_plan(uuid, uuid, bigint) to authenticated;
grant execute on function public.cuisiner_prend_un_travail(uuid, integer),
  public.cuisiner_renouvelle_le_bail(uuid, integer, integer), public.cuisiner_abandonne_le_travail(uuid, integer, text)
  to popote_api;

-- Les travaux sont une donnée du foyer. La clé s'ajoute dans un objet de plus : un appel de fonction prend au plus
-- 100 arguments.
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text :=
    E'  ) || jsonb_build_object(\n'
    || E'    \'cook_jobs\', (select coalesce(jsonb_agg(to_jsonb(j)), \'[]\'::jsonb)\n'
    || E'      from public.cook_job j, hh where j.household_id = hh.id)\n';
begin
  if v_corps not like '%cook_jobs%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%cook_jobs%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;
