-- ═══════════════════════════════════════════════════════════════════════════
-- 0925 · LE RANGEMENT DIT QUI A RANGÉ, ET CE QUI L'EST (spec Cuisiner § 12.3, critère 38 ; vérification
--        monde-cuisine : « Tout ranger » de Sam après celui de Léa, « Cuit le » et placard perdus sans un mot)
--
-- Une session rangée rendait ses barquettes à tout nouveau « Tout ranger », même venu de l'autre téléphone avec
-- d'autres choix (« Cuit le », ce qu'il reste au placard) : 200, et rien ne disait que ces choix n'étaient pas
-- rangés. Et l'autre téléphone, qui relit le dressage, ne l'apprenait pas : sa version ne bougeait pas.
--  - `public.cuisiner_range_la_session` rend `deja_range` à un rangement d'une autre clé (un autre « Tout
--    ranger ») ; la même clé rejoue toujours (une réponse perdue, `replay`). Ranger avance `dressing_version`
--    (l'écran qui relit le dressage le voit changer ; 0878 note qui l'a avancé).
--  - `cook_storage.cooked_on` : le « Cuit le » rangé, que l'API redit à l'autre téléphone. RATTRAPAGE : le jour
--    de ses barquettes, à Paris, sinon celui du rangement (des barquettes mangées depuis).
--
-- La fonction change en place, passage par passage, comme en 0891 : une passe qui ne reconnaît pas son
-- passage, ou le trouve deux fois, lève.
--
-- NUMÉRO : tranche 0920-0929.
-- COMPATIBLE avec l'appli en ligne : une colonne remplie ici ; même signature. Le second « Tout ranger »
--   d'un autre téléphone, qu'elle prenait pour rangé, reçoit `409 session_deja_rangee`, qu'elle dit comme un échec.
-- RETOUR ARRIÈRE : le même bloc, colonnes inversées, puis `alter table public.cook_storage drop column cooked_on;`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

alter table public.cook_storage add column cooked_on date;
update public.cook_storage c
   set cooked_on = coalesce(
         (select min((p.prepared_at at time zone 'Europe/Paris')::date) from public.portion p
           where p.id = any (c.portion_ids)),
         (c.stored_at at time zone 'Europe/Paris')::date);
alter table public.cook_storage alter column cooked_on set not null;
comment on column public.cook_storage.cooked_on is
  '« Cuit le » : le jour que le rangement a donné à ses barquettes.';

do $migration$
declare
  -- Chaque ligne : le passage d'avant, puis celui qui le remplace.
  v_remplacements constant text[][] := array[
    [$p$  v_stored uuid[];$p$,
     $p$  v_stored uuid[];
  v_same_key boolean;$p$],
    [$p$  select c.portion_ids into v_stored from public.cook_storage c where c.session_id = p_session;
  if found then
    return jsonb_build_object('status', 'replay', 'portion_ids', to_jsonb(v_stored));$p$,
     $p$  select c.portion_ids, c.key = p_key into v_stored, v_same_key
    from public.cook_storage c where c.session_id = p_session;
  -- La même clé : la réponse perdue d'un « Tout ranger ». Une autre : un autre « Tout ranger », dont rien ne se range.
  if found then
    return jsonb_build_object('status', case when v_same_key then 'replay' else 'deja_range' end,
                              'portion_ids', to_jsonb(v_stored));$p$],
    [$p$  update public.cook_session s set state = 'stored' where s.id = p_session;
  insert into public.cook_storage (session_id, key, portion_ids, stored_by)
  values (p_session, p_key, v_stored, p_person);$p$,
     $p$  update public.cook_session s set state = 'stored', dressing_version = s.dressing_version + 1
   where s.id = p_session;
  insert into public.cook_storage (session_id, key, portion_ids, stored_by, cooked_on)
  values (p_session, p_key, v_stored, p_person, p_cooked_on);$p$]
  ];
  v_fonction constant regprocedure :=
    'public.cuisiner_range_la_session(uuid, uuid, uuid, integer, date, jsonb, jsonb)'::regprocedure;
  v_corps text := pg_get_functiondef(v_fonction);
  v_avant text;
begin
  for i in 1 .. array_length(v_remplacements, 1) loop
    v_avant := v_remplacements[i][1];
    if (length(v_corps) - length(replace(v_corps, v_avant, ''))) / length(v_avant) <> 1 then
      raise exception '% : le passage % n''a pas été reconnu', v_fonction, i;
    end if;
    v_corps := replace(v_corps, v_avant, v_remplacements[i][2]);
  end loop;
  execute v_corps;
end $migration$;
