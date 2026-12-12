-- ═══════════════════════════════════════════════════════════════════════════
-- 0295 · TÉLÉCHARGER SES DONNÉES : LES SECTIONS DU FOYER, UNE PAR TABLE (0.4ter G20b, GM8, amendement E-A2)
--
-- `GET /api/v1/me/export/foyer.<table>` lit une page d'une table rangée au foyer dans le registre de l'API
-- (`domain/export_registry.py`) : tout ce que la personne lit du foyer dans l'appli, l'autre membre compris.
--  - `private.export_tables` : la liste blanche des tables, chacune avec la condition qui la cadre sur le foyer de la
--    personne, les colonnes qu'elle ne sort pas (`foyer_ami.jeton`, le secret du lien d'amitié) et les champs
--    qu'elle ajoute (`nutrition_target.effective_on`, la date d'effet d'un objectif, jour à Paris). Une table n'y
--    entre que par `private.inscrit_a_export`, qui vérifie qu'elle se lit sous la RLS ; une table absente de la liste
--    est un refus, jamais un nom concaténé.
--  - `public.mon_export_table` lit EN INVOKER, sous la RLS et les droits de colonne de la personne : la section ne sort
--    que les lignes et les colonnes qu'elle lit dans l'appli, moins ce que la condition écarte (les recettes publiques
--    d'un autre foyer, que la RLS laisse lire). Les lignes sont ordonnées par l'empreinte SHA-256 de leur clé
--    primaire : une clé de taille fixe, que le curseur porte quelle que soit la clé (`household_unit_weight` a un
--    texte sans borne), et une ligne écrite entre deux pages ne décale pas les suivantes.
--  - `public.mon_export_index_du_foyer` : le compte de chaque table ; rien sans foyer.
--  - `public.mon_export_reglages` : ses réglages (`person_setting`, `push_setting`), que ni `export_de_la_personne`
--    (0184) ni aucune politique de lecture ne servaient. Ils survivent au départ : la section ne dépend pas du foyer.
-- La requête d'une table est écrite par `private.requete_d_export` (definer, pour lire la liste blanche) à partir du
-- catalogue et de la liste seuls ; aucun texte venu de la route n'y entre : la section se compare à la liste, le
-- curseur passe en paramètre.
--
-- DROITS : `authenticated` seul exécute les fonctions publiques et les deux qui écrivent la requête, et seulement sous la
-- connexion de l'API (`private.qui_exporte`, 0253) : PostgREST n'atteint pas l'export. La liste et l'inscription ne
-- sont ouvertes à aucun rôle.
--
-- COMPATIBLE avec l'appli en ligne : des objets neufs, rien d'autre.
--
-- RETOUR ARRIÈRE : retirer d'abord les sections `reglages` et `foyer.*` de l'API, puis :
--   drop function public.mon_export_reglages();
--   drop function public.mon_export_index_du_foyer();
--   drop function public.mon_export_table(text, text, integer);
--   drop function private.comptes_d_export();
--   drop function private.requete_d_export(text, integer);
--   drop function private.inscrit_a_export(regclass, text, name[], text);
--   drop table private.export_tables;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. La liste blanche ─────────────────────────────────────────────────────
create table private.export_tables (
  tab                 regclass primary key,
  household_condition text not null,
  hidden_columns      name[] not null default '{}',
  extra_fields        text
);
comment on table private.export_tables is
  'Les tables du foyer que l''export sert, une section chacune : condition sur `t`, colonnes retirées, champs ajoutés (jsonb). Interne.';
alter table private.export_tables enable row level security;
alter table private.export_tables force row level security;
revoke all on table private.export_tables
  from public, anon, authenticated, service_role, popote_api, popote_internal;

/* La condition et l'ajout sont des expressions SQL sur l'alias `t`, écrites par les migrations seules : elles
   compilent ici, et la table doit se lire comme l'appli la lit (RLS, droits de colonne, clé lisible). */
create function private.inscrit_a_export(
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
  -- L'empreinte de la clé hache son texte : celui d'un instant ou d'une date suit le fuseau et le style de la
  -- session, et déplacerait le curseur d'une page à l'autre.
  if exists (
    select from pg_catalog.pg_index i join pg_catalog.pg_attribute a
        on a.attrelid = i.indrelid and a.attnum = any (i.indkey)
     where i.indrelid = p_tab and i.indisprimary
       and a.atttypid not in
         ('uuid'::regtype, 'text'::regtype, 'int2'::regtype, 'int4'::regtype, 'int8'::regtype)
  ) then
    raise exception 'La clé de % n''est pas faite d''uuid, de texte ou d''entiers.', p_tab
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
comment on function private.inscrit_a_export(regclass, text, name[], text) is
  'Inscrit une table du foyer à l''export, après avoir vérifié qu''elle se lit sous la RLS. Appelée par les migrations. Interne.';
revoke all on function private.inscrit_a_export(regclass, text, name[], text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 2. La requête d'une section ─────────────────────────────────────────────
/* `p_section` n'entre jamais dans le texte : il désigne une ligne de la liste, ou rien. Les colonnes sont celles que
   `authenticated` lit, moins les masquées ; `to_jsonb` d'une ligne latérale plutôt que `jsonb_build_object`, borné à
   100 arguments. */
create function private.requete_d_export(p_section text, p_limite integer)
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
  select pg_catalog.string_agg(pg_catalog.format('t.%I', a.attname), ', ' order by k.rang) into v_cle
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
comment on function private.requete_d_export(text, integer) is
  'La requête d''une page d''une table du foyer de l''export, à exécuter sous la personne ($1 : la clé de la dernière ligne lue). Interne.';
revoke all on function private.requete_d_export(text, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function private.requete_d_export(text, integer) to authenticated;

create function private.comptes_d_export()
returns table (section text, requete text)
language plpgsql
stable
security definer
set search_path = ''
as $$
begin
  perform private.qui_exporte();
  if (select public.current_household()) is null then
    return;
  end if;
  return query
    select c.relname::text,
           pg_catalog.format('select pg_catalog.count(*) from %s t where (%s)', e.tab, e.household_condition)
      from private.export_tables e join pg_catalog.pg_class c on c.oid = e.tab;
end;
$$;
comment on function private.comptes_d_export() is
  'Pour chaque table du foyer de l''export, la requête qui compte ses lignes, à exécuter sous la personne ; rien sans foyer. Interne.';
revoke all on function private.comptes_d_export()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function private.comptes_d_export() to authenticated;

-- ── 3. Les fonctions de l'API ───────────────────────────────────────────────
create function public.mon_export_table(p_section text, p_apres text, p_limite integer)
returns table (cle text, item jsonb)
language plpgsql
stable
security invoker
set search_path = ''
as $$
begin
  return query execute private.requete_d_export(p_section, p_limite) using p_apres;
end;
$$;
comment on function public.mon_export_table(text, text, integer) is
  'Une page d''une table du foyer de la personne, lue sous sa RLS, après la clé `p_apres`. Par l''API seule.';
revoke all on function public.mon_export_table(text, text, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.mon_export_table(text, text, integer) to authenticated;

create function public.mon_export_index_du_foyer()
returns table (section text, total bigint)
language plpgsql
stable
security invoker
set search_path = ''
as $$
declare
  v_compte record;
begin
  for v_compte in select * from private.comptes_d_export() loop
    section := v_compte.section;
    execute v_compte.requete into total;
    return next;
  end loop;
end;
$$;
comment on function public.mon_export_index_du_foyer() is
  'Le nombre de lignes de chaque table du foyer de la personne, lues sous sa RLS ; rien sans foyer. Par l''API seule.';
revoke all on function public.mon_export_index_du_foyer()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.mon_export_index_du_foyer() to authenticated;

create function public.mon_export_reglages()
returns table (item jsonb)
language sql
stable
security definer
set search_path = ''
as $$
  select pg_catalog.jsonb_build_object(
           'table', 'person_setting',
           'data', pg_catalog.jsonb_build_object('speak_replies', s.speak_replies, 'updated_at', s.updated_at)
         )
    from public.person_setting s
   where s.person_id = private.qui_exporte()
  union all
  select pg_catalog.jsonb_build_object(
           'table', 'push_setting',
           'data', pg_catalog.jsonb_build_object('world', p.world, 'enabled', p.enabled, 'updated_at', p.updated_at)
         )
    from (select * from public.push_setting p where p.person_id = private.qui_exporte() order by p.world) p
$$;
comment on function public.mon_export_reglages() is
  'Les réglages de la personne (parole, notifications par monde). Par l''API seule.';
revoke all on function public.mon_export_reglages()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.mon_export_reglages() to authenticated;

-- ── 4. Les tables du foyer ──────────────────────────────────────────────────
/* Les mêmes que `HouseholdContent` dans le registre de l'API (le test d'intégration compare les deux). Par défaut,
   la table porte `household_id` ; les autres se cadrent par leur parent. */
select private.inscrit_a_export('public.household', 't.id = (select public.current_household())');
select private.inscrit_a_export(t)
  from pg_catalog.unnest(array[
    'public.meal_slot', 'public.meal_extra', 'public.stock_item', 'public.portion', 'public.portion_event',
    'public.aliment', 'public.frequent_food', 'public.household_unit_weight',
    'public.household_ingredient_resolution', 'public.household_kitchen', 'public.household_appliance',
    'public.cycle', 'public.cycle_recipe', 'public.session_appliance', 'public.session_task',
    'public.session_task_dependency', 'public.session_task_recipe', 'public.weighing',
    'public.duration_observation', 'public.shopping_item', 'public.shopping_trip', 'public.shopping_habit',
    'public.store', 'public.aisle_order', 'public.household_price', 'public.receipt', 'public.receipt_line',
    'public.aide_signalement', 'public.llm_usage', 'public.budget_advance', 'public.budget_bank_connection',
    'public.budget_charge', 'public.budget_cushion', 'public.budget_label_rule', 'public.budget_month',
    'public.budget_operation', 'public.budget_plan', 'public.budget_plan_baseline', 'public.budget_proposal',
    'public.budget_seat', 'public.budget_transfer', 'public.budget_transfer_deduction', 'public.charge',
    'public.charge_participant', 'public.cloture', 'public.cloture_choix', 'public.compte', 'public.depense',
    'public.depense_part', 'public.enveloppe', 'public.facture', 'public.poche_epargne', 'public.poche_poste',
    'public.regle_partage', 'public.releve_annuel', 'public.revenu', 'public.saisie', 'public.versement_epargne'
  ]::regclass[]) t;
select private.inscrit_a_export(
  'public.nutrition_target',
  p_extra_fields => $e$pg_catalog.jsonb_build_object(
    'effective_on', (t.valid_from at time zone 'Europe/Paris')::date
  )$e$
);
select private.inscrit_a_export('public.recipe', 't.owner_household_id = (select public.current_household())');
select private.inscrit_a_export(t, $c$exists (
    select from public.recipe r
     where r.id = t.recipe_id and r.owner_household_id = (select public.current_household())
  )$c$)
  from pg_catalog.unnest(
    array['public.recipe_ingredient', 'public.recipe_step', 'public.recipe_nutrition']::regclass[]
  ) t;
select private.inscrit_a_export('public.recipe_step_dependency', $c$exists (
    select from public.recipe_step s join public.recipe r on r.id = s.recipe_id
     where s.id = t.after_id and r.owner_household_id = (select public.current_household())
  )$c$);
select private.inscrit_a_export('public.budget_advance_line', $c$exists (
    select from public.budget_advance a
     where a.id = t.advance_id and a.household_id = (select public.current_household())
  )$c$);
select private.inscrit_a_export(t, $c$exists (
    select from public.budget_bank_connection c
     where c.id = t.connection_id and c.household_id = (select public.current_household())
  )$c$)
  from pg_catalog.unnest(array['public.budget_bank_account', 'public.budget_bank_read']::regclass[]) t;
select private.inscrit_a_export('public.budget_balance', $c$exists (
    select from public.budget_bank_account a join public.budget_bank_connection c on c.id = a.connection_id
     where a.id = t.account_id and c.household_id = (select public.current_household())
  )$c$);
select private.inscrit_a_export('public.budget_month_line', $c$exists (
    select from public.budget_month m
     where m.id = t.month_id and m.household_id = (select public.current_household())
  )$c$);
select private.inscrit_a_export(
  'public.foyer_ami', '(select public.current_household()) in (t.invite_par, t.accepte_par)', '{jeton}'
);
select private.inscrit_a_export(
  'public.session_convive', '(select public.current_household()) in (t.hote_id, t.invite_id)'
);
