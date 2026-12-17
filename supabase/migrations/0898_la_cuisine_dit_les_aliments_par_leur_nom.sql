-- ═══════════════════════════════════════════════════════════════════════════
-- 0898 · LA CUISINE DIT LES ALIMENTS PAR LEUR NOM DE TOUS LES JOURS
--        (vérification finale, verif-monde-cuisine : « Boeuf », « Beurre à 82% MG », « Emmental ou emmenthal »
--        au dos de la carte et dans « Il me manque un ingrédient › Lequel ? », quand la liste dit « Bœuf »,
--        « Beurre », « Emmental »)
--
-- Le dos de la carte et « Lequel ? » lisent l'aliment d'une ligne sur la carte, ou sur la fiche de la recette
-- quand l'étape n'est liée à aucune ligne (« Allumer le four », une recette héritée). Les deux portaient le seul
-- nom de la table, que l'écran coupait à la virgule. Ils portent désormais aussi `everyday_name`, le nom que la
-- liste de courses dit (`private.cuisiner_nom_d_un_aliment`, 0894 et 0900) :
--  - `private.cuisiner_carte` l'ajoute à l'aliment de chaque ligne ; le reste du corps est celui de 0403 ;
--  - la fiche (`GET /recipes/{id}`) le lit sous le rôle de la personne : `authenticated` reçoit le droit
--    d'exécuter `private.cuisiner_nom_d_un_aliment`, une fonction pure du nom, sans lecture ni écriture.
-- `name` reste le nom de la table : la fiche montre l'aliment reconnu tel que Popote l'a reconnu (spec § 4.4).
--
-- NUMÉRO : tranche 0890-0899.
-- DROITS : `private.cuisiner_carte` inchangés (`create or replace` les garde) ;
--   `private.cuisiner_nom_d_un_aliment` exécutable par `authenticated`.
-- COMPATIBLE avec l'appli en ligne : mêmes signatures ; une clé de plus dans l'aliment d'une carte, que l'API
--   d'avant ignore.
-- RETOUR ARRIÈRE : rejouer `private.cuisiner_carte` de 0403, puis
--   `revoke execute on function private.cuisiner_nom_d_un_aliment(text) from authenticated;`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.cuisiner_carte(p_step public.cook_step_state)
returns jsonb
language sql stable set search_path = '' as $$
  select jsonb_build_object(
    'step_id', p_step.step_id,
    'nature', p_step.nature,
    'label_code', p_step.label_code,
    'text', p_step.text,
    'duration_min', p_step.duration_min,
    'appliance', p_step.appliance,
    'temperature', p_step.temperature,
    'recipe_ids', to_jsonb(p_step.recipe_ids),
    'ingredients', (
      select coalesce(jsonb_agg((line.value - 'food_id') || jsonb_build_object(
               'food', case when f.id is not null then jsonb_build_object(
                 'id', f.id, 'name', f.name, 'everyday_name', private.cuisiner_nom_d_un_aliment(f.name)) end)
             order by line.position), '[]')
        from jsonb_array_elements(p_step.ingredients) with ordinality line(value, position)
        left join public.food f on f.id = (line.value ->> 'food_id')::uuid),
    -- « Passer » remet l'étape à plus tard : permis seulement si aucune étape à faire ne l'attend.
    'passable', not exists (
      select 1 from public.cook_step_state o
       where o.session_id = p_step.session_id and o.state = 'todo' and p_step.step_id = any (o.depends_on)
    ));
$$;

grant execute on function private.cuisiner_nom_d_un_aliment(text) to authenticated;
