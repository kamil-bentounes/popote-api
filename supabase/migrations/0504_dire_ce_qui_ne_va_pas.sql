-- Dire ce qui ne va pas dans une recette lue ou écrite (spec Cuisiner § 8.4) : l'ajustement en parlant, réservé
-- jusqu'ici aux inventions (0501), vaut pour tout brouillon prêt. Le brouillon garde aussi ce que son dernier
-- ajustement a changé, pour qu'un ajustement rejoué rende le même récapitulatif sans redemander le modèle.
--
-- Expand seul : une colonne nulle, une fonction neuve et un déclencheur qui vide deux colonnes à la réouverture d'un
-- brouillon. L'appli d'avant appelle encore `cuisiner_ajuste_une_invention`, qui ne lit pas la colonne neuve : son
-- ajustement y laisse un récapitulatif d'un autre ajustement, que l'appli neuve reconnaît à son identifiant et ignore.
-- Contract, une version plus tard : `drop function public.cuisiner_ajuste_une_invention(uuid, integer, uuid, jsonb);`.
--
-- Retour arrière :
--   drop trigger recipe_draft_oublie_l_ajustement on public.recipe_draft;
--   drop function private.cuisiner_oublie_l_ajustement();
--   drop function public.cuisiner_ajuste_un_brouillon(uuid, integer, uuid, jsonb, jsonb);
--   alter table public.recipe_draft drop column adjusted_changes;

alter table public.recipe_draft add column adjusted_changes jsonb;

comment on column public.recipe_draft.adjusted_changes is
  'Ce que le dernier ajustement a changé : {"adjustment": son identifiant, "changes": [...]}. Rejoué, il le rend.';

-- ── Rouvrir : oublier le dernier ajustement ─────────────────────────────────
/* Un brouillon échu se rouvre sous le même identifiant (0262, 0502), avec une recette neuve : l'ajustement d'avant,
   rejoué, ne vaut plus pour elle. Toute réouverture remet `created_at` ; le déclencheur les couvre toutes, celles
   d'aujourd'hui comme celles à venir. */
create function private.cuisiner_oublie_l_ajustement() returns trigger
language plpgsql set search_path = '' as $$
begin
  new.adjusted_by := null;
  new.adjusted_changes := null;
  return new;
end $$;
revoke all on function private.cuisiner_oublie_l_ajustement()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

create trigger recipe_draft_oublie_l_ajustement
  before update of created_at on public.recipe_draft
  for each row when (new.created_at is distinct from old.created_at)
  execute function private.cuisiner_oublie_l_ajustement();

-- ── Ajuster : une version ───────────────────────────────────────────────────
/* Le contenu ajusté remplace celui que la personne a lu (`p_version`), sous le verrou de la ligne : le modèle a été
   appelé hors de toute transaction, et le brouillon a pu changer entre-temps. Le même ajustement déjà écrit rend sa
   version, avant tout autre contrôle : la réponse perdue d'un ajustement réussi se rejoue telle quelle. Inconnu, échu,
   d'une autre personne ou d'un autre foyer : la même réponse. */
create function public.cuisiner_ajuste_un_brouillon(
  p_draft uuid, p_version int, p_adjustment uuid, p_content jsonb, p_changes jsonb
) returns jsonb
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
     or p_content is null or jsonb_typeof(p_content) <> 'object'
     or p_changes is null or jsonb_typeof(p_changes) <> 'array' then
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
  if v_draft.state <> 'ready' then
    return jsonb_build_object('status', 'transition_refusee', 'state', v_draft.state);
  end if;
  if v_draft.version <> p_version then
    return jsonb_build_object('status', 'version_perimee', 'version', v_draft.version);
  end if;

  update public.recipe_draft
     set content = p_content, version = version + 1, adjusted_by = p_adjustment,
         adjusted_changes = jsonb_build_object('adjustment', p_adjustment, 'changes', p_changes)
   where id = p_draft
  returning * into v_draft;
  return jsonb_build_object('status', 'ok', 'version', v_draft.version);
end $$;
revoke all on function public.cuisiner_ajuste_un_brouillon(uuid, integer, uuid, jsonb, jsonb)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_ajuste_un_brouillon(uuid, integer, uuid, jsonb, jsonb) to authenticated;
