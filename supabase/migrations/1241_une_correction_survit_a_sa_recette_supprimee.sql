-- ═══════════════════════════════════════════════════════════════════════════
-- 1241 · UNE CORRECTION SURVIT À SA RECETTE SUPPRIMÉE (issue #1738)
--
-- Trouvé par verif-monde-recettes le 18/12 : Léa corrige une recette pendant que Sam la supprime ; la correction
-- partait avec elle (`replaces_recipe_id … on delete cascade`, 0262), et « Garder la recette » rendait « ce
-- brouillon n'existe plus », puis « brouillon introuvable » au rechargement : la correction était perdue.
--
--  - `recipe_draft.replaces_recipe_id` passe à `on delete set null` : la correction reste, sans recette à corriger.
--    `recipe_draft_correction_lue` n'exige plus que la version lue (`replaces_version`), qui reste écrite.
--  - `public.cuisiner_garde_une_correction` rend `recette_supprimee` pour une correction sans recette, après les
--    contrôles du brouillon (introuvable, déjà gardé, version) : la personne choisit de la garder comme nouvelle.
--  - `public.cuisiner_garde_une_recette` garde une telle correction comme une recette neuve du foyer, et rend
--    `recette_presente` pour une correction dont la recette est encore là : elle se garde en place.
--
-- Les deux fonctions changent en place, comme en 1111 : une passe qui ne reconnaît pas son passage, ou le trouve
-- deux fois, lève.
--
-- NUMÉRO : tranche 1240-1249. 1190 a redit les deux fonctions de garde en dernier ; aucune migration ne les a
--   changées depuis, ni la clé de `replaces_recipe_id` (0262) ou `recipe_draft_correction_lue` (0502).
-- VERROUS : `access exclusive` sur `recipe_draft` le temps de recréer la clé et le contrôle, et `share row
--   exclusive` sur `recipe` pour la clé, sur des tables petites (les brouillons vivent sept jours) ;
--   `lock_timeout` de 3 s. Aucune donnée réécrite.
-- DROITS : ceux des deux fonctions ne changent pas.
-- COMPATIBLE avec l'appli en ligne : mêmes signatures ; une API d'avant appelle la garde d'une correction pour
--   une correction sans recette, et lit `recette_supprimee` comme un statut inattendu (`500`), là où elle rendait
--   déjà `404 brouillon_introuvable` : la correction, elle, n'est plus perdue.
-- RETOUR ARRIÈRE : rejouer le bloc des fonctions en échangeant, dans chaque ligne, le passage d'avant et son
--   remplaçant ; supprimer les corrections sans recette (`delete from public.recipe_draft where source_kind =
--   'correction' and replaces_recipe_id is null`) ; puis remettre la clé `on delete cascade` et le contrôle de
--   0502.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.recipe_draft
  drop constraint recipe_draft_replaces_recipe_id_fkey,
  add constraint recipe_draft_replaces_recipe_id_fkey
    foreign key (replaces_recipe_id) references public.recipe (id) on delete set null,
  drop constraint recipe_draft_correction_lue,
  add constraint recipe_draft_correction_lue check (source_kind <> 'correction' or replaces_version is not null);

do $migration$
declare
  -- Chaque ligne : la fonction, le passage d'avant, puis celui qui le remplace.
  v_remplacements constant text[][] := array[
    ['public.cuisiner_garde_une_correction(uuid, integer, jsonb)',
     $p$
  v_recipe := v_draft.replaces_recipe_id;
$p$,
     $p$
  v_recipe := v_draft.replaces_recipe_id;
  -- Supprimée pendant la correction (1241) : la personne choisit de la garder comme une recette neuve.
  if v_recipe is null then
    return jsonb_build_object('status', 'recette_supprimee', 'version', v_draft.version);
  end if;
$p$],
    ['public.cuisiner_garde_une_recette(uuid, integer, jsonb)',
     $p$
  if v_draft.state <> 'ready' or v_draft.source_kind = 'correction' then
    return jsonb_build_object('status', 'transition_refusee', 'state', v_draft.state, 'version', v_draft.version);
  end if;
$p$,
     $p$
  if v_draft.state <> 'ready' then
    return jsonb_build_object('status', 'transition_refusee', 'state', v_draft.state, 'version', v_draft.version);
  end if;
  -- Une correction se garde ici seulement si sa recette a été supprimée depuis (1241) : sinon, en place.
  if v_draft.source_kind = 'correction' and v_draft.replaces_recipe_id is not null then
    return jsonb_build_object('status', 'recette_presente', 'version', v_draft.version);
  end if;
$p$]
  ];
  v_fonction regprocedure;
  v_corps text;
  v_avant text;
begin
  for i in 1 .. array_length(v_remplacements, 1) loop
    v_fonction := v_remplacements[i][1]::regprocedure;
    v_corps := pg_get_functiondef(v_fonction);
    v_avant := v_remplacements[i][2];
    if (length(v_corps) - length(replace(v_corps, v_avant, ''))) / length(v_avant) <> 1 then
      raise exception '% : le passage % n''a pas été reconnu', v_fonction, i;
    end if;
    execute replace(v_corps, v_avant, v_remplacements[i][3]);
  end loop;
end $migration$;
