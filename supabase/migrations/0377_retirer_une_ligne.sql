-- ═══════════════════════════════════════════════════════════════════════════
-- 0377 · RETIRER UNE LIGNE, « LE REMETTRE À CHAQUE FOIS » (plan Cuisiner, voie courses, C4a ; spec § 9.3 ; K8)
--
-- `public.cuisiner_retire_une_ligne(ligne, version)` : « Retirer » sur une ligne de la liste.
--  - Un article ajouté à la main quitte la liste (`removed_at`) ; il cesse d'être « Toujours » ; ce qu'il a mis au
--    placard y reste. Son geste d'ajout rejoué ne le remet pas (0376), un nouvel ajout le remet.
--  - Un article qu'une recette demande n'est pas retiré : la fonction rend `remove_recipe` et les recettes qui le
--    demandent, sans rien écrire ; l'écran demande « Je les enlève du menu ? ».
--  - Une ligne d'aliment qui n'est plus demandée (gardée, ou cochée récemment) n'a plus de ligne en base : elle ne
--    tenait que ce qu'on y avait écrit, et une recette qui redemande l'aliment la fait renaître, neuve. Son entrée au
--    placard y reste, déliée. Garder la ligne retirée la ferait lire en version 0, que la clé primaire refuserait de
--    recréer (0374).
--  - Une ligne qui n'est pas sur la liste rend `already_done`, quelle que soit la version : le geste voulait qu'elle
--    n'y soit plus. Une version périmée rend `ligne_changee`.
-- `public.cuisiner_remet_a_chaque_fois(ligne, oui ou non, version)` : « Le remettre à chaque fois » se pose et
--   s'enlève sur un article ajouté à la main (`pas_a_la_main` sinon : une recette redemande ses articles d'elle-même).
--   Le même état rend `already_done`, quelle que soit la version.
-- `private.cuisiner_remet_les_habituelles(instant)` : chaque jour, `pg_cron` remet à acheter les articles « Toujours »
--   cochés depuis plus de 7 jours, avec la quantité dite ; leur entrée au placard y reste, déliée. Une ligne qu'un
--   autre tient est laissée à la passe suivante (T6). Rejouée, la passe ne trouve plus rien.
--
-- Écarts au plan (issue #598) : la réponse dit `outcome`, pas `decision` ; une ligne d'aliment retirée n'a plus de
-- ligne au lieu d'un `removed_at` (ci-dessus) ; « Toujours » s'enlève par le même `PUT`.
--
-- VERROUS (A4) : la ligne, puis ses `stock_item` par identifiant. Aucune session : retirer un article à la main ne
-- change pas ce qu'une session demande, et l'article d'une recette n'est pas touché. La passe quotidienne prend les
-- lignes dues par (foyer, clé) en `skip locked`, puis les `stock_item` de chacune.
-- Les deux contraintes se vérifient sous un verrou exclusif de `shopping_line`, qu'aucune appli n'écrit encore.
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves ; aucune ligne existante ne viole les contraintes (seul
-- 0376 écrit `removed_at`, sur une ligne `label:`, et rien n'écrit `recurring`).
-- RETOUR ARRIÈRE : `select cron.unschedule('cuisiner-habituelles'); drop function
--   public.cuisiner_retire_une_ligne(text, int), public.cuisiner_remet_a_chaque_fois(text, boolean, int),
--   private.cuisiner_remet_les_habituelles(timestamptz); drop index public.shopping_line_habituelles;
--   alter table public.shopping_line drop constraint shopping_line_retiree_a_la_main,
--   drop constraint shopping_line_habituelle_a_la_main;`
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.shopping_line
  add constraint shopping_line_retiree_a_la_main check (removed_at is null or line_key like 'label:%'),
  add constraint shopping_line_habituelle_a_la_main check (not recurring or detached);
create index shopping_line_habituelles on public.shopping_line (checked_at) where recurring and removed_at is null;

create function public.cuisiner_retire_une_ligne(p_line text, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_line record;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_line is null or p_version is null or p_version < 0 then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;

  perform 1 from public.shopping_line l where l.household_id = v_household and l.line_key = p_line for update;
  select * into v_line from private.cuisiner_liste(v_household) l where l.line_key = p_line;
  if not found then
    return jsonb_build_object('status', 'already_done');
  end if;
  if v_line.version <> p_version then
    return jsonb_build_object('status', 'ligne_changee');
  end if;

  if jsonb_array_length(v_line.needs) > 0 then
    return jsonb_build_object('status', 'remove_recipe', 'recipes', (
      select coalesce(jsonb_agg(jsonb_build_object('session_id', n.session_id, 'recipe_id', n.recipe_id,
                                                   'title', r.title_copy)
                                order by n.rank, r.position), '[]')
        from (select distinct b.session_id, b.rank, x.recipe_id
                from private.cuisiner_besoins(v_household) b
               cross join unnest(b.recipe_ids) x (recipe_id)
               where b.food_id = v_line.food_id) n
        join public.cook_session_recipe r on r.session_id = n.session_id and r.recipe_id = n.recipe_id));
  end if;

  if p_line like 'label:%' then
    update public.shopping_line l set removed_at = public.maintenant(), recurring = false, recurring_since = null
     where l.household_id = v_household and l.line_key = p_line;
  else
    perform 1 from public.stock_item i
     where i.household_id = v_household and i.shopping_line_id = p_line
     order by i.id
       for update;
    update public.stock_item i set shopping_line_id = null
     where i.household_id = v_household and i.shopping_line_id = p_line;
    delete from public.shopping_line l where l.household_id = v_household and l.line_key = p_line;
  end if;
  return jsonb_build_object('status', 'ok');
end $$;

create function public.cuisiner_remet_a_chaque_fois(p_line text, p_recurring boolean, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
  v_line record;
  v_version int;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_line is null or p_recurring is null or p_version is null or p_version < 0 then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;

  perform 1 from public.shopping_line l where l.household_id = v_household and l.line_key = p_line for update;
  select * into v_line from private.cuisiner_liste(v_household) l where l.line_key = p_line;
  if not found then
    return jsonb_build_object('status', 'ligne_changee');
  end if;
  if v_line.recurring = p_recurring then
    return jsonb_build_object('status', 'already_done', 'version', v_line.version);
  end if;
  if not v_line.manual then
    return jsonb_build_object('status', 'pas_a_la_main');
  end if;
  if v_line.version <> p_version then
    return jsonb_build_object('status', 'ligne_changee');
  end if;

  update public.shopping_line l
     set recurring = p_recurring, recurring_since = case when p_recurring then public.maintenant() end
   where l.household_id = v_household and l.line_key = p_line
  returning l.version into v_version;
  return jsonb_build_object('status', 'ok', 'version', v_version);
end $$;

create function private.cuisiner_remet_les_habituelles(p_now timestamptz) returns integer
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_line record;
  v_count integer := 0;
begin
  for v_line in
    select l.household_id, l.line_key from public.shopping_line l
     where l.recurring and l.removed_at is null and l.checked_at < p_now - interval '7 days'
     order by l.household_id, l.line_key
       for update skip locked
  loop
    perform 1 from public.stock_item i
     where i.household_id = v_line.household_id and i.shopping_line_id = v_line.line_key
     order by i.id
       for update;
    update public.stock_item i set shopping_line_id = null
     where i.household_id = v_line.household_id and i.shopping_line_id = v_line.line_key;
    update public.shopping_line l set taken = null, checked_by = null, checked_at = null, resume_later = false
     where l.household_id = v_line.household_id and l.line_key = v_line.line_key;
    v_count := v_count + 1;
  end loop;
  return v_count;
end $$;
comment on function private.cuisiner_remet_les_habituelles(timestamptz) is
  'Remet à acheter les articles « Toujours » cochés depuis plus de 7 jours ; rend leur nombre. '
  'Pour pg_cron ; exécutable par personne d''autre.';

revoke all on function public.cuisiner_retire_une_ligne(text, int),
  public.cuisiner_remet_a_chaque_fois(text, boolean, int), private.cuisiner_remet_les_habituelles(timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_retire_une_ligne(text, int),
  public.cuisiner_remet_a_chaque_fois(text, boolean, int) to authenticated;

/* Planification gardée comme 0339 : sans `pg_cron`, la migration passe et un avertissement le dit. */
do $$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    begin
      execute $q$select cron.schedule('cuisiner-habituelles', '13 4 * * *',
                                      'select private.cuisiner_remet_les_habituelles(pg_catalog.now())')$q$;
    exception when others then
      raise warning 'LES ARTICLES « TOUJOURS » NE REVIENNENT PAS : % (job « cuisiner-habituelles »).', sqlerrm;
    end;
  else
    raise warning 'LES ARTICLES « TOUJOURS » NE REVIENNENT PAS : pg_cron est absent. '
      'Active-le (Database > Extensions), puis : select cron.schedule(''cuisiner-habituelles'', ''13 4 * * *'', '
      '''select private.cuisiner_remet_les_habituelles(pg_catalog.now())'').';
  end if;
end $$;
