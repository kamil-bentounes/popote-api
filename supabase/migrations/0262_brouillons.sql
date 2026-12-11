-- ═══════════════════════════════════════════════════════════════════════════
-- 0262 · LE BROUILLON D'UNE RECETTE (plan Cuisiner, voie recettes, R9a ; spec § 8.1 à § 8.4, K5, K6)
--
-- `recipe_draft` : une ligne par brouillon, son contenu lu en `jsonb` (titre, lignes, étapes, valeurs, questions ; le
-- texte source n'y est jamais). La base n'en garde que la taille et la forme d'objet : la personne peut y écrire ce
-- qu'elle veut par les fonctions, comme dans ses propres recettes, et l'API le revalide à chaque lecture. Il est à la
-- personne qui a lu, dans le foyer où elle a lu : un autre membre du foyer ne le lit pas, et la personne partie dans
-- un autre foyer ne le voit plus. Son identifiant est choisi par le client (une lecture renvoyée rejoue sous le même
-- identifiant). Il vit sept jours ; « Garder » (R9c) avancera son échéance à 24 h, le temps qu'un second appui
-- rejoue la même recette.
--
-- Aucun rôle de l'appli n'y écrit ; deux fonctions `security definer` le font :
--  - `cuisiner_ouvre_un_brouillon` prend le bail d'une lecture (90 s, plus que les 75 s d'une lecture) : un
--    identifiant neuf ouvre ; en cours dans son bail, `en_cours` ; échoué ou bail passé, la lecture reprend ; déjà lu,
--    `deja_lu` ; une autre source sous le même identifiant, ou l'identifiant d'une autre personne : `identifiant_pris`,
--    la même réponse (aucun oracle).
--  - `cuisiner_ecrit_un_brouillon` écrit le contenu à une version donnée : la lecture finie (`ready` ou `failed`), puis
--    chaque correction et chaque réponse (`ready`). La version tient la concurrence, comme `If-Match` : l'API lit le
--    brouillon, le modifie, puis l'écrit à la version lue ; le `select … for update` du plan n'est pas possible sans
--    droit d'écriture sur la table.
-- `private.cuisiner_purge_les_brouillons` efface chaque nuit les échus. `public.export_my_data()` gagne les brouillons
-- de la personne.
--
-- COMPATIBLE avec l'appli en ligne : une table neuve que rien n'appelle encore, trois fonctions neuves, une clé de
-- plus dans l'export. Aucune clé étrangère ne refuse une écriture de l'appli : une recette gardée qui disparaît laisse
-- le brouillon, une recette corrigée qui disparaît emporte sa correction.
-- RETOUR ARRIÈRE : `select cron.unschedule('recipe-draft-purge');` (si pg_cron est là), `drop function
-- private.cuisiner_purge_les_brouillons(), public.cuisiner_ecrit_un_brouillon(uuid, integer, text, jsonb),
-- public.cuisiner_ouvre_un_brouillon(uuid, text);`, `create or replace public.export_my_data()` avec sa définition
-- d'avant cette migration, sans le troisième objet, puis `drop table public.recipe_draft;` (les brouillons partent).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create table public.recipe_draft (
  id                 uuid primary key,
  household_id       uuid not null references public.household (id) on delete cascade,
  person_id          uuid not null references public.user_profile (id) on delete cascade,
  state              text not null check (state in ('reading', 'ready', 'failed', 'kept')),
  source_kind        text not null
                       check (source_kind in ('text', 'link', 'dictation', 'photo', 'manual', 'invented', 'correction')),
  content            jsonb not null default '{}'::jsonb
                       check (jsonb_typeof(content) = 'object' and octet_length(content::text) <= 204800),
  version            int not null default 1 check (version > 0),
  lease_until        timestamptz,
  kept_recipe_id     uuid references public.recipe (id) on delete set null,
  replaces_recipe_id uuid references public.recipe (id) on delete cascade,
  created_at         timestamptz not null default now(),
  expires_at         timestamptz not null default now() + interval '7 days',
  check ((state = 'reading') = (lease_until is not null))
);
-- La clé primaire est l'identifiant du client : les suppressions en cascade et la purge ont chacune leur index.
create index recipe_draft_par_personne on public.recipe_draft (person_id);
create index recipe_draft_par_foyer on public.recipe_draft (household_id);
create index recipe_draft_par_recette_gardee on public.recipe_draft (kept_recipe_id) where kept_recipe_id is not null;
create index recipe_draft_par_recette_corrigee on public.recipe_draft (replaces_recipe_id)
  where replaces_recipe_id is not null;
create index recipe_draft_par_echeance on public.recipe_draft (expires_at);

alter table public.recipe_draft enable row level security;
alter table public.recipe_draft force row level security;
create policy recipe_draft_lecture on public.recipe_draft for select to authenticated
  using (person_id = (select auth.uid()) and household_id = (select public.current_household()));

revoke all on table public.recipe_draft from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.recipe_draft to authenticated;

-- ── Ouvrir : le bail d'une lecture ──────────────────────────────────────────
/* L'insertion d'abord : deux ouvertures du même identifiant se sérialisent sur la clé primaire, et la seconde trouve
   la lecture en cours. La ligne trouvée se verrouille ; la boucle couvre la purge qui l'effacerait entre l'insertion
   refusée et le verrou.
   Un brouillon échu de la personne repart de zéro, version comprise qui continue : un `If-Match` d'avant ne vaut
   plus. Échu, il reste à elle seule jusqu'à la purge. Une correction ne s'ouvre pas ici (R9c). */
create function public.cuisiner_ouvre_un_brouillon(p_draft uuid, p_source_kind text) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_lease constant interval := interval '90 seconds';
  v_draft public.recipe_draft;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_draft is null or p_source_kind is null
     or p_source_kind not in ('text', 'link', 'dictation', 'photo', 'manual', 'invented') then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;

  loop
    insert into public.recipe_draft (id, household_id, person_id, state, source_kind, lease_until, created_at, expires_at)
    values (p_draft, v_household, v_person, 'reading', p_source_kind, v_now + v_lease, v_now, v_now + interval '7 days')
    on conflict (id) do nothing
    returning * into v_draft;
    if found then
      return jsonb_build_object('status', 'ouvert', 'version', v_draft.version);
    end if;
    select * into v_draft from public.recipe_draft where id = p_draft for update;
    exit when found;
  end loop;

  if v_draft.person_id <> v_person or v_draft.household_id <> v_household then
    return jsonb_build_object('status', 'identifiant_pris');
  end if;
  if v_draft.expires_at <= v_now then
    update public.recipe_draft
       set state = 'reading', source_kind = p_source_kind, content = '{}'::jsonb, version = version + 1,
           lease_until = v_now + v_lease, kept_recipe_id = null, replaces_recipe_id = null, created_at = v_now,
           expires_at = v_now + interval '7 days'
     where id = p_draft
    returning * into v_draft;
    return jsonb_build_object('status', 'ouvert', 'version', v_draft.version);
  end if;
  if v_draft.source_kind <> p_source_kind then
    return jsonb_build_object('status', 'identifiant_pris');
  end if;
  if v_draft.state in ('ready', 'kept') then
    return jsonb_build_object('status', 'deja_lu', 'state', v_draft.state, 'version', v_draft.version);
  end if;
  if v_draft.state = 'reading' and v_draft.lease_until > v_now then
    return jsonb_build_object('status', 'en_cours');
  end if;

  update public.recipe_draft
     set state = 'reading', content = '{}'::jsonb, version = version + 1, lease_until = v_now + v_lease
   where id = p_draft
  returning * into v_draft;
  return jsonb_build_object('status', 'ouvert', 'version', v_draft.version);
end $$;
revoke all on function public.cuisiner_ouvre_un_brouillon(uuid, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_ouvre_un_brouillon(uuid, text) to authenticated;

-- ── Écrire : une version ────────────────────────────────────────────────────
/* Une lecture finit en `ready` ou `failed` ; un brouillon lu se réécrit `ready`. Un échec se rouvre, il ne s'écrit
   pas ; un brouillon gardé ne change plus. La lecture dont le bail a été repris porte une version passée : elle
   apprend `version_perimee`. Inconnu, échu, d'une autre personne ou d'un autre foyer : la même réponse. */
create function public.cuisiner_ecrit_un_brouillon(p_draft uuid, p_version int, p_state text, p_content jsonb)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_draft public.recipe_draft;
begin
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_draft is null or p_version is null or p_state is null or p_state not in ('ready', 'failed')
     or p_content is null or jsonb_typeof(p_content) <> 'object' then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;

  select * into v_draft from public.recipe_draft
   where id = p_draft and person_id = v_person and household_id = v_household and expires_at > public.maintenant()
     for update;
  if not found then
    return jsonb_build_object('status', 'brouillon_introuvable');
  end if;
  if v_draft.version <> p_version then
    return jsonb_build_object('status', 'version_perimee', 'state', v_draft.state, 'version', v_draft.version);
  end if;
  if not (v_draft.state = 'reading' or (v_draft.state = 'ready' and p_state = 'ready')) then
    return jsonb_build_object('status', 'transition_refusee', 'state', v_draft.state, 'version', v_draft.version);
  end if;

  update public.recipe_draft
     set state = p_state, content = p_content, version = version + 1, lease_until = null
   where id = p_draft
  returning * into v_draft;
  return jsonb_build_object('status', 'ok', 'version', v_draft.version);
end $$;
revoke all on function public.cuisiner_ecrit_un_brouillon(uuid, integer, text, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_ecrit_un_brouillon(uuid, integer, text, jsonb) to authenticated;

-- ── La purge ────────────────────────────────────────────────────────────────
/* Par lots de 1000, comme `idempotence_purge` (0135) : chaque `delete` reste borné si la table a grossi. Rend le
   nombre de brouillons effacés, jamais leur contenu. L'échéance se relit sur la ligne supprimée : rouvert pendant que
   la purge attendait son verrou, un brouillon ne l'est plus, et la sous-requête, elle, ne se relit pas. */
create function private.cuisiner_purge_les_brouillons() returns integer
language plpgsql security definer set search_path = '' as $$
declare
  v_batch_size constant integer := 1000;
  v_erased integer := 0;
  v_batch integer;
begin
  loop
    delete from public.recipe_draft
     where id in (select d.id from public.recipe_draft d where d.expires_at <= now() limit v_batch_size)
       and expires_at <= now();
    get diagnostics v_batch = row_count;
    v_erased := v_erased + v_batch;
    exit when v_batch < v_batch_size;
  end loop;
  return v_erased;
end $$;
revoke all on function private.cuisiner_purge_les_brouillons()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

/* Planification gardée comme 0135 : sans `pg_cron`, la migration passe et un avertissement le dit. 03 h 23 UTC. */
do $$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    begin
      execute $q$select cron.schedule('recipe-draft-purge', '23 3 * * *',
        'select private.cuisiner_purge_les_brouillons()')$q$;
    exception when others then
      raise warning 'LA PURGE DES BROUILLONS N''EST PAS PLANIFIÉE : % (job « recipe-draft-purge »).', sqlerrm;
    end;
  else
    raise warning 'LA PURGE DES BROUILLONS N''EST PAS PLANIFIÉE : pg_cron est absent. Active-le (Database > '
      'Extensions), puis : select cron.schedule(''recipe-draft-purge'', ''23 3 * * *'', '
      '''select private.cuisiner_purge_les_brouillons()'').';
  end if;
end $$;

-- ── L'export ────────────────────────────────────────────────────────────────
-- Un troisième objet, joint par `||` comme le second (0261) : les brouillons de la personne, pas ceux du foyer.
do $migration$
declare
  v_body text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_end constant text := E'  )\n$function$';
  v_addition constant text :=
    E'  ) || jsonb_build_object(\n    \'recipe_drafts\', (select coalesce(jsonb_agg(to_jsonb(d)), \'[]\'::jsonb)\n'
    || E'                       from public.recipe_draft d, hh\n'
    || E'                      where d.household_id = hh.id and d.person_id = auth.uid())\n';
begin
  if v_body not like '%recipe_drafts%' then
    v_body := replace(v_body, v_end, v_addition || v_end);
    if v_body not like '%recipe_drafts%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_body;
  end if;
end $migration$;
