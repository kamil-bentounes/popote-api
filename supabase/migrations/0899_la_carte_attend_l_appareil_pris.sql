-- ═══════════════════════════════════════════════════════════════════════════
-- 0899 · LA CARTE ATTEND L'APPAREIL PRIS
--        (vérification finale, verif-monde-cuisine : « Le four est pris » quand « Allumer le four » est donné ;
--        Popote dit « Sans le four, « Hachis parmentier » attend. » et la carte reste « Allumer le four »)
--
-- La cuisine ne retenait qu'une étape « sans toi » dont l'appareil est en panne (0740) ; la carte d'un cuisinier
-- était donnée même sur le four pris. « Allumer le four » (`oven:T:light`) d'une session posée avant
-- popote-api #1543 n'a pas d'appareil : il lance le préchauffage, qui est sur le four, par un lien `launch`.
-- `private.cuisiner_cartes_en_cours` ne donne plus une étape qui attend un appareil pris :
--  - `private.cuisiner_attend_un_appareil(p_step)` : vrai quand un appareil de la session est en panne et que
--    l'étape s'en sert, ou lance une étape qui s'en sert. Une sortie (« Sortir le gratin ») n'a pas d'appareil
--    et ne lance rien : le plat déjà au four sort toujours ;
--  - la carte suivante du cuisinier vient à la place, ou « Rien pour toi pour l'instant » ; « Je rallume le
--    four » rend la carte. Le reste du corps est celui de 0346.
-- Ce qui lit la carte en cours suit : « Fait » sur l'étape retenue rend `plan_perime` comme sur une étape pas
-- donnée, l'écran des autres ne la montre plus, « Terminer quand même » s'offre quand plus rien ne peut se faire.
--
-- NUMÉRO : tranche 0890-0899. Les cartes d'avance et « à faire chez les autres » se calculent dans
--   `private.cuisiner_cuisine`, redéfinie en dernier par 0922 : la retouche hors de la tranche est une question
--   ouverte (copilot-pretes.log), elle n'est pas faite ici.
-- DROITS : `private.cuisiner_cartes_en_cours` inchangés (`create or replace` les garde) ;
--   `private.cuisiner_attend_un_appareil` sans droit pour personne, comme les autres fonctions de `private`.
-- COMPATIBLE avec l'appli en ligne : mêmes signatures, mêmes formes de réponse ; une carte de moins quand un
--   appareil est pris.
-- RETOUR ARRIÈRE : rejouer `private.cuisiner_cartes_en_cours` de 0346, puis
--   `drop function private.cuisiner_attend_un_appareil(public.cook_step_state);`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function private.cuisiner_attend_un_appareil(p_step public.cook_step_state)
returns boolean
language sql stable set search_path = '' as $$
  select exists (
    select 1
      from public.cook_session_appliance a
     where a.session_id = p_step.session_id
       and not a.available
       and (a.appliance_code = p_step.appliance
            or exists (select 1 from public.cook_step_state launched
                        where launched.session_id = p_step.session_id
                          and launched.link_kind = 'launch'
                          and launched.link_before = p_step.step_id
                          and launched.appliance = a.appliance_code)));
$$;

revoke all on function private.cuisiner_attend_un_appareil(public.cook_step_state)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

create or replace function private.cuisiner_cartes_en_cours(p_session uuid, p_now timestamptz)
returns table (cook_index int, step_id text, given_at timestamptz)
language sql stable set search_path = '' as $$
  with finished as (select * from private.cuisiner_etapes_finies(p_session, p_now))
  select distinct on (st.cook_index) st.cook_index, st.step_id, greatest(s.started_at, deps.at, own.at)
    from public.cook_step_state st
    join public.cook_session s on s.id = st.session_id
   cross join lateral (
     select count(*) as finished, max(f.finished_at) as at from finished f where f.step_id = any (st.depends_on)
   ) deps
   cross join lateral (
     select max(d.done_at) as at
       from public.cook_step_state d
      where d.session_id = st.session_id and d.cook_index = st.cook_index and d.state = 'done'
   ) own
   where st.session_id = p_session
     and st.state = 'todo'
     and st.cook_index is not null
     and deps.finished = cardinality(st.depends_on)
     and not private.cuisiner_attend_un_appareil(st)
   order by st.cook_index, st.rank;
$$;
