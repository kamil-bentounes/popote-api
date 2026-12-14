-- ═══════════════════════════════════════════════════════════════════════════
-- 0541 · APPLIQUER UN RÉGLAGE VALIDÉ (plan Foyer et réglages, G21, migration GM9 ; amendements I-A1, I-A2)
--
-- L'assistant propose un réglage dans un bloc ; rien ne s'écrit avant que la personne le valide d'un toucher. La
-- validation du bloc (G22) appelle ces deux fonctions, sous son propriétaire et sous l'identité de la personne :
--  - `private.recapitule_un_reglage(personne, action)` rend ce que le bloc affiche, en codes et en nombres :
--    `de` (la valeur d'aujourd'hui), `a` (celle demandée) et `effet` (le jour d'effet d'un objectif et s'il est le
--    premier ; pour une couleur, si un autre membre l'a déjà) ;
--  - `private.applique_un_reglage(op, action, de)` écrit l'action pour `auth.uid()`, par les fonctions des écrans
--    (`regle_mes_objectifs`, `regle_mon_push`, `regle_mes_repas_a_remplir`, `regle_la_couleur`), qui gardent leurs
--    bornes et leurs refus.
-- La liste est fermée : quatre actions (`set_goals`, `set_notification_subject`, `set_meals_to_fill`, `set_color`),
-- chacune avec ses clés exactes et leurs types ; aucune n'a de champ de personne. Tout le reste (nom du foyer,
-- appareils, mail de secours, départ, objectifs de l'autre, une clé de trop) : `action_hors_liste`.
-- L'identifiant du bloc (`op`) rend l'écriture idempotente : `private.reglage_applique` garde l'action appliquée ;
-- la même action rejouée rend `already_done`, une autre (ou celle d'une autre personne) `identifiant_deja_utilise`.
-- `de` est la précondition : si le réglage a changé entre le bloc et la validation (ou si minuit a déplacé le jour
-- d'effet d'un objectif), rien ne s'écrit et la fonction rend `reglage_change`.
-- Statuts : `ok`, `already_done`, `identifiant_deja_utilise`, `action_hors_liste`, `aucun_foyer` (tout sauf les
-- notifications), `reglage_change`, `hors_bornes`, `couleur_prise` ; un statut inattendu d'une écriture lève.
-- Verrous : pour une couleur, le foyer (`private.verrouille_mon_foyer`, comme `regle_la_couleur`) ; puis la
-- personne ; puis les lignes, sous les fonctions des écrans.
--
-- DROITS : `reglage_applique`, RLS forcée, aucun droit ; les deux fonctions, à personne (seule une fonction
-- `security definer` de la validation les appelle). Le journal part avec le compte (`private.efface_registre`).
-- COMPATIBLE avec l'appli en ligne : une table et des fonctions neuves, que rien n'appelle encore.
-- RETOUR ARRIÈRE :
--   drop function private.applique_un_reglage(uuid, jsonb, jsonb), private.recapitule_un_reglage(uuid, jsonb),
--     private.reglage_bien_forme(jsonb);
--   delete from private.efface_registre where tab = 'private.reglage_applique'::regclass;
--   drop table private.reglage_applique;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. Le journal ───────────────────────────────────────────────────────────────────────────────────────────
create table private.reglage_applique (
  op         uuid primary key,
  person_id  uuid not null references auth.users (id) on delete cascade,
  action     jsonb not null,
  applied_at timestamptz not null default now()
);
create index reglage_applique_par_personne on private.reglage_applique (person_id);
comment on table private.reglage_applique is
  'Les réglages appliqués depuis un bloc de l''assistant, par identifiant de bloc : le rejeu d''une validation'
  ' n''écrit rien deux fois. Interne.';
alter table private.reglage_applique enable row level security;
alter table private.reglage_applique force row level security;
revoke all on table private.reglage_applique from public, anon, authenticated, service_role, popote_api, popote_internal;
select private.inscrit_a_efface('private.reglage_applique', 'person_id');

-- ── 2. La liste fermée ──────────────────────────────────────────────────────────────────────────────────────
-- Les clés exactes et leurs types ; les sujets sont les mondes de l'écran Notifications (`push/types.py`, `Monde`).
create function private.reglage_bien_forme(p_action jsonb)
returns boolean
language sql immutable parallel safe security invoker set search_path = '' as $$
  select coalesce(pg_catalog.jsonb_typeof(p_action) = 'object' and (
           with cles as (
             select pg_catalog.array_agg(k order by k) as liste from pg_catalog.jsonb_object_keys(p_action) k
           )
           select case p_action ->> 'kind'
             when 'set_goals' then
               cles.liste = array['effective_from', 'energy_kcal', 'kind', 'protein_g']
               and pg_catalog.jsonb_typeof(p_action -> 'energy_kcal') = 'number'
               and pg_catalog.pg_input_is_valid(p_action ->> 'energy_kcal', 'integer')
               and pg_catalog.jsonb_typeof(p_action -> 'protein_g') = 'number'
               and pg_catalog.pg_input_is_valid(p_action ->> 'protein_g', 'integer')
               and pg_catalog.jsonb_typeof(p_action -> 'effective_from') = 'string'
               -- `date` lit aussi `today` ou `epoch` : la forme d'abord.
               and p_action ->> 'effective_from' ~ '^\d{4}-\d{2}-\d{2}$'
               and pg_catalog.pg_input_is_valid(p_action ->> 'effective_from', 'date')
             when 'set_notification_subject' then
               cles.liste = array['enabled', 'kind', 'subject']
               and p_action ->> 'subject' in ('fridge', 'week', 'budget', 'household')
               and pg_catalog.jsonb_typeof(p_action -> 'enabled') = 'boolean'
             when 'set_meals_to_fill' then
               cles.liste = array['dinner', 'kind', 'lunch']
               and pg_catalog.jsonb_typeof(p_action -> 'lunch') = 'boolean'
               and pg_catalog.jsonb_typeof(p_action -> 'dinner') = 'boolean'
             when 'set_color' then
               cles.liste = array['color_slot', 'kind']
               and pg_catalog.jsonb_typeof(p_action -> 'color_slot') = 'number'
               and pg_catalog.pg_input_is_valid(p_action ->> 'color_slot', 'integer')
             else false
           end
             from cles
         ), false)
$$;
comment on function private.reglage_bien_forme(jsonb) is
  'Vrai pour l''une des quatre actions qu''un bloc de l''assistant peut appliquer, avec ses clés exactes. Interne.';

-- ── 3. Le récapitulatif ─────────────────────────────────────────────────────────────────────────────────────
-- Pour une action bien formée. Les valeurs par défaut sont celles des écrans : un monde sans choix est allumé
-- (`MONDE_ACTIF_PAR_DEFAUT`), une personne sans réglage remplit ses soirs (0273).
create function private.recapitule_un_reglage(p_person uuid, p_action jsonb)
returns jsonb
language plpgsql stable security invoker set search_path = '' as $$
declare
  v_household uuid;
  v_maintenant timestamptz;
  v_today date;
  v_goal record;
  v_first_time boolean;
  v_meals record;
begin
  select u.household_id into v_household from public.user_profile u where u.id = p_person;
  case p_action ->> 'kind'
    when 'set_goals' then
      v_maintenant := public.maintenant();
      v_today := private.jour_de_paris(v_maintenant);
      -- Le changement en attente, s'il y en a un, est celui que le nouveau remplace (`regle_mes_objectifs`).
      select o.energy_kcal, o.protein_g into v_goal
        from private.objectif_en_attente(p_person, v_household, v_today) o;
      if not found then
        select o.energy_kcal, o.protein_g into v_goal
          from private.objectif_en_vigueur(p_person, v_household, v_today) o;
      end if;
      v_first_time := not exists (
        select 1 from public.nutrition_target t where t.user_profile_id = p_person and t.household_id = v_household
      );
      return pg_catalog.jsonb_build_object(
        'de', case when v_goal.energy_kcal is not null then
                pg_catalog.jsonb_build_object('energy_kcal', round(v_goal.energy_kcal)::int,
                                              'protein_g', round(v_goal.protein_g)::int) end,
        'a', pg_catalog.jsonb_build_object('energy_kcal', (p_action ->> 'energy_kcal')::int,
                                           'protein_g', (p_action ->> 'protein_g')::int),
        'effet', pg_catalog.jsonb_build_object('effective_from', private.jour_d_effet(v_maintenant, v_first_time),
                                               'first_time', v_first_time));
    when 'set_notification_subject' then
      return pg_catalog.jsonb_build_object(
        'de', pg_catalog.jsonb_build_object('enabled', coalesce(
                (select s.enabled from public.push_setting s
                  where s.person_id = p_person and s.world = p_action ->> 'subject'), true)),
        'a', pg_catalog.jsonb_build_object('enabled', (p_action ->> 'enabled')::boolean),
        'effet', null);
    when 'set_meals_to_fill' then
      select m.lunch, m.dinner into v_meals from public.meal_fill_setting m where m.person_id = p_person;
      return pg_catalog.jsonb_build_object(
        'de', pg_catalog.jsonb_build_object('lunch', coalesce(v_meals.lunch, false),
                                            'dinner', coalesce(v_meals.dinner, true)),
        'a', pg_catalog.jsonb_build_object('lunch', (p_action ->> 'lunch')::boolean,
                                           'dinner', (p_action ->> 'dinner')::boolean),
        'effet', null);
    when 'set_color' then
      return pg_catalog.jsonb_build_object(
        'de', pg_catalog.jsonb_build_object(
                'color_slot', (select u.color_slot from public.user_profile u where u.id = p_person)),
        'a', pg_catalog.jsonb_build_object('color_slot', (p_action ->> 'color_slot')::int),
        'effet', pg_catalog.jsonb_build_object('taken', exists (
                   select 1 from public.user_profile u
                    where u.household_id = v_household and u.id <> p_person
                      and u.color_slot = (p_action ->> 'color_slot')::int)));
  end case;
end $$;
comment on function private.recapitule_un_reglage(uuid, jsonb) is
  'Ce qu''un bloc de réglage affiche, pour une action bien formée : `de`, `a` et `effet`, en codes et en nombres.'
  ' Interne.';

-- ── 4. Appliquer ────────────────────────────────────────────────────────────────────────────────────────────
create function private.applique_un_reglage(p_op uuid, p_action jsonb, p_de jsonb)
returns jsonb
language plpgsql volatile security invoker set search_path = '' as $$
declare
  v_me constant uuid := auth.uid();
  v_kind constant text := p_action ->> 'kind';
  v_household uuid;
  v_previous private.reglage_applique;
  v_recap jsonb;
  v_status text;
begin
  if v_me is null or p_op is null then
    raise exception 'Une personne et l''identifiant du bloc sont obligatoires.' using errcode = 'invalid_parameter_value';
  end if;
  -- Ordre des verrous : le foyer (la couleur est unique dans le foyer), puis la personne, puis les lignes.
  if v_kind = 'set_color' then
    v_household := private.verrouille_mon_foyer();
  else
    v_household := public.current_household();
  end if;
  perform private.verrouille_la_personne(v_me);

  -- Le rejeu passe avant la précondition : le premier appui a changé le réglage que `de` décrit.
  select * into v_previous from private.reglage_applique r where r.op = p_op;
  if found then
    -- La même réponse que l'identifiant soit à soi ou à un autre : rien de l'autre ne fuit.
    return pg_catalog.jsonb_build_object('status', case when v_previous.person_id = v_me and v_previous.action = p_action
                                                        then 'already_done' else 'identifiant_deja_utilise' end);
  end if;
  if not private.reglage_bien_forme(p_action) then
    return pg_catalog.jsonb_build_object('status', 'action_hors_liste');
  end if;
  if v_household is null and v_kind <> 'set_notification_subject' then
    return pg_catalog.jsonb_build_object('status', 'aucun_foyer');
  end if;

  v_recap := private.recapitule_un_reglage(v_me, p_action);
  if coalesce(p_de, 'null'::jsonb) <> v_recap -> 'de'
     or (v_kind = 'set_goals' and p_action -> 'effective_from' <> v_recap #> '{effet,effective_from}') then
    return pg_catalog.jsonb_build_object('status', 'reglage_change');
  end if;

  -- L'identifiant est pris avant l'écriture : une autre personne qui le présente en même temps attend ici.
  insert into private.reglage_applique (op, person_id, action) values (p_op, v_me, p_action)
  on conflict (op) do nothing;
  if not found then
    return pg_catalog.jsonb_build_object('status', 'identifiant_deja_utilise');
  end if;

  case v_kind
    when 'set_goals' then
      select o.outcome into v_status
        from public.regle_mes_objectifs(p_op, (p_action ->> 'energy_kcal')::int, (p_action ->> 'protein_g')::int,
                                        (p_action ->> 'effective_from')::date) o;
      -- L'identifiant du bloc déjà pris par un changement écrit hors de cette fonction : rien ne s'écrit.
      v_status := case v_status when 'date_d_effet_changee' then 'reglage_change'
                                when 'already_done' then 'identifiant_deja_utilise' else v_status end;
    when 'set_notification_subject' then
      perform public.regle_mon_push(p_action ->> 'subject', (p_action ->> 'enabled')::boolean);
      v_status := 'ok';
    when 'set_meals_to_fill' then
      v_status := public.regle_mes_repas_a_remplir((p_action ->> 'lunch')::boolean,
                                                   (p_action ->> 'dinner')::boolean) ->> 'status';
    when 'set_color' then
      select c.o_status into v_status from public.regle_la_couleur(v_me, (p_action ->> 'color_slot')::int) c;
      v_status := case v_status when 'couleur_invalide' then 'hors_bornes' when 'already_done' then 'ok'
                                else v_status end;
  end case;

  if v_status is null or v_status not in ('ok', 'aucun_foyer', 'reglage_change', 'hors_bornes', 'couleur_prise',
                                          'identifiant_deja_utilise') then
    raise exception 'reglage_refuse: %', v_status using errcode = 'P0001';
  end if;
  if v_status <> 'ok' then
    delete from private.reglage_applique r where r.op = p_op;
  end if;
  return pg_catalog.jsonb_build_object('status', v_status);
end $$;
comment on function private.applique_un_reglage(uuid, jsonb, jsonb) is
  'Applique, pour la personne connectée, l''action d''un bloc de réglage validé : idempotent par l''identifiant'
  ' du bloc, refusé si le réglage a changé depuis `de`. Rend un statut, jamais une erreur de l''action. Interne.';

revoke all on function private.reglage_bien_forme(jsonb), private.recapitule_un_reglage(uuid, jsonb),
  private.applique_un_reglage(uuid, jsonb, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
