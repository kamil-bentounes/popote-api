-- ═══════════════════════════════════════════════════════════════════════════
-- 0166 · LES PROPOSITIONS ET LA BASELINE (voie Cœur C4d ; spec Budget § 12.1 ; décision D26, arbitrage B6, amendement 31)
--
-- Une fois le budget posé, tout changement qui touche aux virements (un revenu, une charge à deux, la règle de partage) est une PROPOSITION que
-- l'autre accepte ou refuse. Le dernier budget accepté par les deux (la baseline, 0162) vaut tant qu'elle est ouverte : les virements en
-- viennent, jamais du plan courant. Le changement s'écrit dans le plan, la proposition le garde en mémoire ; refuser ou retirer restaure le
-- plan depuis la baseline ; accepter fait de lui la baseline, à partir du premier virement pas encore préparé.
--
-- Une seule proposition de genre `plan` ou `review` est ouverte à la fois (`409 proposition_en_cours` pour tout autre changement) ; le reste du
-- mois (`leftover`, `leftover_rule`, C16) a son propre emplacement. Un changement qui ne modifie le virement de personne d'autre que son auteur
-- est accepté d'office. Celui qui a posé le budget peut dire le revenu de l'autre tant que l'autre ne l'a pas confirmé, sans proposition.
-- Une charge de place (« à moi », « à Léa ») ne crée jamais de proposition : aucun virement ne change.
--
-- Les fonctions de la mise en place (0158, 0159, 0162) sont redéfinies à signature égale : seule leur porte sur un plan posé change.
-- Les crochets des genres `review` et `leftover*` : `private.budget_reponse_du_point` (C9, C16).
--
-- DROITS : `select` à `authenticated` ; les fonctions publiques à `authenticated` seul ; celles de `private`, à personne.
-- COMPATIBLE avec l'appli en ligne : une table et des fonctions.
-- RETOUR ARRIÈRE : `drop table public.budget_proposal`, `drop function` des fonctions neuves, puis `create or replace` des fonctions
-- redéfinies avec leurs définitions de 0158, 0159 et 0162, et de `public.export_my_data()` (0165).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create table public.budget_proposal (
  id                 uuid primary key default gen_random_uuid(),
  household_id       uuid not null,
  kind               text not null check (kind in ('plan', 'review', 'leftover', 'leftover_rule')),
  author_seat_id     uuid not null,
  -- La version de la baseline sur laquelle la proposition s'ouvre.
  base_version       int not null check (base_version >= 1),
  changes            jsonb not null check (jsonb_typeof(changes) = 'array'),
  state              text not null default 'open' check (state in ('open', 'accepted', 'refused', 'withdrawn')),
  created_at         timestamptz not null default now(),
  answered_at        timestamptz,
  answered_by_seat_id uuid,
  -- Le premier virement pas encore préparé au moment de la réponse : il ne bouge plus ensuite.
  effective_month   date,
  constraint budget_proposal_foyer foreign key (household_id) references public.household (id) on delete cascade,
  constraint budget_proposal_auteur foreign key (author_seat_id, household_id)
    references public.budget_seat (id, household_id) on delete cascade,
  constraint budget_proposal_reponse check ((state = 'open') = (answered_at is null))
);
-- Une seule ouverte de genre `plan` ou `review` ; une seule de genre `leftover` ou `leftover_rule`.
create unique index budget_proposal_plan_ouverte on public.budget_proposal (household_id)
  where state = 'open' and kind in ('plan', 'review');
create unique index budget_proposal_reste_ouverte on public.budget_proposal (household_id)
  where state = 'open' and kind in ('leftover', 'leftover_rule');
create index budget_proposal_foyer_idx on public.budget_proposal (household_id, created_at desc);

alter table public.budget_proposal enable row level security;
alter table public.budget_proposal force row level security;
create policy budget_proposal_lecture on public.budget_proposal for select to authenticated
  using (household_id = (select public.current_household()));
revoke all on table public.budget_proposal from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.budget_proposal to authenticated;

-- Le contenu d'une proposition et son auteur ne changent plus ; seule la réponse s'écrit, une fois. Seul l'effacement d'une personne en expurge
-- les revenus.
create function private.budget_garde_la_proposition() returns trigger
language plpgsql set search_path = '' as $$
begin
  if coalesce(current_setting('popote.budget_efface', true), '') = 'on'
     and (new.id, new.household_id, new.kind, new.author_seat_id, new.base_version, new.state, new.created_at, new.answered_at)
         is not distinct from (old.id, old.household_id, old.kind, old.author_seat_id, old.base_version, old.state, old.created_at, old.answered_at) then
    return new;
  end if;
  if (new.id, new.household_id, new.kind, new.author_seat_id, new.base_version, new.changes, new.created_at)
     is distinct from (old.id, old.household_id, old.kind, old.author_seat_id, old.base_version, old.changes, old.created_at)
     or (old.state <> 'open' and new.* is distinct from old.*) then
    raise exception 'proposition_figee' using errcode = '23514';
  end if;
  return new;
end $$;
create trigger budget_proposal_garde before update on public.budget_proposal
  for each row execute function private.budget_garde_la_proposition();

-- Une place qui perd sa personne perd aussi ses revenus dans les propositions : le reste de la proposition se lit encore.
create function private.budget_efface_les_revenus_des_propositions() returns trigger
language plpgsql set search_path = '' as $$
begin
  perform pg_catalog.set_config('popote.budget_efface', 'on', true);
  update public.budget_proposal p
     set changes = (select coalesce(jsonb_agg(case when e ->> 'type' = 'income' and e ->> 'seat_id' = old.id::text
                                                   then e - 'before_cents' - 'after_cents' else e end order by rang), '[]'::jsonb)
                      from jsonb_array_elements(p.changes) with ordinality as t (e, rang))
   where p.household_id = old.household_id and p.changes @> jsonb_build_array(jsonb_build_object('type', 'income'));
  perform pg_catalog.set_config('popote.budget_efface', '', true);
  return null;
end $$;
create trigger budget_seat_efface_les_propositions after update on public.budget_seat
  for each row when (old.person_id is not null and new.person_id is null)
  execute function private.budget_efface_les_revenus_des_propositions();

-- ── Aides ───────────────────────────────────────────────────────────────────────────────────────────────
-- Les parts de chaque place pour un instantané : le total des charges à deux par mois réparti selon la règle, à l'euro supérieur. Nul quand
-- l'instantané n'a pas deux places, de règle, ou de poids.
create function private.budget_parts_du(p_instantane jsonb) returns bigint[]
language plpgsql stable set search_path = '' as $$
declare
  v_poids constant bigint[] := private.budget_poids_de(p_instantane);
  v_total constant bigint := coalesce((select sum(public.budget_mensualise((c ->> 'amount_cents')::bigint, c ->> 'period'))
                                         from jsonb_array_elements(p_instantane -> 'charges') as c), 0);
begin
  if v_poids is null or cardinality(v_poids) <> 2 or v_poids[1] + v_poids[2] <= 0 then
    return null;
  end if;
  return public.budget_repartit(v_total, v_poids, 'haut');
end $$;

create function private.budget_a_une_proposition(p_foyer uuid) returns boolean
language sql stable set search_path = '' as $$
  select exists (select 1 from public.budget_proposal where household_id = p_foyer and state = 'open' and kind in ('plan', 'review')) $$;

-- Ce qui détermine l'échéancier des charges : leur identité, leur montant, leur période et leur échéance.
create function private.budget_signature_des_charges(p_instantane jsonb) returns jsonb
language sql immutable set search_path = '' as $$
  select coalesce(jsonb_agg(jsonb_build_array(c ->> 'id', c ->> 'amount_cents', c ->> 'period', c ->> 'due_month') order by c ->> 'id'),
                  '[]'::jsonb)
    from jsonb_array_elements(p_instantane -> 'charges') as c $$;

-- Écrit le plan courant comme baseline : ce que les deux ont accepté. Jamais tant qu'une proposition de budget est ouverte : elle porte un
-- changement que l'autre n'a pas encore accepté.
create function private.budget_adopte_le_plan(p_foyer uuid) returns void
language plpgsql set search_path = '' as $$
begin
  if private.budget_a_une_proposition(p_foyer) then
    raise exception 'proposition_ouverte' using errcode = '23514';
  end if;
  insert into public.budget_plan_baseline (household_id, version, snapshot, accepted_at)
  values (p_foyer, (select version from public.budget_plan where household_id = p_foyer), private.budget_instantane(p_foyer),
          public.maintenant())
  on conflict (household_id) do update
    set version = excluded.version, snapshot = excluded.snapshot, accepted_at = excluded.accepted_at;
end $$;

-- Remet le plan comme dans la baseline : la règle, les revenus et les parts des places, les charges à deux (retirées, remises, corrigées).
create function private.budget_restaure_la_baseline(p_foyer uuid) returns void
language plpgsql set search_path = '' as $$
declare
  v_instantane constant jsonb := (select snapshot from public.budget_plan_baseline where household_id = p_foyer);
  v_avant constant text := coalesce(current_setting('popote.budget_accord', true), '');
  v_place jsonb;
  v_charge jsonb;
begin
  if v_instantane is null then
    return;
  end if;
  perform private.budget_accord(true);
  update public.budget_plan set share_rule = v_instantane ->> 'share_rule' where household_id = p_foyer;
  for v_place in select e from jsonb_array_elements(v_instantane -> 'seats') as e loop
    update public.budget_seat
       set income_cents = (v_place ->> 'income_cents')::bigint, share_bps = (v_place ->> 'share_bps')::int
     where id = (v_place ->> 'seat_id')::uuid and household_id = p_foyer;
  end loop;
  delete from public.budget_charge c
   where c.household_id = p_foyer and c.scope = 'shared'
     and not exists (select 1 from jsonb_array_elements(v_instantane -> 'charges') as e where (e ->> 'id')::uuid = c.id);
  for v_charge in select e from jsonb_array_elements(v_instantane -> 'charges') as e loop
    if exists (select 1 from public.budget_charge where id = (v_charge ->> 'id')::uuid) then
      update public.budget_charge
         set label = v_charge ->> 'label', theme = (v_charge ->> 'theme')::smallint, amount_cents = (v_charge ->> 'amount_cents')::bigint,
             period = v_charge ->> 'period', due_month = (v_charge ->> 'due_month')::smallint, nature = v_charge ->> 'nature',
             version = version + 1
       where id = (v_charge ->> 'id')::uuid and household_id = p_foyer
         and (label, theme, amount_cents, period, due_month, nature)
             is distinct from (v_charge ->> 'label', (v_charge ->> 'theme')::smallint, (v_charge ->> 'amount_cents')::bigint,
                               v_charge ->> 'period', (v_charge ->> 'due_month')::smallint, v_charge ->> 'nature');
    else
      insert into public.budget_charge (id, household_id, scope, label, code, theme, amount_cents, period, due_month, nature, natural_key, version)
      values ((v_charge ->> 'id')::uuid, p_foyer, 'shared', v_charge ->> 'label', v_charge ->> 'code', (v_charge ->> 'theme')::smallint,
              (v_charge ->> 'amount_cents')::bigint, v_charge ->> 'period', (v_charge ->> 'due_month')::smallint, v_charge ->> 'nature',
              v_charge ->> 'natural_key', (v_charge ->> 'version')::int + 1);
    end if;
  end loop;
  perform pg_catalog.set_config('popote.budget_accord', v_avant, true);
end $$;

-- Après un changement écrit dans un plan posé : accepté d'office s'il ne change le virement de personne d'autre que son auteur (mêmes
-- charges, mêmes échéances, parts de l'autre inchangées), sinon une proposition s'ouvre. `p_changes` dit ce qui change.
create function private.budget_pose_un_changement(p_foyer uuid, p_auteur uuid, p_changes jsonb) returns jsonb
language plpgsql set search_path = '' as $$
declare
  v_base constant jsonb := (select snapshot from public.budget_plan_baseline where household_id = p_foyer);
  v_courant constant jsonb := private.budget_instantane(p_foyer);
  v_avant constant bigint[] := private.budget_parts_du(v_base);
  v_apres constant bigint[] := private.budget_parts_du(v_courant);
  v_rang constant int := (select (t.rang)::int from jsonb_array_elements(v_courant -> 'seats') with ordinality as t (e, rang)
                           where (t.e ->> 'seat_id')::uuid = p_auteur);
  v_id uuid;
begin
  if v_avant is null or v_apres is null
     or (private.budget_signature_des_charges(v_base) = private.budget_signature_des_charges(v_courant)
         and not exists (select 1 from generate_subscripts(v_avant, 1) as i where i <> v_rang and v_avant[i] <> v_apres[i])) then
    perform private.budget_adopte_le_plan(p_foyer);
    return jsonb_build_object('proposal_id', null, 'auto_accepted', true);
  end if;
  insert into public.budget_proposal (household_id, kind, author_seat_id, base_version, changes)
  values (p_foyer, 'plan', p_auteur, (select version from public.budget_plan_baseline where household_id = p_foyer), p_changes)
  returning id into v_id;
  return jsonb_build_object('proposal_id', v_id, 'auto_accepted', false);
end $$;

-- La place de l'appelant dans son foyer.
create function private.budget_ma_place(p_foyer uuid, p_personne uuid) returns uuid
language sql stable set search_path = '' as $$
  select id from public.budget_seat where household_id = p_foyer and person_id = p_personne $$;

-- Le crochet des réponses aux genres `review` et `leftover*` (C9, C16).
create function private.budget_reponse_du_point(p_id uuid, p_reponse text, p_place uuid) returns jsonb
language sql set search_path = '' as $$
  select jsonb_build_object('status', 'genre_non_pris_en_charge') $$;

-- ── La mise en place sur un plan posé ───────────────────────────────────────────────────────────────────
-- Pose le revenu d'une place : sa personne toujours ; celui qui a posé le budget pour l'autre, tant qu'elle n'a rien confirmé. Sur un plan
-- posé, le revenu de l'autre ne change pas sans qu'elle l'ait accepté : une proposition, sauf quand celui qui a posé le dit pour elle.
create or replace function public.budget_pose_un_revenu(p_seat uuid, p_amount_cents bigint, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_plan public.budget_plan;
  v_place public.budget_seat;
  v_moi uuid;
  v_direct boolean := false;
  v_suite jsonb := '{}'::jsonb;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_plan from public.budget_plan where household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'sans_plan');
  end if;
  select * into v_place from public.budget_seat where id = p_seat and household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'place_inconnue');
  end if;
  if v_plan.state = 'paused' then
    return jsonb_build_object('status', 'plan_non_modifiable', 'state', v_plan.state);
  end if;
  if p_version is null or v_plan.version <> p_version then
    return jsonb_build_object('status', 'plan_perime', 'plan_version', v_plan.version);
  end if;
  if p_amount_cents is null or p_amount_cents not between 0 and 9999900 then
    return jsonb_build_object('status', 'revenu_invalide');
  end if;
  if not private.budget_peut_dire_le_revenu(v_foyer, v_place.person_id, v_place.income_confirmed_at, v_personne) then
    return jsonb_build_object('status', 'revenu_de_l_autre');
  end if;
  if v_place.income_cents is not distinct from p_amount_cents then
    return jsonb_build_object('status', 'ok', 'plan_version', v_plan.version);
  end if;
  if v_plan.state = 'posed' then
    v_moi := private.budget_ma_place(v_foyer, v_personne);
    if v_moi is null then
      return jsonb_build_object('status', 'sans_place');
    end if;
    if v_plan.share_rule = 'income' and p_amount_cents = 0
       and not exists (select 1 from public.budget_seat where household_id = v_foyer and id <> p_seat and coalesce(income_cents, 0) > 0) then
      return jsonb_build_object('status', 'regle_indisponible');
    end if;
    v_direct := v_place.person_id is distinct from v_personne and v_place.income_confirmed_at is null
                and v_plan.author_id = v_personne;
    if private.budget_a_une_proposition(v_foyer) then
      return jsonb_build_object('status', 'proposition_en_cours');
    end if;
  end if;
  update public.budget_seat set income_cents = p_amount_cents where id = p_seat;
  if v_plan.state = 'posed' then
    if v_direct then
      perform private.budget_adopte_le_plan(v_foyer);
      v_suite := jsonb_build_object('proposal_id', null);
    else
      v_suite := private.budget_pose_un_changement(v_foyer, v_moi, jsonb_build_array(jsonb_build_object(
        'type', 'income', 'seat_id', p_seat, 'before_cents', v_place.income_cents, 'after_cents', p_amount_cents)));
    end if;
  end if;
  select version into v_plan.version from public.budget_plan where household_id = v_foyer;
  return jsonb_build_object('status', 'ok', 'plan_version', v_plan.version) || v_suite;
end $$;

-- Pose une charge, ou reconnaît celle qui existe déjà. Une charge à deux sur un plan posé est une proposition.
create or replace function public.budget_pose_une_charge(p_id uuid, p_scope text, p_owner_seat uuid, p_label text, p_code text, p_theme smallint,
                                                          p_amount_cents bigint, p_period text, p_due_month smallint, p_nature text) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_plan public.budget_plan;
  v_libelle constant text := btrim(p_label);
  v_nom constant text := public.nom_comparable(btrim(p_label));
  v_refus text;
  v_existante public.budget_charge;
  v_cle text;
  v_creee public.budget_charge;
  v_moi uuid;
  v_suite jsonb := '{}'::jsonb;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_plan from public.budget_plan where household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'sans_plan');
  end if;
  if p_scope is null or p_scope not in ('shared', 'seat') or (p_scope = 'shared') <> (p_owner_seat is null) then
    return jsonb_build_object('status', 'portee_invalide');
  end if;
  if p_scope = 'seat' and not exists (select 1 from public.budget_seat where id = p_owner_seat and household_id = v_foyer) then
    return jsonb_build_object('status', 'place_inconnue');
  end if;
  if p_id is null then
    return jsonb_build_object('status', 'id_invalide');
  end if;
  v_refus := private.budget_refus_de_charge(v_libelle, p_code, p_theme, p_amount_cents, p_period, p_due_month, p_nature);
  if v_refus is not null then
    return jsonb_build_object('status', v_refus);
  end if;
  if exists (select 1 from public.budget_charge where id = p_id and household_id <> v_foyer) then
    return jsonb_build_object('status', 'conflit_de_cle');
  end if;
  select * into v_existante from public.budget_charge where id = p_id;
  if not found then
    select * into v_existante from public.budget_charge
     where household_id = v_foyer and scope = p_scope and coalesce(owner_seat_id, '00000000-0000-0000-0000-000000000000'::uuid)
           = coalesce(p_owner_seat, '00000000-0000-0000-0000-000000000000'::uuid) and public.nom_comparable(label) = v_nom
       and (code is null or p_code is null or code = p_code)
     order by created_at, id limit 1;
  end if;
  if found then
    if v_existante.amount_cents = p_amount_cents and v_existante.period = p_period
       and v_existante.due_month is not distinct from p_due_month then
      return jsonb_build_object('status', 'ok', 'outcome', 'already_exists', 'charge', private.budget_charge_en_json(v_existante));
    end if;
    return jsonb_build_object('status', 'charge_existe', 'outcome', 'exists_other_amount', 'charge', private.budget_charge_en_json(v_existante));
  end if;
  if v_plan.state = 'paused' then
    return jsonb_build_object('status', 'plan_non_modifiable', 'state', v_plan.state);
  end if;
  if p_scope = 'shared' and v_plan.state = 'posed' then
    v_moi := private.budget_ma_place(v_foyer, v_personne);
    if v_moi is null then
      return jsonb_build_object('status', 'sans_place');
    end if;
    if private.budget_a_une_proposition(v_foyer) then
      return jsonb_build_object('status', 'proposition_en_cours');
    end if;
  end if;
  v_cle := case when p_code is null then 'l:' || v_nom else 'c:' || p_code end;
  if p_code is not null and exists (
       select 1 from public.budget_charge
        where household_id = v_foyer and scope = p_scope and code = p_code
          and coalesce(owner_seat_id, '00000000-0000-0000-0000-000000000000'::uuid) = coalesce(p_owner_seat, '00000000-0000-0000-0000-000000000000'::uuid)) then
    v_cle := 'c:' || p_code || ':' || v_nom;
  end if;
  begin
    insert into public.budget_charge (id, household_id, scope, owner_seat_id, label, code, theme, amount_cents, period, due_month, nature, natural_key)
    values (p_id, v_foyer, p_scope, p_owner_seat, v_libelle, p_code, p_theme, p_amount_cents, p_period, p_due_month, p_nature, v_cle)
    returning * into v_creee;
  exception when unique_violation then
    return jsonb_build_object('status', 'conflit_de_cle');
  end;
  if p_scope = 'shared' and v_plan.state = 'posed' then
    v_suite := private.budget_pose_un_changement(v_foyer, v_moi, jsonb_build_array(jsonb_build_object(
      'type', 'charge_added', 'charge', private.budget_charge_en_json(v_creee))));
  end if;
  return jsonb_build_object('status', 'ok', 'outcome', 'created', 'charge', private.budget_charge_en_json(v_creee)) || v_suite;
end $$;

-- Corrige une charge (fusion : une clé absente ne change rien). Une charge à deux sur un plan posé : une proposition.
create or replace function public.budget_corrige_une_charge(p_id uuid, p_version int, p_changes jsonb, p_bloc uuid default null) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_plan public.budget_plan;
  v_charge public.budget_charge;
  v_nouvelle public.budget_charge;
  v_refus text;
  v_moi uuid;
  v_suite jsonb := '{}'::jsonb;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_plan from public.budget_plan where household_id = v_foyer;
  select * into v_charge from public.budget_charge where id = p_id and household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'charge_inconnue');
  end if;
  if p_changes is null or jsonb_typeof(p_changes) <> 'object' or exists (
       select 1 from jsonb_object_keys(p_changes) as k where k not in ('label', 'theme', 'amount_cents', 'period', 'due_month', 'nature')) then
    return jsonb_build_object('status', 'champ_inconnu');
  end if;
  if p_bloc is not null and v_charge.last_block_id = p_bloc then
    return jsonb_build_object('status', 'ok', 'replayed', true, 'charge', private.budget_charge_en_json(v_charge));
  end if;
  if p_version is null or v_charge.version <> p_version then
    return jsonb_build_object('status', 'charge_perimee', 'charge', private.budget_charge_en_json(v_charge));
  end if;
  if v_plan.state = 'paused' then
    return jsonb_build_object('status', 'plan_non_modifiable', 'state', v_plan.state);
  end if;
  if exists (select 1 from jsonb_each(p_changes) as e
              where (e.key in ('label', 'period', 'nature') and jsonb_typeof(e.value) <> 'string')
                 or (e.key in ('theme', 'amount_cents') and jsonb_typeof(e.value) <> 'number')
                 or (e.key = 'due_month' and jsonb_typeof(e.value) not in ('number', 'null'))) then
    return jsonb_build_object('status', 'valeur_invalide');
  end if;
  v_nouvelle := v_charge;
  begin
    if p_changes ? 'label' then v_nouvelle.label := btrim(p_changes ->> 'label'); end if;
    if p_changes ? 'theme' then v_nouvelle.theme := (p_changes ->> 'theme')::smallint; end if;
    if p_changes ? 'amount_cents' then v_nouvelle.amount_cents := (p_changes ->> 'amount_cents')::bigint; end if;
    if p_changes ? 'period' then v_nouvelle.period := p_changes ->> 'period'; end if;
    if p_changes ? 'due_month' then v_nouvelle.due_month := (p_changes ->> 'due_month')::smallint; end if;
    if p_changes ? 'nature' then v_nouvelle.nature := p_changes ->> 'nature'; end if;
  exception when others then
    return jsonb_build_object('status', 'valeur_invalide');
  end;
  if p_changes ? 'label' and exists (
       select 1 from public.budget_charge c where c.household_id = v_foyer and c.id <> p_id and c.scope = v_charge.scope
          and coalesce(c.owner_seat_id, '00000000-0000-0000-0000-000000000000'::uuid) = coalesce(v_charge.owner_seat_id, '00000000-0000-0000-0000-000000000000'::uuid)
          and public.nom_comparable(c.label) = public.nom_comparable(v_nouvelle.label)) then
    return jsonb_build_object('status', 'charge_existe');
  end if;
  if v_nouvelle.period = 'month' and not (p_changes ? 'due_month') then
    v_nouvelle.due_month := null;
  end if;
  v_refus := private.budget_refus_de_charge(v_nouvelle.label, v_nouvelle.code, v_nouvelle.theme, v_nouvelle.amount_cents, v_nouvelle.period,
                                             v_nouvelle.due_month, v_nouvelle.nature);
  if v_refus is not null then
    return jsonb_build_object('status', v_refus);
  end if;
  if (v_nouvelle.label, v_nouvelle.theme, v_nouvelle.amount_cents, v_nouvelle.period, v_nouvelle.due_month, v_nouvelle.nature)
     is not distinct from (v_charge.label, v_charge.theme, v_charge.amount_cents, v_charge.period, v_charge.due_month, v_charge.nature) then
    return jsonb_build_object('status', 'ok', 'charge', private.budget_charge_en_json(v_charge));
  end if;
  if v_charge.scope = 'shared' and v_plan.state = 'posed' then
    v_moi := private.budget_ma_place(v_foyer, v_personne);
    if v_moi is null then
      return jsonb_build_object('status', 'sans_place');
    end if;
    if private.budget_a_une_proposition(v_foyer) then
      return jsonb_build_object('status', 'proposition_en_cours');
    end if;
  end if;
  update public.budget_charge
     set label = v_nouvelle.label, theme = v_nouvelle.theme, amount_cents = v_nouvelle.amount_cents, period = v_nouvelle.period,
         due_month = v_nouvelle.due_month, nature = v_nouvelle.nature, version = version + 1, last_block_id = p_bloc
   where id = p_id returning * into v_nouvelle;
  if v_charge.scope = 'shared' and v_plan.state = 'posed' then
    v_suite := private.budget_pose_un_changement(v_foyer, v_moi, jsonb_build_array(jsonb_build_object(
      'type', 'charge_changed', 'charge_id', p_id, 'before', private.budget_charge_en_json(v_charge),
      'after', private.budget_charge_en_json(v_nouvelle))));
  end if;
  return jsonb_build_object('status', 'ok', 'charge', private.budget_charge_en_json(v_nouvelle)) || v_suite;
end $$;

-- Retire une charge. Une charge à deux sur un plan posé : une proposition.
create or replace function public.budget_retire_une_charge(p_id uuid, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_plan public.budget_plan;
  v_charge public.budget_charge;
  v_moi uuid;
  v_suite jsonb := '{}'::jsonb;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_plan from public.budget_plan where household_id = v_foyer;
  select * into v_charge from public.budget_charge where id = p_id and household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'charge_inconnue');
  end if;
  if p_version is null or v_charge.version <> p_version then
    return jsonb_build_object('status', 'charge_perimee', 'charge', private.budget_charge_en_json(v_charge));
  end if;
  if v_plan.state = 'paused' then
    return jsonb_build_object('status', 'plan_non_modifiable', 'state', v_plan.state);
  end if;
  if v_charge.scope = 'shared' and v_plan.state = 'posed' then
    v_moi := private.budget_ma_place(v_foyer, v_personne);
    if v_moi is null then
      return jsonb_build_object('status', 'sans_place');
    end if;
    if private.budget_a_une_proposition(v_foyer) then
      return jsonb_build_object('status', 'proposition_en_cours');
    end if;
  end if;
  delete from public.budget_charge where id = p_id;
  if v_charge.scope = 'shared' and v_plan.state = 'posed' then
    v_suite := private.budget_pose_un_changement(v_foyer, v_moi, jsonb_build_array(jsonb_build_object(
      'type', 'charge_removed', 'charge', private.budget_charge_en_json(v_charge))));
  end if;
  return jsonb_build_object('status', 'ok') || v_suite;
end $$;

-- Choisit la règle de partage : dans le brouillon, directement ; sur un plan posé, une proposition.
create or replace function public.budget_choisit_le_partage(p_version int, p_rule text, p_custom_bps int default null) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_plan public.budget_plan;
  v_places public.budget_seat[];
  v_bps int[];
  v_moi uuid;
  v_avant jsonb;
  v_suite jsonb := '{}'::jsonb;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_plan from public.budget_plan where household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'sans_plan');
  end if;
  if p_rule is null or p_rule not in ('income', 'half', 'custom') then
    return jsonb_build_object('status', 'regle_invalide');
  end if;
  if v_plan.state = 'paused' then
    return jsonb_build_object('status', 'plan_non_modifiable', 'state', v_plan.state);
  end if;
  if p_version is null or v_plan.version <> p_version then
    return jsonb_build_object('status', 'plan_perime', 'plan_version', v_plan.version);
  end if;
  v_places := array(select s from public.budget_seat s where s.household_id = v_foyer order by s.slot);
  if cardinality(v_places) <> 2 then
    return jsonb_build_object('status', 'place_de_l_autre_manquante');
  end if;
  if p_rule = 'income' and coalesce(v_places[1].income_cents, 0) + coalesce(v_places[2].income_cents, 0) = 0 then
    return jsonb_build_object('status', 'regle_indisponible');
  end if;
  if p_rule = 'custom' then
    if p_custom_bps is null or p_custom_bps not between 0 and 10000 then
      return jsonb_build_object('status', 'parts_invalides');
    end if;
    v_bps := array[p_custom_bps, 10000 - p_custom_bps];
  else
    v_bps := array[null, null]::int[];
  end if;
  if v_plan.state = 'posed' then
    v_moi := private.budget_ma_place(v_foyer, v_personne);
    if v_moi is null then
      return jsonb_build_object('status', 'sans_place');
    end if;
    if v_plan.share_rule is not distinct from p_rule and v_places[1].share_bps is not distinct from v_bps[1] then
      return jsonb_build_object('status', 'ok', 'share_rule', p_rule, 'plan_version', v_plan.version);
    end if;
    if private.budget_a_une_proposition(v_foyer) then
      return jsonb_build_object('status', 'proposition_en_cours');
    end if;
    v_avant := jsonb_build_object('rule', v_plan.share_rule, 'custom_bps', v_places[1].share_bps);
  end if;
  update public.budget_plan set share_rule = p_rule where household_id = v_foyer;
  update public.budget_seat set share_bps = v_bps[slot] where household_id = v_foyer and share_bps is distinct from v_bps[slot];
  if v_plan.state = 'posed' then
    v_suite := private.budget_pose_un_changement(v_foyer, v_moi, jsonb_build_array(jsonb_build_object(
      'type', 'share_rule', 'before', v_avant, 'after', jsonb_build_object('rule', p_rule, 'custom_bps', v_bps[1]))));
  end if;
  select version into v_plan.version from public.budget_plan where household_id = v_foyer;
  return jsonb_build_object('status', 'ok', 'share_rule', p_rule, 'plan_version', v_plan.version) || v_suite;
end $$;

-- « D'accord » de l'autre, la première fois seulement. Tant qu'une proposition de budget est ouverte, elle se règle d'abord : sa réponse
-- vaut accord.
create or replace function public.budget_accepte(p_plan_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_plan public.budget_plan;
  v_place public.budget_seat;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_plan from public.budget_plan where household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'sans_plan');
  end if;
  select * into v_place from public.budget_seat where person_id = v_personne and household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'sans_place');
  end if;
  if v_place.income_confirmed_at is not null and v_place.share_accepted_at is not null then
    return jsonb_build_object('status', 'ok', 'already_accepted', true, 'transfers_from', v_plan.transfers_from);
  end if;
  if v_plan.state <> 'posed' then
    return jsonb_build_object('status', 'plan_non_pose', 'state', v_plan.state);
  end if;
  if private.budget_a_une_proposition(v_foyer) then
    return jsonb_build_object('status', 'proposition_en_cours');
  end if;
  if p_plan_version is null or v_plan.version <> p_plan_version then
    return jsonb_build_object('status', 'plan_perime', 'plan_version', v_plan.version);
  end if;
  if v_plan.share_rule is null or exists (select 1 from public.budget_seat where household_id = v_foyer and income_cents is null) then
    return jsonb_build_object('status', 'plan_incomplet');
  end if;
  perform private.budget_accord(true);
  update public.budget_seat
     set income_confirmed_at = coalesce(income_confirmed_at, public.maintenant()),
         share_accepted_at = coalesce(share_accepted_at, public.maintenant())
   where id = v_place.id;
  perform private.budget_accord(false);
  if exists (select 1 from public.budget_seat where household_id = v_foyer and id <> v_place.id and share_accepted_at is not null) then
    perform private.budget_decale_le_debut(v_foyer, (public.budget_mois_courant() + interval '1 month')::date);
  end if;
  update public.budget_plan set accepted_version = p_plan_version where household_id = v_foyer
     and coalesce(accepted_version, 0) <= p_plan_version;
  perform private.budget_adopte_le_plan(v_foyer);
  select * into v_plan from public.budget_plan where household_id = v_foyer;
  return jsonb_build_object('status', 'ok', 'already_accepted', false, 'transfers_from', v_plan.transfers_from);
end $$;

-- ── Répondre, retirer, lire ─────────────────────────────────────────────────────────────────────────────
-- Seul l'autre répond. `accept` : le plan devient la baseline, effet à partir du premier virement pas encore préparé ; la réponse vaut
-- « D'accord » pour qui ne l'avait pas encore donné, et pour l'auteur de la proposition. `refuse` : le plan revient à la baseline.
create function public.budget_repond_a_une_proposition(p_id uuid, p_answer text) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_proposition public.budget_proposal;
  v_moi uuid;
  v_premier_accord boolean;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_answer is null or p_answer not in ('accept', 'refuse') then
    return jsonb_build_object('status', 'reponse_invalide');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_proposition from public.budget_proposal where id = p_id and household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'proposition_inconnue');
  end if;
  v_moi := private.budget_ma_place(v_foyer, v_personne);
  if v_moi is null then
    return jsonb_build_object('status', 'sans_place');
  end if;
  if v_moi = v_proposition.author_seat_id then
    return jsonb_build_object('status', 'auteur_ne_repond_pas');
  end if;
  if v_proposition.state <> 'open' then
    if v_proposition.state = (select case p_answer when 'accept' then 'accepted' else 'refused' end) then
      return jsonb_build_object('status', 'ok', 'state', v_proposition.state, 'replayed', true);
    end if;
    return jsonb_build_object('status', 'proposition_close', 'state', v_proposition.state);
  end if;
  if v_proposition.kind <> 'plan' then
    return private.budget_reponse_du_point(p_id, p_answer, v_moi);
  end if;
  if (select state from public.budget_plan where household_id = v_foyer) <> 'posed' then
    return jsonb_build_object('status', 'plan_non_pose');
  end if;
  if p_answer = 'accept' then
    v_premier_accord := exists (select 1 from public.budget_seat
                                 where id in (v_moi, v_proposition.author_seat_id) and person_id is not null
                                   and (income_confirmed_at is null or share_accepted_at is null));
    perform private.budget_accord(true);
    update public.budget_seat
       set income_confirmed_at = coalesce(income_confirmed_at, public.maintenant()),
           share_accepted_at = coalesce(share_accepted_at, public.maintenant())
     where id in (v_moi, v_proposition.author_seat_id) and person_id is not null;
    perform private.budget_accord(false);
    update public.budget_plan set accepted_version = version where household_id = v_foyer;
    if v_premier_accord then
      perform private.budget_decale_le_debut(v_foyer, (public.budget_mois_courant() + interval '1 month')::date);
    end if;
    update public.budget_proposal set state = 'accepted', answered_at = public.maintenant(), answered_by_seat_id = v_moi,
           effective_month = private.budget_mois_d_effet(v_foyer) where id = p_id;
    perform private.budget_adopte_le_plan(v_foyer);
    return jsonb_build_object('status', 'ok', 'state', 'accepted');
  end if;
  perform private.budget_restaure_la_baseline(v_foyer);
  update public.budget_proposal set state = 'refused', answered_at = public.maintenant(), answered_by_seat_id = v_moi,
         effective_month = private.budget_mois_d_effet(v_foyer) where id = p_id;
  return jsonb_build_object('status', 'ok', 'state', 'refused');
end $$;

-- Seul l'auteur retire sa proposition ; le plan revient à la baseline.
create function public.budget_retire_une_proposition(p_id uuid) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_proposition public.budget_proposal;
  v_moi uuid;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_proposition from public.budget_proposal where id = p_id and household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'proposition_inconnue');
  end if;
  v_moi := private.budget_ma_place(v_foyer, v_personne);
  if v_moi is distinct from v_proposition.author_seat_id then
    return jsonb_build_object('status', 'seul_l_auteur_retire');
  end if;
  if v_proposition.state = 'withdrawn' then
    return jsonb_build_object('status', 'ok', 'state', 'withdrawn', 'replayed', true);
  end if;
  if v_proposition.state <> 'open' then
    return jsonb_build_object('status', 'proposition_close', 'state', v_proposition.state);
  end if;
  if v_proposition.kind = 'plan' then
    if (select state from public.budget_plan where household_id = v_foyer) <> 'posed' then
      return jsonb_build_object('status', 'plan_non_pose');
    end if;
    perform private.budget_restaure_la_baseline(v_foyer);
  end if;
  update public.budget_proposal set state = 'withdrawn', answered_at = public.maintenant(), answered_by_seat_id = v_moi,
         effective_month = private.budget_mois_d_effet(v_foyer) where id = p_id;
  return jsonb_build_object('status', 'ok', 'state', 'withdrawn');
end $$;

-- Le premier virement pas encore préparé : celui où un changement accepté maintenant vaudrait. Tant qu'une place n'a pas dit son premier
-- « D'accord », le budget ne commence qu'au mois qui suit l'accord.
create function private.budget_mois_d_effet(p_foyer uuid) returns date
language sql stable set search_path = '' as $$
  select case when exists (select 1 from public.budget_seat s where s.household_id = p_foyer and s.person_id is not null
                              and (s.income_confirmed_at is null or s.share_accepted_at is null))
              then greatest(prochain, (public.budget_mois_courant() + interval '1 month')::date) else prochain end
    from (select greatest(coalesce((select (max(m.month) + interval '1 month')::date from public.budget_month m
                                     where m.household_id = p_foyer and m.prepared_at is not null),
                                   (select p.transfers_from from public.budget_plan p where p.household_id = p_foyer)),
                          (select p.transfers_from from public.budget_plan p where p.household_id = p_foyer)) as prochain) as t $$;

-- Une proposition telle que le foyer la lit : ce qui change, par qui, et les virements d'aujourd'hui et ceux que la proposition donnerait à
-- partir du premier mois pas encore préparé.
create function private.budget_proposition_en_json(p_proposition public.budget_proposal, p_moi uuid) returns jsonb
language plpgsql stable set search_path = '' as $$
declare
  v_plan public.budget_plan;
  v_base jsonb;
  v_effet date;
  v_ouverte constant boolean := p_proposition.state = 'open';
begin
  select * into v_plan from public.budget_plan where household_id = p_proposition.household_id;
  select snapshot into v_base from public.budget_plan_baseline where household_id = p_proposition.household_id;
  v_effet := coalesce(p_proposition.effective_month, private.budget_mois_d_effet(p_proposition.household_id));
  return jsonb_build_object(
    'id', p_proposition.id, 'kind', p_proposition.kind, 'state', p_proposition.state,
    'author_seat_id', p_proposition.author_seat_id,
    'author_name', (select coalesce(u.display_name, s.display_name) from public.budget_seat s
                      left join public.user_profile u on u.id = s.person_id where s.id = p_proposition.author_seat_id),
    'i_am_author', p_moi is not distinct from p_proposition.author_seat_id,
    'created_at', p_proposition.created_at, 'answered_at', p_proposition.answered_at,
    'changes', p_proposition.changes, 'effective_month', v_effet,
    'current_transfers', case when v_ouverte and v_base is not null and jsonb_array_length(v_base -> 'seats') = 2
                              then private.budget_prevision(p_proposition.household_id, v_effet, v_base) else '[]'::jsonb end,
    'new_transfers', case when v_ouverte and p_proposition.kind = 'plan' and v_base is not null
                               and jsonb_array_length(v_base -> 'seats') = 2
                          then private.budget_prevision(p_proposition.household_id, v_effet,
                                                         private.budget_instantane(p_proposition.household_id))
                          else '[]'::jsonb end);
end $$;

-- La proposition de budget ouverte, et la dernière réponse (« Léa a dit non »).
create function public.budget_proposition_courante() returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_moi uuid;
  v_ouverte public.budget_proposal;
  v_derniere public.budget_proposal;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  v_moi := private.budget_ma_place(v_foyer, v_personne);
  select * into v_ouverte from public.budget_proposal
   where household_id = v_foyer and state = 'open' and kind in ('plan', 'review');
  select * into v_derniere from public.budget_proposal
   where household_id = v_foyer and kind in ('plan', 'review') and state <> 'open'
   order by answered_at desc, created_at desc limit 1;
  return jsonb_build_object(
    'status', 'ok',
    'proposal', case when v_ouverte.id is null then null else private.budget_proposition_en_json(v_ouverte, v_moi) end,
    'last_answered', case when v_derniere.id is null then null else private.budget_proposition_en_json(v_derniere, v_moi) end);
end $$;

-- ── L'export de la personne connaît les propositions ────────────────────────────────────────────────────
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text :=
    E'    ,\n    \'budget_proposals\', (select coalesce(jsonb_agg(to_jsonb(p)), \'[]\'::jsonb)\n'
    || E'                            from public.budget_proposal p, hh where p.household_id = hh.id)\n';
begin
  if v_corps not like '%budget_proposals%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%budget_proposals%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;

revoke all on function private.budget_garde_la_proposition(), private.budget_mois_d_effet(uuid), private.budget_efface_les_revenus_des_propositions(), private.budget_parts_du(jsonb), private.budget_a_une_proposition(uuid),
  private.budget_signature_des_charges(jsonb), private.budget_adopte_le_plan(uuid), private.budget_restaure_la_baseline(uuid),
  private.budget_pose_un_changement(uuid, uuid, jsonb), private.budget_ma_place(uuid, uuid),
  private.budget_reponse_du_point(uuid, text, uuid), private.budget_proposition_en_json(public.budget_proposal, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.budget_repond_a_une_proposition(uuid, text), public.budget_retire_une_proposition(uuid),
  public.budget_proposition_courante()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_repond_a_une_proposition(uuid, text), public.budget_retire_une_proposition(uuid),
  public.budget_proposition_courante() to authenticated;
revoke all on function public.budget_pose_un_revenu(uuid, bigint, int),
  public.budget_pose_une_charge(uuid, text, uuid, text, text, smallint, bigint, text, smallint, text),
  public.budget_corrige_une_charge(uuid, int, jsonb, uuid), public.budget_retire_une_charge(uuid, int),
  public.budget_choisit_le_partage(int, text, int), public.budget_accepte(int)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_pose_un_revenu(uuid, bigint, int),
  public.budget_pose_une_charge(uuid, text, uuid, text, text, smallint, bigint, text, smallint, text),
  public.budget_corrige_une_charge(uuid, int, jsonb, uuid), public.budget_retire_une_charge(uuid, int),
  public.budget_choisit_le_partage(int, text, int), public.budget_accepte(int)
  to authenticated;
