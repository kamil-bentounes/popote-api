-- ═══════════════════════════════════════════════════════════════════════════
-- 0266 · CE QUE LE FOYER APPREND (plan Cuisiner, voie recettes, R11 ; spec § 4.4, K16)
--
-- « Un pot de crème, c'est 125 g », « un oignon, c'est 110 g », « la crème, c'est celle-ci » : le foyer le dit une fois,
-- Popote ne le redemande pas, et cela se corrige en le redisant. Trois fonctions `security definer` l'écrivent pour le
-- foyer de l'appelant, jamais pour un autre ; le foyer lit ses lignes, aucun rôle de l'appli n'y écrit en direct.
--
-- Écart au plan, relu dans 0025 :
--  - `household_unit_weight` est réécrite par `tg_pesee_apprend` depuis les pesées, et son seuil ne vaut que 3 ou 5 : un
--    poids dit n'y entre pas. Il va dans `household_declared_weight`, par aliment seulement : `domain/recipes` pèse une
--    pièce par aliment, sans unité (les contenants ont leur table, 0261).
--  - `household_ingredient_resolution` rattache une ligne de recette, pas un mot : un brouillon n'a pas encore de ligne.
--    L'aliment choisi pour un mot va dans `household_term_food`, sous son nom comparable (`public.nom_comparable`).
--  - Pas d'identifiant d'opération : chaque fonction pose une valeur entière, le même appel laisse le même état.
--
-- Les bornes et la liste des contenants ne sont écrites qu'une fois, dans les tables : une fonction rend
-- `parametre_invalide` quand une contrainte refuse sa ligne. `private.poids_de_piece` dit ce que pèse une pièce pour un
-- foyer : le poids dit, sinon le poids appris par les pesées une fois actif, sinon la référence, sinon rien.
-- `public.export_my_data()` gagne les deux tables.
--
-- COMPATIBLE avec l'appli en ligne : deux tables neuves, des fonctions neuves, deux clés de plus dans l'export ; la
-- pesée et `poids_unitaire` ne changent pas.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_apprend_un_contenant(uuid, text, numeric),
-- public.cuisiner_dit_le_poids_d_une_piece(uuid, numeric), public.cuisiner_choisit_un_aliment(text, uuid),
-- private.poids_de_piece(uuid, uuid);` puis `drop table public.household_declared_weight, public.household_term_food;`
-- (ce que les foyers ont dit part avec), puis `create or replace public.export_my_data()` avec sa définition d'avant
-- cette migration, sans le dernier objet. Les poids de contenant restent dans la table de 0261.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create table public.household_declared_weight (
  household_id uuid not null references public.household (id) on delete cascade,
  food_id      uuid not null references public.food (id) on delete cascade,
  grams        numeric not null check (grams > 0 and grams <= 5000),
  updated_at   timestamptz not null default now(),
  primary key (household_id, food_id)
);
create index household_declared_weight_par_aliment on public.household_declared_weight (food_id);

create table public.household_term_food (
  household_id uuid not null references public.household (id) on delete cascade,
  term         text not null check (term = public.nom_comparable(term) and char_length(term) between 1 and 80),
  food_id      uuid not null references public.food (id) on delete cascade,
  updated_at   timestamptz not null default now(),
  primary key (household_id, term)
);
create index household_term_food_par_aliment on public.household_term_food (food_id);

alter table public.household_declared_weight enable row level security;
alter table public.household_declared_weight force row level security;
alter table public.household_term_food enable row level security;
alter table public.household_term_food force row level security;

create policy household_declared_weight_lecture on public.household_declared_weight for select to authenticated
  using (household_id = (select public.current_household()));
create policy household_term_food_lecture on public.household_term_food for select to authenticated
  using (household_id = (select public.current_household()));

revoke all on table public.household_declared_weight, public.household_term_food
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.household_declared_weight, public.household_term_food to authenticated;

-- ── Ce que le foyer dit ─────────────────────────────────────────────────────
/* Le verrou partagé de l'aliment l'empêche de disparaître entre la vérification et l'écriture : sans lui, la clé
   étrangère lèverait une erreur au lieu du statut. Deux membres qui disent deux valeurs : la dernière reste, comme une
   correction sur la fiche. */
create function public.cuisiner_apprend_un_contenant(p_food uuid, p_container text, p_grams numeric) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform 1 from public.food f where f.id = p_food for key share;
  if not found then
    return jsonb_build_object('status', 'aliment_introuvable');
  end if;
  begin
    insert into public.household_container_weight (household_id, food_id, container, grams, updated_at)
    values (v_household, p_food, p_container, p_grams, public.maintenant())
    on conflict (household_id, food_id, container) do update
      set grams = excluded.grams, updated_at = excluded.updated_at;
  exception when check_violation or not_null_violation then
    return jsonb_build_object('status', 'parametre_invalide');
  end;
  return jsonb_build_object('status', 'ok');
end $$;

create function public.cuisiner_dit_le_poids_d_une_piece(p_food uuid, p_grams numeric) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform 1 from public.food f where f.id = p_food for key share;
  if not found then
    return jsonb_build_object('status', 'aliment_introuvable');
  end if;
  begin
    insert into public.household_declared_weight (household_id, food_id, grams, updated_at)
    values (v_household, p_food, p_grams, public.maintenant())
    on conflict (household_id, food_id) do update
      set grams = excluded.grams, updated_at = excluded.updated_at;
  exception when check_violation or not_null_violation then
    return jsonb_build_object('status', 'parametre_invalide');
  end;
  return jsonb_build_object('status', 'ok');
end $$;

/* Le mot est rendu sous la forme rangée : c'est sous elle que le foyer le retrouvera. */
create function public.cuisiner_choisit_un_aliment(p_term text, p_food uuid) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_term constant text := public.nom_comparable(p_term);
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform 1 from public.food f where f.id = p_food for key share;
  if not found then
    return jsonb_build_object('status', 'aliment_introuvable');
  end if;
  begin
    insert into public.household_term_food (household_id, term, food_id, updated_at)
    values (v_household, v_term, p_food, public.maintenant())
    on conflict (household_id, term) do update
      set food_id = excluded.food_id, updated_at = excluded.updated_at;
  exception when check_violation or not_null_violation then
    return jsonb_build_object('status', 'parametre_invalide');
  end;
  return jsonb_build_object('status', 'ok', 'term', v_term);
end $$;

revoke all on function public.cuisiner_apprend_un_contenant(uuid, text, numeric),
  public.cuisiner_dit_le_poids_d_une_piece(uuid, numeric), public.cuisiner_choisit_un_aliment(text, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_apprend_un_contenant(uuid, text, numeric),
  public.cuisiner_dit_le_poids_d_une_piece(uuid, numeric), public.cuisiner_choisit_un_aliment(text, uuid)
  to authenticated;

-- ── Ce que pèse une pièce ───────────────────────────────────────────────────
/* Le foyer est explicite : les fonctions qui gardent une recette l'appellent pour le foyer qu'elles ont vérifié. Le
   dernier critère de tri rend le choix stable quand deux lignes se valent. */
create function private.poids_de_piece(p_food uuid, p_household uuid) returns numeric
language sql stable set search_path = '' as $$
  select coalesce(
    (select d.grams from public.household_declared_weight d
      where d.household_id = p_household and d.food_id = p_food),
    (select h.grams from public.household_unit_weight h
      where h.household_id = p_household and h.food_id = p_food and h.actif
      order by h.observations desc, h.unit_label limit 1),
    (select w.grams from public.unit_weight w
      where w.food_id = p_food
      order by w.confidence desc, w.id limit 1))
$$;
revoke all on function private.poids_de_piece(uuid, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── L'export ────────────────────────────────────────────────────────────────
-- Un objet de plus, joint par `||`, comme en 0261.
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text :=
    E'  ) || jsonb_build_object(\n    \'household_declared_weights\', (select coalesce(jsonb_agg(to_jsonb(d)), \'[]\'::jsonb)\n'
    || E'                            from public.household_declared_weight d, hh where d.household_id = hh.id),\n'
    || E'    \'household_term_foods\', (select coalesce(jsonb_agg(to_jsonb(t)), \'[]\'::jsonb)\n'
    || E'                            from public.household_term_food t, hh where t.household_id = hh.id)\n';
begin
  if v_corps not like '%household_term_foods%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%household_term_foods%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;
