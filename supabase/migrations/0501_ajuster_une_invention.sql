-- Ajuster une recette inventée en parlant (spec Cuisiner § 8.5, voie R10) : le brouillon inventé garde son
-- périmètre, pour que l'ajustement se juge comme l'invention (`fridge`, `plus3`, `free`), et l'identifiant du dernier
-- ajustement écrit, pour qu'un ajustement rejoué rende sa version sans redemander ni repayer le modèle.
--
-- Expand seul : deux colonnes nulles et deux fonctions neuves ; l'appli d'avant ne les lit pas.
--
-- Retour arrière :
--   drop function public.cuisiner_ajuste_une_invention(uuid, integer, uuid, jsonb);
--   drop function public.cuisiner_ouvre_une_invention(uuid, text);
--   alter table public.recipe_draft drop column adjusted_by, drop column invention_scope;

alter table public.recipe_draft
  add column invention_scope text check (invention_scope in ('fridge', 'plus3', 'free')),
  add column adjusted_by uuid;

comment on column public.recipe_draft.invention_scope is
  'Le périmètre d''une invention : un ajustement se juge comme elle. Nul pour une autre source.';
comment on column public.recipe_draft.adjusted_by is
  'L''identifiant, tiré par le client, du dernier ajustement écrit : rejoué, il rend la version sans réinventer.';

-- ── Ouvrir une invention ────────────────────────────────────────────────────
/* L'ouverture d'un brouillon (0262), qui retient le périmètre. Un brouillon rouvert (échu, ou après un échec) oublie
   son dernier ajustement : rejoué, celui-ci ne vaut plus pour la nouvelle recette. */
create function public.cuisiner_ouvre_une_invention(p_draft uuid, p_scope text) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_opened jsonb;
begin
  if p_scope is null or p_scope not in ('fridge', 'plus3', 'free') then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  v_opened := public.cuisiner_ouvre_un_brouillon(p_draft, 'invented');
  if v_opened ->> 'status' = 'ouvert' then
    -- La ligne est déjà verrouillée par l'ouverture, dans cette transaction.
    update public.recipe_draft set invention_scope = p_scope, adjusted_by = null where id = p_draft;
  end if;
  return v_opened;
end $$;
revoke all on function public.cuisiner_ouvre_une_invention(uuid, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_ouvre_une_invention(uuid, text) to authenticated;

-- ── Ajuster : une version ───────────────────────────────────────────────────
/* Le contenu ajusté remplace celui que la personne a lu (`p_version`), sous le verrou de la ligne : le modèle a été
   appelé hors de toute transaction, et le brouillon a pu changer entre-temps. Le même ajustement déjà écrit rend sa
   version, avant tout autre contrôle : la réponse perdue d'un ajustement réussi se rejoue telle quelle. Inconnu, échu,
   d'une autre personne ou d'un autre foyer : la même réponse. */
create function public.cuisiner_ajuste_une_invention(p_draft uuid, p_version int, p_adjustment uuid, p_content jsonb)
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
  if p_draft is null or p_version is null or p_adjustment is null
     or p_content is null or jsonb_typeof(p_content) <> 'object' then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;

  select * into v_draft from public.recipe_draft
   where id = p_draft and person_id = v_person and household_id = v_household and expires_at > public.maintenant()
     for update;
  if not found then
    return jsonb_build_object('status', 'brouillon_introuvable');
  end if;
  if v_draft.adjusted_by = p_adjustment then
    return jsonb_build_object('status', 'deja_ajuste', 'version', v_draft.version);
  end if;
  if v_draft.source_kind <> 'invented' or v_draft.invention_scope is null then
    return jsonb_build_object('status', 'pas_une_invention');
  end if;
  if v_draft.state <> 'ready' then
    return jsonb_build_object('status', 'transition_refusee', 'state', v_draft.state);
  end if;
  if v_draft.version <> p_version then
    return jsonb_build_object('status', 'version_perimee', 'version', v_draft.version);
  end if;

  update public.recipe_draft
     set content = p_content, version = version + 1, adjusted_by = p_adjustment
   where id = p_draft
  returning * into v_draft;
  return jsonb_build_object('status', 'ok', 'version', v_draft.version);
end $$;
revoke all on function public.cuisiner_ajuste_une_invention(uuid, integer, uuid, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_ajuste_une_invention(uuid, integer, uuid, jsonb) to authenticated;
