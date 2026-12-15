-- ═══════════════════════════════════════════════════════════════════════════
-- 0872 · TÉLÉCHARGER SES DONNÉES : LES SESSIONS DE CUISINE ET LA LISTE DE COURSES (Foyer et réglages § 11)
--
-- Les tables du plan Cuisiner nées après 0308 (0330 à 0349, 0384, 0398 à 0412) et la liste de courses (0370)
-- n'étaient inscrites nulle part : le registre de l'API les disait servies par `export_my_data`, que le
-- téléchargement ne lit plus depuis 0253. Le fichier n'avait ni les sessions de cuisine ni les courses, que la spec
-- met dans sa liste fermée (« les recettes, le frigo, les sessions de cuisine… »).
--  - Les tables qui portent `household_id` se cadrent par lui (la condition par défaut) ; celles d'une session, par
--    le foyer de leur session ; le lien d'une étape à ses ingrédients, par le foyer de sa recette. `cook_job`, la
--    file des recalculs, et `cook_quota`, un plafond du service, ne sortent pas.
--  - `cook_pause` a une clé datée : l'empreinte d'une clé hachait le texte de la valeur, qui suit le fuseau de la
--    connexion. Un instant y entre désormais par son nombre de secondes depuis l'époque, le même sous tout fuseau ;
--    les clés déjà admises (uuid, texte, entiers) gardent la même empreinte, et donc les curseurs en cours.
--
-- DROITS : aucun objet neuf ; les deux fonctions gardent leurs droits ; des lignes de plus dans
-- `private.export_tables`, qui n'est ouverte à aucun rôle.
--
-- COMPATIBLE avec l'appli en ligne : des sections `foyer.<table>` de plus, que seule l'API sert.
--
-- RETOUR ARRIÈRE : retirer d'abord ces tables du registre de l'API, puis :
--   delete from private.export_tables where tab = any (array['public.cook_session', 'public.cook_duration_sample',
--     'public.cook_extension', 'public.cook_extension_decision', 'public.cook_plan',
--     'public.household_step_duration', 'public.shopping_line', 'public.cook_cost_link', 'public.cook_cost_refusal',
--     'public.cook_dressing_recipe', 'public.cook_gesture', 'public.cook_menu_proposal', 'public.cook_need_override',
--     'public.cook_pantry_debit', 'public.cook_pause', 'public.cook_session_appliance', 'public.cook_session_cook',
--     'public.cook_session_recipe', 'public.cook_step_state', 'public.cook_storage', 'public.cook_substitution',
--     'public.cook_timer', 'public.recipe_step_ingredient']::regclass[]);
--   puis les corps de `private.inscrit_a_export` et `private.requete_d_export` de 0295.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. Une clé datée ────────────────────────────────────────────────────────
create or replace function private.inscrit_a_export(
  p_tab regclass,
  p_household_condition text default 't.household_id = (select public.current_household())',
  p_hidden_columns name[] default '{}',
  p_extra_fields text default null
)
returns void
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_masquee name;
begin
  if p_tab is null or p_household_condition is null or p_hidden_columns is null then
    raise exception 'Une table, sa condition et ses colonnes masquées sont obligatoires.'
      using errcode = 'invalid_parameter_value';
  end if;
  if (select c.relkind from pg_catalog.pg_class c where c.oid = p_tab) not in ('r', 'p') then
    raise exception '% n''est pas une table.', p_tab using errcode = 'wrong_object_type';
  end if;
  if not exists (select from pg_catalog.pg_index i where i.indrelid = p_tab and i.indisprimary) then
    raise exception '% n''a pas de clé primaire : ses pages n''auraient pas d''ordre.', p_tab
      using errcode = 'invalid_table_definition';
  end if;
  if not (select c.relrowsecurity from pg_catalog.pg_class c where c.oid = p_tab) then
    raise exception '% n''a pas de RLS : la section sortirait toutes ses lignes.', p_tab
      using errcode = 'invalid_table_definition';
  end if;
  if exists (
    select from pg_catalog.pg_index i cross join lateral pg_catalog.unnest(i.indkey) k(attnum)
     where i.indrelid = p_tab and i.indisprimary
       and not pg_catalog.has_column_privilege('authenticated', p_tab, k.attnum, 'SELECT')
  ) then
    raise exception 'La personne ne lit pas la clé de %.', p_tab using errcode = 'insufficient_privilege';
  end if;
  -- L'empreinte de la clé hache son texte, qui pour un instant suit le fuseau de la session : un instant y entre par
  -- ses secondes depuis l'époque (`requete_d_export`) ; les autres types datés n'entrent pas dans une clé exportée.
  if exists (
    select from pg_catalog.pg_index i join pg_catalog.pg_attribute a
        on a.attrelid = i.indrelid and a.attnum = any (i.indkey)
     where i.indrelid = p_tab and i.indisprimary
       and a.atttypid not in (
         'uuid'::regtype, 'text'::regtype, 'int2'::regtype, 'int4'::regtype, 'int8'::regtype, 'timestamptz'::regtype
       )
  ) then
    raise exception 'La clé de % n''est pas faite d''uuid, de texte, d''entiers ou d''instants.', p_tab
      using errcode = 'datatype_mismatch';
  end if;
  foreach v_masquee in array p_hidden_columns loop
    if not exists (
      select from pg_catalog.pg_attribute a
       where a.attrelid = p_tab and a.attname = v_masquee and a.attnum > 0 and not a.attisdropped
    ) then
      raise exception '% n''a pas de colonne %.', p_tab, v_masquee using errcode = 'undefined_column';
    end if;
    if exists (
      select from pg_catalog.pg_index i join pg_catalog.pg_attribute a
          on a.attrelid = i.indrelid and a.attnum = any (i.indkey)
       where i.indrelid = p_tab and i.indisprimary and a.attname = v_masquee
    ) then
      raise exception '%.% est dans la clé : elle ne se masque pas.', p_tab, v_masquee
        using errcode = 'invalid_parameter_value';
    end if;
  end loop;
  execute pg_catalog.format(
    'select pg_catalog.jsonb_typeof((%s)) from %s t where (%s) limit 0',
    coalesce(p_extra_fields, '''{}''::jsonb'), p_tab, p_household_condition
  );
  insert into private.export_tables (tab, household_condition, hidden_columns, extra_fields)
  values (p_tab, p_household_condition, p_hidden_columns, p_extra_fields)
  on conflict (tab) do update
    set household_condition = excluded.household_condition,
        hidden_columns = excluded.hidden_columns,
        extra_fields = excluded.extra_fields;
end;
$$;

create or replace function private.requete_d_export(p_section text, p_limite integer)
returns text
language plpgsql
stable
security definer
set search_path = ''
as $$
declare
  v_table private.export_tables;
  v_colonnes text;
  v_cle text;
begin
  perform private.qui_exporte();
  select e.* into v_table
    from private.export_tables e join pg_catalog.pg_class c on c.oid = e.tab
   where c.relnamespace = 'public'::regnamespace and c.relname::text = p_section;
  if not found then
    raise exception 'Aucune table du foyer ne s''exporte sous ce nom.' using errcode = 'invalid_parameter_value';
  end if;
  select pg_catalog.string_agg(pg_catalog.format('t.%I', a.attname), ', ' order by a.attnum) into v_colonnes
    from pg_catalog.pg_attribute a
   where a.attrelid = v_table.tab and a.attnum > 0 and not a.attisdropped
     and pg_catalog.has_column_privilege('authenticated', v_table.tab, a.attnum, 'SELECT')
     and a.attname <> all (v_table.hidden_columns);
  select pg_catalog.string_agg(
           -- `extract(… from …)` est une syntaxe : le parseur la lie à `pg_catalog`, sans passer par le chemin.
           case when a.atttypid = 'timestamptz'::regtype
                then pg_catalog.format('extract(epoch from t.%I)', a.attname)
                else pg_catalog.format('t.%I', a.attname)
           end,
           ', ' order by k.rang
         ) into v_cle
    from pg_catalog.pg_index i
    cross join lateral pg_catalog.unnest(i.indkey) with ordinality k(attnum, rang)
    join pg_catalog.pg_attribute a on a.attrelid = i.indrelid and a.attnum = k.attnum
   where i.indrelid = v_table.tab and i.indisprimary;
  return pg_catalog.format(
    $q$select k.cle, pg_catalog.to_jsonb(r) || %s as item
         from %s t
        cross join lateral (select %s) r
        cross join lateral (
          select pg_catalog.encode(
                   pg_catalog.sha256(pg_catalog.convert_to(pg_catalog.jsonb_build_array(%s)::text, 'UTF8')), 'hex'
                 ) as cle
        ) k
       where (%s) and ($1 is null or k.cle collate "C" > $1 collate "C")
       order by k.cle collate "C"
       limit %s$q$,
    coalesce(v_table.extra_fields, '''{}''::jsonb'), v_table.tab, v_colonnes, v_cle, v_table.household_condition,
    private.limite_d_export(p_limite)
  );
end;
$$;

-- ── 2. Les tables ───────────────────────────────────────────────────────────
-- L'appareil qui écoute en mains libres est une session de connexion, peut-être celle de l'autre membre : elle reste
-- dans les sections « de soi ».
select private.inscrit_a_export('public.cook_session', p_hidden_columns => '{hands_free_device}');
select private.inscrit_a_export(t)
  from pg_catalog.unnest(array[
    'public.cook_duration_sample', 'public.cook_extension', 'public.cook_extension_decision', 'public.cook_plan',
    'public.household_step_duration', 'public.shopping_line'
  ]::regclass[]) t;
select private.inscrit_a_export(t, $c$exists (
    select from public.cook_session s
     where s.id = t.session_id and s.household_id = (select public.current_household())
  )$c$)
  from pg_catalog.unnest(array[
    'public.cook_cost_link', 'public.cook_cost_refusal', 'public.cook_dressing_recipe', 'public.cook_gesture',
    'public.cook_menu_proposal', 'public.cook_need_override', 'public.cook_pantry_debit', 'public.cook_pause',
    'public.cook_session_appliance', 'public.cook_session_cook', 'public.cook_session_recipe',
    'public.cook_step_state', 'public.cook_storage', 'public.cook_substitution', 'public.cook_timer'
  ]::regclass[]) t;
select private.inscrit_a_export('public.recipe_step_ingredient', $c$exists (
    select from public.recipe_step s join public.recipe r on r.id = s.recipe_id
     where s.id = t.step_id and r.owner_household_id = (select public.current_household())
  )$c$);
