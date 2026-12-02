-- ═══════════════════════════════════════════════════════════════════════════
-- 0170 · LES RÈGLES RETENUES DU CLASSEMENT (voie Cœur C6a ; spec Budget § 8 ; décisions D10, D31, D40 ; routes B7 « Ce que j'ai retenu »)
--
-- Une règle dit : « un libellé qui contient ce motif se range là ». Le motif est le libellé normalisé (minuscules, sans accents, sans ce qui
-- change d'une fois à l'autre : `domain/budget/classement.py`) ; la cible est un poste, une charge fixe, un virement attendu ou une étiquette
-- sans charge. Une règle ne se corrige pas : on la retire, ou on la remplace (même motif, nouvelle cible). Elle naît d'une correction de la
-- personne, de l'historique de la mise en place ou, un jour, du classement par un modèle (C6b, fermé par défaut).
-- Un motif est une donnée : jamais interprété, jamais journalisé.
--
-- Cette migration ne touche pas `budget_operation` (tâche K5) : les colonnes de classement, le rangement et les routes des opérations viennent
-- avec elle. Ici : la table, la fonction qui retient une règle (privée : les corrections de C6 l'appelleront), et le retrait.
--
-- DROITS : `select` à `authenticated` (tout le foyer lit tout) ; `public.budget_oublie_une_regle` à `authenticated` seul ; `private.*` à personne.
-- COMPATIBLE avec l'appli en ligne : une table et des fonctions neuves ; `public.export_my_data()` gagne une clé.
-- RETOUR ARRIÈRE : `drop table public.budget_label_rule`, `drop function` des trois fonctions ci-dessous, puis `create or replace
-- public.export_my_data()` avec la définition de 0166.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create table public.budget_label_rule (
  id           uuid primary key default gen_random_uuid(),
  household_id uuid not null references public.household (id) on delete cascade,
  -- Le libellé normalisé : des mots en minuscules sans accent, séparés par une espace.
  pattern      text not null check (char_length(pattern) between 3 and 60 and pattern ~ '^[a-z0-9]+( [a-z0-9]+)*$'),
  target_kind  text not null check (target_kind in ('post', 'fixed', 'transfer', 'advance_refund', 'not_shared', 'other')),
  -- Un poste ou une charge fixe ; la règle disparaît avec la charge.
  charge_id    uuid references public.budget_charge (id) on delete cascade,
  -- Un virement attendu : la place dont c'est le virement.
  seat_id      uuid references public.budget_seat (id) on delete cascade,
  source       text not null default 'correction' check (source in ('history', 'correction', 'model')),
  created_by   uuid references public.user_profile (id) on delete set null,
  created_at   timestamptz not null default now(),
  constraint budget_label_rule_unique unique (household_id, pattern),
  constraint budget_label_rule_charge check ((target_kind in ('post', 'fixed')) = (charge_id is not null)),
  constraint budget_label_rule_place check ((target_kind = 'transfer') = (seat_id is not null))
);
create index budget_label_rule_charge_idx on public.budget_label_rule (charge_id) where charge_id is not null;
create index budget_label_rule_place_idx on public.budget_label_rule (seat_id) where seat_id is not null;
create index budget_label_rule_foyer_idx on public.budget_label_rule (household_id, created_at desc, id desc);

alter table public.budget_label_rule enable row level security;
alter table public.budget_label_rule force row level security;
create policy budget_label_rule_lecture on public.budget_label_rule for select to authenticated
  using (household_id = (select public.current_household()));
revoke all on table public.budget_label_rule from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.budget_label_rule to authenticated;

-- Une règle ne se réécrit pas : retenir le même motif la remplace (suppression puis insertion). Seule exception : son auteur disparaît
-- (la clé étrangère met `created_by` à nul), le reste de la règle servant encore au foyer.
create function private.budget_garde_la_regle() returns trigger
language plpgsql set search_path = '' as $$
begin
  if new.created_by is null and old.created_by is not null
     and (new.id, new.household_id, new.pattern, new.target_kind, new.charge_id, new.seat_id, new.source, new.created_at)
         is not distinct from (old.id, old.household_id, old.pattern, old.target_kind, old.charge_id, old.seat_id, old.source, old.created_at) then
    return new;
  end if;
  raise exception 'regle_figee' using errcode = '23514';
end $$;
create trigger budget_label_rule_garde before update on public.budget_label_rule
  for each row execute function private.budget_garde_la_regle();

-- Retient une règle pour un foyer : le motif vient de `domain/budget/classement.py`. La charge d'un poste est un poste du foyer, celle d'une
-- charge fixe une charge fixe à deux ; une place est une place du foyer. Un foyer en retient 500 au plus. Rend l'identifiant de la règle.
create function private.budget_retient_une_regle(p_foyer uuid, p_motif text, p_cible text, p_charge uuid, p_place uuid, p_source text,
                                                 p_auteur uuid) returns uuid
language plpgsql set search_path = '' as $$
declare
  v_id uuid;
begin
  perform public.verrou_du_foyer(p_foyer);
  -- Le motif est vérifié ici : un `check` violé mettrait la ligne (le libellé) dans le message de Postgres.
  if p_motif is null or char_length(p_motif) not between 3 and 60 or p_motif !~ '^[a-z0-9]+( [a-z0-9]+)*$' then
    raise exception 'regle_motif_invalide' using errcode = '23514';
  end if;
  if p_cible in ('post', 'fixed') and not exists (
       select 1 from public.budget_charge c
        where c.id = p_charge and c.household_id = p_foyer and c.scope = 'shared'
          and c.nature = case p_cible when 'post' then 'post' else 'fixed' end) then
    raise exception 'regle_charge_inconnue' using errcode = '23514';
  end if;
  if p_cible = 'transfer' and not exists (select 1 from public.budget_seat s where s.id = p_place and s.household_id = p_foyer) then
    raise exception 'regle_place_inconnue' using errcode = '23514';
  end if;
  delete from public.budget_label_rule where household_id = p_foyer and pattern = p_motif;
  if (select count(*) from public.budget_label_rule where household_id = p_foyer) >= 500 then
    raise exception 'trop_de_regles' using errcode = '23514';
  end if;
  insert into public.budget_label_rule (household_id, pattern, target_kind, charge_id, seat_id, source, created_by)
  values (p_foyer, p_motif, p_cible, case when p_cible in ('post', 'fixed') then p_charge end,
          case when p_cible = 'transfer' then p_place end, p_source, p_auteur)
  returning id into v_id;
  return v_id;
end $$;

-- Retire une règle du foyer de l'appelant (« Ce que j'ai retenu »). Une règle d'un autre foyer est introuvable.
create function public.budget_oublie_une_regle(p_id uuid) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_foyer constant uuid := public.current_household();
begin
  if auth.uid() is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  delete from public.budget_label_rule where id = p_id and household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'regle_introuvable');
  end if;
  return jsonb_build_object('status', 'ok');
end $$;

-- ── L'export de la personne connaît les règles ──────────────────────────────────────────────────────────
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text :=
    E'    ,\n    \'budget_label_rules\', (select coalesce(jsonb_agg(to_jsonb(r)), \'[]\'::jsonb)\n'
    || E'                            from public.budget_label_rule r, hh where r.household_id = hh.id)\n';
begin
  if v_corps not like '%budget_label_rules%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%budget_label_rules%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;

revoke all on function private.budget_garde_la_regle(), private.budget_retient_une_regle(uuid, text, text, uuid, uuid, text, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.budget_oublie_une_regle(uuid) from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_oublie_une_regle(uuid) to authenticated;
