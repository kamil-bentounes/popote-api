-- Les recettes reprises de l'ancienne appli se lisent comme celles qu'écrit la nouvelle (vu au test total de l'essai).
--
-- 1. Un temps actif nul ne se croit pas (R6, « aucun geste reconnu ») : la base l'écrivait 0, que la liste montrait
--    « 0 min pour toi », que le filtre « Rapide » gardait et qui passait en tête de liste. Il s'écrit désormais nul,
--    comme tout temps inconnu.
-- 2. Une recette sans étape n'entre dans aucun plan : c'est la règle des brouillons (`recipe_drafts.py`), que les
--    recettes de l'ancienne appli contredisaient (19 du catalogue, proposées par « Propose-moi » sans rien à cuisiner).
-- 3. Les sites ont laissé dans les textes des apostrophes encodées (« d&#39;huile ») et des `<br>`, que l'écran
--    montrait tels quels et que la recherche ne trouvait pas.
--
-- `private.repare_les_recettes_heritees()` reste en base : une recette de l'ancienne appli recopiée après cette
-- migration se répare en la rappelant (docs/exploitation.md).
--
-- Retour arrière : `0092` pour le calcul d'avant (`coalesce(…, 0)`) ;
-- `drop function private.repare_les_recettes_heritees();`. Les textes réparés ne se ré-encodent pas.

set local lock_timeout = '5s';
set local statement_timeout = '30s';

create or replace function public.tg_recipe_agrege()
returns trigger language plpgsql security definer set search_path = public as $$
declare r uuid := coalesce(new.recipe_id, old.recipe_id);
begin
  update public.recipe set
    active_time_min = (
      select nullif(sum(case
               when load_type in ('actif', 'bloquant')
                 then greatest(coalesce(duration_min, 0), coalesce(gesture_min, 0))
               else coalesce(gesture_min, 0)
             end), 0)
      from public.recipe_step where recipe_id = r),
    appliances = (
      select coalesce(array_agg(distinct appliance_type), '{}')
      from public.recipe_step
      where recipe_id = r and appliance_type is not null),
    step_count = (select count(*) from public.recipe_step where recipe_id = r)
  where id = r;
  return null;
end $$;

/**
 * Répare les recettes héritées ; rend le nombre de lignes changées (0 quand tout est déjà propre).
 *
 * La garde de la classe B (`tg_class_b_guard`, 0502) refuse de réécrire une ligne du catalogue à confiance élevée,
 * et ne cède qu'à la connexion de l'API interne : la réparation la suspend, le temps de sa transaction seulement
 * (l'`alter table` y prend un verrou exclusif, personne d'autre n'écrit sans elle). Les lignes réparées ne sont pas
 * marquées « corrigées par un foyer ».
 */
create function private.repare_les_recettes_heritees()
returns int
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_changed int;
  v_total int := 0;
begin
  alter table public.recipe disable trigger class_b_guard;
  alter table public.recipe_step disable trigger class_b_guard;
  alter table public.recipe_ingredient disable trigger class_b_guard;

  update public.recipe_step
     set text = btrim(regexp_replace(
                  replace(replace(replace(text, '&#39;', ''''), '&#x27;', ''''), '&#039;', ''''),
                  '\s*<br\s*/?>\s*', ' ', 'gi'))
   where text ~* '&#(39|x27|039);|<br\s*/?>';
  get diagnostics v_changed = row_count;
  v_total := v_total + v_changed;

  update public.recipe_ingredient
     set raw_text = replace(replace(replace(raw_text, '&#39;', ''''), '&#x27;', ''''), '&#039;', '''')
   where raw_text ~* '&#(39|x27|039);';
  get diagnostics v_changed = row_count;
  v_total := v_total + v_changed;

  update public.recipe r
     set active_time_min = null, plannable = false
   where not exists (select 1 from public.recipe_step s where s.recipe_id = r.id)
     and (r.plannable or r.active_time_min is not null);
  get diagnostics v_changed = row_count;
  v_total := v_total + v_changed;

  update public.recipe set active_time_min = null where active_time_min = 0;
  get diagnostics v_changed = row_count;

  alter table public.recipe enable trigger class_b_guard;
  alter table public.recipe_step enable trigger class_b_guard;
  alter table public.recipe_ingredient enable trigger class_b_guard;
  return v_total + v_changed;
end;
$$;
revoke all on function private.repare_les_recettes_heritees()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

select private.repare_les_recettes_heritees();
