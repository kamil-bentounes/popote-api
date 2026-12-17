-- ═══════════════════════════════════════════════════════════════════════════
-- 1110 · LA CUISINE D'AVANCE ATTEND L'APPAREIL PRIS
--        (vérification finale, verif-monde-cuisine : « Le four est pris » retire « Allumer le four » de la carte
--        en cours, 0899, mais il revient dans les cartes d'avance et dans « à faire chez les autres »)
--
-- `private.cuisiner_cuisine` ne propose plus une étape qui attend un appareil pris
-- (`private.cuisiner_attend_un_appareil`, 0899) :
--  - `ahead` : la carte d'avance qu'on ne donnerait pas n'y entre pas ; ce qui l'attend n'y entre pas non plus.
--    L'écran sans réseau prend la première carte d'avance : il aurait donné « Allumer le four » sur le four pris ;
--  - `others_todo` : « Aider » ne propose plus l'étape d'un autre cuisinier sur l'appareil pris.
-- « Je rallume le four » rend les deux. Le reste du corps est celui de 0922.
--
-- NUMÉRO : tranche 1110-1119 (réponse du superviseur dans copilot-pretes.log, la tranche 0890-0899 est pleine).
-- DROITS : inchangés (`create or replace` les garde ; la fonction est dans `private`, sans droit pour personne).
-- COMPATIBLE avec l'appli en ligne : même signature, même forme de réponse ; des cartes de moins quand un
--   appareil est pris.
-- RETOUR ARRIÈRE : rejouer `private.cuisiner_cuisine` de 0922.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.cuisiner_cuisine(p_session uuid, p_cook int, p_reader uuid, p_now timestamptz)
returns jsonb
language plpgsql stable set search_path = '' as $$
declare
  v_session public.cook_session;
  v_current_step text;
  v_current jsonb;
  v_waiting_for jsonb := '[]';
  v_finish_at timestamptz;
  v_on_the_way text[];
  v_started_alone text[];
  v_next text;
  v_ahead text[] := '{}';
begin
  select * into v_session from public.cook_session s where s.id = p_session;

  select c.step_id, private.cuisiner_carte(st) || jsonb_build_object('given_at', c.given_at)
    into v_current_step, v_current
    from private.cuisiner_cartes_en_cours(p_session, p_now) c
    join public.cook_step_state st on st.session_id = p_session and st.step_id = c.step_id
   where c.cook_index = p_cook;

  if v_current is null then
    select coalesce(jsonb_agg(jsonb_build_object(
             'step_id', dep.step_id,
             'ready_in_min', case when t.id is not null
                                  then ceil(extract(epoch from greatest(t.ends_at - p_now, interval '0')) / 60)::int
                             end)
           order by dep.rank), '[]')
      into v_waiting_for
      from (select st.depends_on from public.cook_step_state st
             where st.session_id = p_session and st.cook_index = p_cook and st.state = 'todo'
             order by st.rank limit 1) upcoming
      join public.cook_step_state dep on dep.session_id = p_session and dep.step_id = any (upcoming.depends_on)
      left join public.cook_timer t
        on t.session_id = p_session and t.step_id = dep.step_id and t.state = 'running'
     where dep.step_id not in (select f.step_id from private.cuisiner_etapes_finies(p_session, p_now) f);
  end if;

  -- Les cartes d'avance, dans l'ordre où elles viendront si le cuisinier enchaîne ses « Fait » : à chaque tour,
  -- la première de ses étapes dont tout ce qu'elle attend est sur le chemin. Le chemin part de ce qui est fini, au
  -- minuteur ou en cours chez lui ; une étape qui se fait seule y entre dès que ce qu'elle attend y est, son
  -- minuteur partira avec le « Fait » qui la libère (sauf sur un appareil en panne, 0740). L'étape d'un autre
  -- cuisinier pas encore faite n'y entre jamais : ce qui l'attend ne vient pas sans lui.
  if p_cook is not null then
    select coalesce(array_agg(ready.step_id), '{}')
      into v_on_the_way
      from (select f.step_id from private.cuisiner_etapes_finies(p_session, p_now) f
            union
            select t.step_id from public.cook_timer t
             where t.session_id = p_session and t.state = 'running' and t.step_id is not null) ready;
    if v_current_step is not null then
      v_on_the_way := v_on_the_way || v_current_step;
    end if;
    while cardinality(v_ahead) < 6 loop
      loop
        select array_agg(st.step_id)
          into v_started_alone
          from public.cook_step_state st
         where st.session_id = p_session and st.state = 'todo' and st.cook_index is null
           and st.step_id <> all (v_on_the_way) and st.depends_on <@ v_on_the_way
           and not exists (select 1 from public.cook_session_appliance a
                            where a.session_id = p_session and a.appliance_code = st.appliance and not a.available);
        exit when v_started_alone is null;
        v_on_the_way := v_on_the_way || v_started_alone;
      end loop;
      v_next := null;
      select st.step_id into v_next
        from public.cook_step_state st
       where st.session_id = p_session and st.cook_index = p_cook and st.state = 'todo'
         and st.step_id <> all (v_on_the_way) and st.depends_on <@ v_on_the_way
         and not private.cuisiner_attend_un_appareil(st)
       order by st.rank
       limit 1;
      exit when v_next is null;
      v_ahead := v_ahead || v_next;
      v_on_the_way := v_on_the_way || v_next;
    end loop;
  end if;

  select p.origin_at + make_interval(mins => p.finish_min) + coalesce((
           select sum(greatest(least(coalesce(pause.to_at, p_now), p_now) - greatest(pause.from_at, p.origin_at),
                               interval '0'))
             from public.cook_pause pause
            where pause.session_id = p_session), interval '0')
    into v_finish_at
    from public.cook_plan p
   where p.id = v_session.current_plan_id;

  return jsonb_build_object(
    'session_state', v_session.state,
    'current', v_current,
    'waiting_for', v_waiting_for,
    'ahead', (
      select coalesce(jsonb_agg(private.cuisiner_carte(todo) || jsonb_build_object('not_before', (
                        select max(t.ends_at)
                          from public.cook_timer t
                         where t.session_id = p_session and t.step_id = any (todo.depends_on)
                           and t.state = 'running'))
                      order by way.position), '[]')
        from unnest(v_ahead) with ordinality way (step_id, position)
        join public.cook_step_state todo on todo.session_id = p_session and todo.step_id = way.step_id),
    'progress', (
      select jsonb_build_object('done', count(*) filter (where st.state = 'done'),
                                'total', count(*) filter (where st.state <> 'dropped'))
        from public.cook_step_state st
       where st.session_id = p_session),
    'finish_at', v_finish_at,
    'others', (
      select coalesce(jsonb_agg(jsonb_build_object(
               'cook_id', c.id,
               'person_id', c.person_id,
               'display_name', case when c.person_id is null and c.added_by = p_reader then c.display_name end,
               'current', case when st.step_id is not null then jsonb_build_object(
                 'step_id', st.step_id, 'label_code', st.label_code, 'text', st.text) end)
             order by c.rank), '[]')
        from public.cook_session_cook c
        left join private.cuisiner_cartes_en_cours(p_session, p_now) card on card.cook_index = c.rank
        left join public.cook_step_state st on st.session_id = p_session and st.step_id = card.step_id
       where c.session_id = p_session and c.present and c.rank is distinct from p_cook),
    'others_todo', (
      select coalesce(jsonb_agg(jsonb_build_object(
               'cook_id', c.id, 'step_id', st.step_id, 'label_code', st.label_code, 'text', st.text)
             order by st.rank), '[]')
        from public.cook_step_state st
        join public.cook_session_cook c on c.session_id = p_session and c.rank = st.cook_index
       where st.session_id = p_session and st.state = 'todo' and c.present and c.rank is distinct from p_cook
         and st.step_id not in (select card.step_id from private.cuisiner_cartes_en_cours(p_session, p_now) card)
         and not private.cuisiner_attend_un_appareil(st)
         and cardinality(st.depends_on) = (
           select count(*) from private.cuisiner_etapes_finies(p_session, p_now) f
            where f.step_id = any (st.depends_on))),
    'timers', (
      select coalesce(jsonb_agg(jsonb_build_object(
               'id', t.id,
               'step_id', t.step_id,
               'ends_at', t.ends_at,
               'label_code', t.label_code,
               'appliance', t.appliance,
               'recipe_ids', to_jsonb(t.recipe_ids),
               'state', case when t.ends_at <= p_now then 'ringing' else 'running' end)
             order by t.ends_at, t.id), '[]')
        from public.cook_timer t
       where t.session_id = p_session and t.state = 'running'));
end $$;
