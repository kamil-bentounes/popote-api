-- ═══════════════════════════════════════════════════════════════════════════
-- 0881 · OÙ RANGER EST UN ÉTAT DU DRESSAGE (spec Cuisiner § 12.3, critère 38)
--
-- « Le dressage (le partage, le nombre, la pesée, où ranger) est un état de la session, avec sa version. » Un jeton
-- déplacé d'une colonne à l'autre ne vivait que sur l'écran qui l'avait déplacé : « Tout ranger » touché sur l'autre
-- téléphone rangeait la proposition, sans refus ni un mot.
--  - `cook_dressing_recipe.freezer` : `{person_id: barquettes au congélateur}`, les autres au frigo ; nul : la
--    proposition de l'API décide. L'API valide les comptes d'après le dressage lu à la version qu'elle écrit, et
--    ignore à la lecture des places qui ne rangent plus chaque barquette (un membre parti depuis).
--  - `public.cuisiner_place_les_barquettes(p_session, p_version, p_places)` : pose les places de toutes les recettes
--    cuites sous `If-Match`, et avance `dressing_version` si elles changent, comme `cuisiner_dresse` (0411).
--  - Changer le nombre ou le partage d'une recette oublie ses places : ses comptes ne sont plus les mêmes, la
--    proposition repart du dressage neuf. La pesée ne change aucun compte : elle les garde.
--
-- VERROUS : la ligne de la session, puis ses lignes de dressage, comme la pesée (0411) : aucun membre n'est validé
-- ici, l'API le fait à la version écrite.
-- COMPATIBLE avec l'appli en ligne : une colonne nulle, une fonction et un déclencheur neufs.
-- RETOUR ARRIÈRE : `drop trigger cook_dressing_recipe_oublie_les_places on public.cook_dressing_recipe;
--   drop function private.cuisiner_oublie_les_places(), public.cuisiner_place_les_barquettes(uuid, integer, jsonb);
--   alter table public.cook_dressing_recipe drop column freezer;`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.cook_dressing_recipe add column freezer jsonb check (jsonb_typeof(freezer) = 'object');
comment on column public.cook_dressing_recipe.freezer is
  '`{person_id: barquettes au congélateur}`, les autres au frigo ; nul : la proposition de l''API décide.';

/* `p_places` : `[{recipe_id, person_id, freezer}]`, chaque couple une fois ; une recette cuite absente n'a plus de
   places. Chaque garde est un `if` à part, comme en 0411. */
create function public.cuisiner_place_les_barquettes(p_session uuid, p_version int, p_places jsonb)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_uuid constant text := '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$';
  v_session public.cook_session;
  v_place jsonb;
  v_changed int;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_session is null or p_version is null or jsonb_typeof(p_places) is distinct from 'array'
     or jsonb_array_length(p_places) not between 1 and 200 then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  for v_place in select e from jsonb_array_elements(p_places) e loop
    if jsonb_typeof(v_place) <> 'object'
       or array(select k from jsonb_object_keys(v_place) k order by k) <> '{freezer,person_id,recipe_id}' then
      return jsonb_build_object('status', 'parametre_invalide');
    end if;
    if jsonb_typeof(v_place -> 'recipe_id') <> 'string' or v_place ->> 'recipe_id' !~* v_uuid
       or jsonb_typeof(v_place -> 'person_id') <> 'string' or v_place ->> 'person_id' !~* v_uuid
       or jsonb_typeof(v_place -> 'freezer') <> 'number' or v_place ->> 'freezer' !~ '^[0-9]{1,2}$' then
      return jsonb_build_object('status', 'parametre_invalide');
    end if;
    if (v_place ->> 'freezer')::int > 40 then
      return jsonb_build_object('status', 'parametre_invalide');
    end if;
  end loop;
  if (select count(distinct ((e ->> 'recipe_id')::uuid, (e ->> 'person_id')::uuid))
        from jsonb_array_elements(p_places) e) <> jsonb_array_length(p_places) then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;

  select * into v_session from public.cook_session s where s.id = p_session and s.household_id = v_household
     for update;
  if not found then
    return jsonb_build_object('status', 'session_introuvable');
  end if;
  if v_session.dressing_version <> p_version then
    return jsonb_build_object('status', 'version_perimee', 'version', v_session.dressing_version);
  end if;
  if v_session.state <> 'to_store' then
    return jsonb_build_object('status', 'session_etat_incompatible', 'state', v_session.state);
  end if;
  if exists (select 1 from jsonb_array_elements(p_places) e
              where not exists (select 1 from public.cook_dressing_recipe d
                                 where d.session_id = p_session and d.recipe_id = (e ->> 'recipe_id')::uuid
                                   and d.cooked)) then
    return jsonb_build_object('status', 'recette_non_dressee');
  end if;

  -- Les clés en forme canonique : reposer les mêmes places, en majuscules ou non, ne change rien.
  with placed as (
    select d.recipe_id,
           (select jsonb_object_agg(((e ->> 'person_id')::uuid)::text, (e ->> 'freezer')::int)
              from jsonb_array_elements(p_places) e
             where (e ->> 'recipe_id')::uuid = d.recipe_id) as freezer
      from public.cook_dressing_recipe d
     where d.session_id = p_session and d.cooked
  )
  update public.cook_dressing_recipe d set freezer = placed.freezer
    from placed
   where d.session_id = p_session and d.recipe_id = placed.recipe_id and d.freezer is distinct from placed.freezer;
  get diagnostics v_changed = row_count;
  if v_changed > 0 then
    update public.cook_session s set dressing_version = s.dressing_version + 1 where s.id = p_session
    returning s.dressing_version into v_session.dressing_version;
  end if;
  return jsonb_build_object('status', 'ok', 'version', v_session.dressing_version);
end $$;

create function private.cuisiner_oublie_les_places() returns trigger
language plpgsql set search_path = '' as $$
begin
  new.freezer := null;
  return new;
end $$;

create trigger cook_dressing_recipe_oublie_les_places before update of containers, split
  on public.cook_dressing_recipe
  for each row when ((old.containers, old.split) is distinct from (new.containers, new.split))
  execute function private.cuisiner_oublie_les_places();

revoke all on function public.cuisiner_place_les_barquettes(uuid, integer, jsonb),
  private.cuisiner_oublie_les_places()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_place_les_barquettes(uuid, integer, jsonb) to authenticated;
