-- ═══════════════════════════════════════════════════════════════════════════
-- 0185 · QUITTER LE FOYER : LA FONCTION, LA SORTIE, LE RETOUR, LES POLITIQUES SANS FOYER
--        (0.4ter F3b ; décisions du 13/11 : compte gardé 30 jours ; C2 à C6, C10, C13, C19, C20)
--
-- Une personne quitte le foyer d'un seul appel. Elle perd son profil, garde son compte, ses sessions, ses codes et ses
-- clés 30 jours (720 heures) : elle reste connectée, sans accès au foyer, et lit la copie de ses données.
--  - `public.quitte_le_foyer()` : verrous du foyer, de l'invitation du foyer, de la personne (l'ordre de S14) ; relit
--    le profil sous eux ; refuse si elle est seule (`seule_dans_le_foyer` : elle supprime son compte) ; pose la ligne de
--    départ et range sa copie (0184), révoque ses liens, sort du foyer (`sort_du_foyer`, C19 : rien n'y est réécrit),
--    efface ses clés d'idempotence, met en file le mail « départ de l'autre » pour la personne restée (7 jours),
--    écrit `foyer_quitte`. Le rôle de responsable passe par le déclencheur de F2 (`role_transfere`).
--  - `public.ma_sortie()` : sa ligne de départ ; le prénom de la personne restée se lit à la volée (nul si elle a
--    disparu).
--  - `private.tg_profil_avant_insertion()` redéfinie (même déclencheur, pas un second) : un profil recréé par
--    n'importe quel chemin (acceptation, Edge Function, `create_household`) efface la ligne de départ et sa copie,
--    sous le verrou de la personne : il se sérialise avec l'effacement quotidien (F8).
--  - Sans foyer, plus rien du foyer quitté (C4) : ses lignes y gardent son identifiant. Trois politiques ne passaient
--    pas par le foyer : `versement_epargne_delete` (une personne partie effaçait ses versements de l'ancien foyer),
--    `versement_epargne_update` (même USING, fermé par sa seule vérification) et `arc_corrigible` (le catalogue) ; les
--    quatre politiques de mise à jour du catalogue (C13, C20) acceptaient toute personne authentifiée sans foyer. Le
--    catalogue reste lisible, il n'est plus modifiable sans foyer.
--  - `public.tg_recipe_proprietaire()` redéfinie (bug de 0036) : elle refusait la mise à nul de `recipe.created_by` par
--    la clé étrangère quand le profil de l'auteure part ; le départ et l'effacement d'une auteure échouaient.
--  - Type d'événement `foyer_quitte`. La liste de la contrainte est LUE puis complétée, comme en 0203 : sur l'essai et
--    en prod, cette migration passe après d'autres piles (0200 à 0203) qui y ont ajouté leurs types.
--
-- DROITS : les deux fonctions publiques, `execute` à `authenticated` seul ; les fonctions des déclencheurs, à personne.
--
-- COMPATIBLE avec l'appli en ligne : deux fonctions neuves ; le déclencheur garde son effet pour qui n'a pas de ligne
-- de départ ; la garde des recettes n'accepte de plus que ce que la clé étrangère écrit ; les politiques ne changent rien
-- pour une personne qui a un profil (ses versements sont tous dans son foyer) ; le CHECK est élargi.
--
-- RETOUR ARRIÈRE (d'abord le code qui appelle ces fonctions : F4, F5, F6) :
--   drop function public.quitte_le_foyer(), public.ma_sortie();
--   redéfinir private.tg_profil_avant_insertion() avec le corps de 0182, public.arc_corrigible(uuid, uuid) avec celui
--   de son origine et public.tg_recipe_proprietaire() avec celui de 0036 (puis `grant execute … to public`) ;
--   rétablir les USING et WITH CHECK d'avant des politiques recipe_update, recipe_ingredient_update,
--   recipe_step_update, recipe_nutrition_update (`owner_household_id is null or … = current_household()`),
--   versement_epargne_delete et versement_epargne_update (USING `user_profile_id = auth.uid()`) ;
--   le CHECK de security_event SANS 'foyer_quitte' seulement après avoir effacé ces lignes du journal.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. Le journal : `foyer_quitte` ──────────────────────────────────────────
do $migration$
declare
  v_definition text;
  v_types text[];
  v_manquants text[];
begin
  select pg_catalog.pg_get_constraintdef(c.oid) into strict v_definition
    from pg_catalog.pg_constraint c
   where c.conrelid = 'public.security_event'::regclass and c.conname = 'security_event_kind_check';
  select pg_catalog.array_agg(t.m[1] order by t.n) into v_types
    from pg_catalog.regexp_matches(v_definition, '''([a-z_]+)''::text', 'g') with ordinality as t (m, n);
  -- Un type que le motif ne lirait pas serait retiré de la contrainte en silence : on s'arrête plutôt.
  if pg_catalog.cardinality(v_types) is distinct from
     (select pg_catalog.count(*) from pg_catalog.regexp_matches(v_definition, '''::text', 'g'))::int then
    raise exception 'security_event_kind_check : un type n''a pas été lu';
  end if;
  v_manquants := array(select t from pg_catalog.unnest(array['foyer_quitte']) as t
                        where not t = any (v_types));
  if pg_catalog.cardinality(v_manquants) > 0 then
    execute pg_catalog.format(
      'alter table public.security_event drop constraint security_event_kind_check,'
      ' add constraint security_event_kind_check check (kind in (%s)) not valid',
      (select pg_catalog.string_agg(pg_catalog.quote_literal(t), ', ')
         from pg_catalog.unnest(v_types || v_manquants) as t));
  end if;
end $migration$;
alter table public.security_event validate constraint security_event_kind_check;

-- ── 2. Quitter le foyer ─────────────────────────────────────────────────────
/* La ligne de départ se pose avant la copie (la copie la référence) et avant la sortie (`export_de_la_personne` lit le
   profil). La clé du mail porte la personne destinataire, la personne partie et l'instant du départ : un départ, un
   mail, et deux départs de la même personne (partie, revenue, repartie) deux mails. */
create or replace function public.quitte_le_foyer()
returns table (
  issue text,
  scheduled_deletion_at timestamptz,
  left_at timestamptz,
  restant_id uuid,
  partant_first_name text,
  etait_owner boolean
)
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_uid uuid := auth.uid();
  v_hh uuid;
  v_profil public.user_profile%rowtype;
  v_restant uuid;
  v_left_at timestamptz := pg_catalog.now();
  v_echeance timestamptz := pg_catalog.now() + interval '720 hours';
begin
  if v_uid is null then
    raise exception 'non authentifié' using errcode = 'insufficient_privilege';
  end if;
  select p.household_id into v_hh from public.user_profile p where p.id = v_uid;
  if not found then
    return query select 'aucun_foyer', null::timestamptz, null::timestamptz, null::uuid, null::text, null::boolean;
    return;
  end if;

  perform public.verrou_du_foyer(v_hh);
  perform pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtext('invitation'), pg_catalog.hashtext(v_hh::text));
  perform private.verrouille_la_personne(v_uid);
  -- Sous les verrous : un départ concurrent a pu la sortir ; un foyer changé aurait formé un autre ordre de verrous.
  select * into v_profil from public.user_profile p where p.id = v_uid;
  if not found then
    return query select 'aucun_foyer', null::timestamptz, null::timestamptz, null::uuid, null::text, null::boolean;
    return;
  end if;
  if v_profil.household_id is distinct from v_hh then
    raise exception 'Le foyer de la personne a changé pendant son départ.' using errcode = '40001';
  end if;

  select p.id into v_restant
    from public.user_profile p
   where p.household_id = v_hh and p.id <> v_uid
   order by p.role = 'owner' desc, p.created_at, p.id
   limit 1;
  if v_restant is null then
    return query select 'seule_dans_le_foyer', null::timestamptz, null::timestamptz, null::uuid, null::text,
                        null::boolean;
    return;
  end if;

  insert into public.account_departure (person_id, first_name, left_at, scheduled_deletion_at, other_member_id,
                                        left_reason)
  values (v_uid, v_profil.display_name, v_left_at, v_echeance, v_restant, 'left');
  insert into public.account_departure_archive (person_id, section, seq, payload)
  select v_uid, e.section, e.seq, e.payload from private.export_de_la_personne(v_uid) e;

  perform private.revoque_les_liens_de(v_uid);
  perform private.sort_du_foyer(v_uid);
  delete from public.idempotency_key k where k.person_id = v_uid;

  perform private.met_en_file(
    'depart_de_l_autre', v_restant, array[v_uid], pg_catalog.jsonb_build_object('prenom_parti', v_profil.display_name),
    pg_catalog.concat_ws(':', v_restant, v_uid, (extract(epoch from v_left_at) * 1000000)::bigint),
    v_left_at + interval '7 days');
  perform private.ecrit_evenement('foyer_quitte', v_uid, null, null, null, null, null);

  return query select 'ok', v_echeance, v_left_at, v_restant, v_profil.display_name, v_profil.role = 'owner';
end;
$$;
comment on function public.quitte_le_foyer() is
  'La personne appelante quitte son foyer : ligne de départ, copie, liens révoqués, sortie, mail à la personne restée. Elle garde son compte, ses sessions et ses clés 30 jours. Exécutable par authenticated seul.';
revoke all on function public.quitte_le_foyer()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.quitte_le_foyer() to authenticated;

-- ── 3. Sa sortie, pour `GET /me` ─────────────────────────────────────────────
create or replace function public.ma_sortie()
returns table (left_at timestamptz, scheduled_deletion_at timestamptz, left_reason text, other_first_name text)
language sql
stable
security definer
set search_path = ''
as $$
  select d.left_at, d.scheduled_deletion_at, d.left_reason, p.display_name
    from public.account_departure d
    left join public.user_profile p on p.id = d.other_member_id
   where d.person_id = auth.uid();
$$;
comment on function public.ma_sortie() is
  'La ligne de départ de la personne appelante (aucune si elle est dans un foyer) ; le prénom de la personne restée, lu à la volée. Exécutable par authenticated seul.';
revoke all on function public.ma_sortie() from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.ma_sortie() to authenticated;

-- ── 4. Un profil recréé annule l'effacement prévu ───────────────────────────
/* Le corps de 0182, plus l'effacement de la ligne de départ (sa copie part en cascade), APRÈS le refus d'un compte en
   cours de suppression et sous le verrou de la personne : l'effacement quotidien (F8) prend le même verrou. */
create or replace function private.tg_profil_avant_insertion()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  perform public.verrou_du_foyer(new.household_id);
  perform private.verrouille_la_personne(new.id);
  if exists (select 1 from public.compte_a_supprimer s where s.person_id = new.id) then
    raise exception 'Ce compte est en cours de suppression.' using errcode = '55000';
  end if;
  delete from public.account_departure d where d.person_id = new.id;
  new.role := case
    when exists (select 1 from public.user_profile p where p.household_id = new.household_id) then 'member'
    else 'owner'
  end;
  return new;
end;
$$;
revoke all on function private.tg_profil_avant_insertion()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 5. Sans foyer, plus rien du foyer quitté ────────────────────────────────
alter policy versement_epargne_delete on public.versement_epargne
  using (household_id = public.current_household() and user_profile_id = auth.uid());
alter policy versement_epargne_update on public.versement_epargne
  using (household_id = public.current_household() and user_profile_id = auth.uid());

-- Le catalogue partagé (`owner_household_id` nul) se corrige depuis un foyer, jamais sans.
alter policy recipe_update on public.recipe
  using (public.current_household() is not null
         and (owner_household_id is null or owner_household_id = public.current_household()))
  with check (public.current_household() is not null
              and (owner_household_id is null or owner_household_id = public.current_household()));
alter policy recipe_ingredient_update on public.recipe_ingredient
  using (exists (select 1 from public.recipe r
                  where r.id = recipe_ingredient.recipe_id and public.current_household() is not null
                    and (r.owner_household_id is null or r.owner_household_id = public.current_household())))
  with check (exists (select 1 from public.recipe r
                       where r.id = recipe_ingredient.recipe_id and public.current_household() is not null
                         and (r.owner_household_id is null or r.owner_household_id = public.current_household())));
alter policy recipe_step_update on public.recipe_step
  using (exists (select 1 from public.recipe r
                  where r.id = recipe_step.recipe_id and public.current_household() is not null
                    and (r.owner_household_id is null or r.owner_household_id = public.current_household())))
  with check (exists (select 1 from public.recipe r
                       where r.id = recipe_step.recipe_id and public.current_household() is not null
                         and (r.owner_household_id is null or r.owner_household_id = public.current_household())));
alter policy recipe_nutrition_update on public.recipe_nutrition
  using (exists (select 1 from public.recipe r
                  where r.id = recipe_nutrition.recipe_id and public.current_household() is not null
                    and (r.owner_household_id is null or r.owner_household_id = public.current_household())))
  with check (exists (select 1 from public.recipe r
                       where r.id = recipe_nutrition.recipe_id and public.current_household() is not null
                         and (r.owner_household_id is null or r.owner_household_id = public.current_household())));

-- La politique de mise à jour des liens entre étapes (`recipe_step_dependency_update`) passe par cette fonction.
create or replace function public.arc_corrigible(avant uuid, apres uuid)
returns boolean
language sql
stable
security definer
set search_path = ''
as $$
  select public.current_household() is not null and exists (
    select 1
    from public.recipe_step a
    join public.recipe_step b on b.recipe_id = a.recipe_id
    join public.recipe r on r.id = a.recipe_id
    where a.id = avant and b.id = apres
      and (r.owner_household_id is null
           or r.owner_household_id = public.current_household()))
$$;
revoke all on function public.arc_corrigible(uuid, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.arc_corrigible(uuid, uuid) to authenticated;

-- ── 6. L'auteure d'une recette peut quitter le foyer ────────────────────────
/* `recipe.created_by` passe à nul quand le profil de l'auteure part (`on delete set null`, 0035). Ce déclencheur
   refusait ce changement hors du foyer propriétaire : or le profil est déjà supprimé (`current_household()` nul) quand
   la clé étrangère réécrit la ligne. Le départ, `efface_mes_donnees` et la suppression du compte Auth d'une auteure
   échouaient. Seule exception : une recette d'un foyer dont l'auteure n'a plus de profil. Un client n'y arrive jamais
   (`recipe_update` ne lui ouvre que son foyer, où il change déjà l'auteur) ; le catalogue n'a pas d'auteure. */
create or replace function public.tg_recipe_proprietaire()
returns trigger language plpgsql as $$
begin
  if current_user = 'service_role' then return new; end if;

  if new.owner_household_id is distinct from old.owner_household_id then
    raise exception 'une recette ne change pas de propriétaire'
      using errcode = 'check_violation';
  end if;
  if new.origin is distinct from old.origin then
    raise exception 'une recette ne change pas d''origine'
      using errcode = 'check_violation';
  end if;

  -- La visibilité et l'auteur n'appartiennent qu'au foyer propriétaire. Sur le
  -- catalogue mutualisé, que personne ne possède, personne ne les touche.
  if old.owner_household_id is distinct from public.current_household() then
    if new.visibility is distinct from old.visibility then
      raise exception 'seul le foyer propriétaire décide de qui voit sa recette'
        using errcode = 'check_violation';
    end if;
    if new.created_by is distinct from old.created_by
       and not (new.created_by is null and old.owner_household_id is not null
                and not exists (select 1 from public.user_profile p where p.id = old.created_by)) then
      raise exception 'on ne se déclare pas auteur d''une recette'
        using errcode = 'check_violation';
    end if;
  end if;
  return new;
end $$;
revoke all on function public.tg_recipe_proprietaire()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
