-- ═══════════════════════════════════════════════════════════════════════════
-- 0265 · L'INTERFACE DES ALLERGIES (plan Cuisiner, voie recettes, R10a ; spec § 8.5, critère 50, décision D7)
--
-- Une allergie est une donnée de santé : l'enregistrer attend la décision du propriétaire (consentement, article 9 du
-- RGPD). Le filtre s'écrit sans elle et ne lit que deux fonctions :
--  - `private.allergies_du_foyer(p_household)` : les allergènes que le foyer a dits ; aucune ligne en attendant ;
--  - `private.allergies_connues(p_household)` : le foyer a-t-il répondu ? `false` en attendant, et l'API dit alors
--    « Je ne connais pas tes allergies » au lieu de filtrer en silence.
-- Quand le propriétaire tranche, seul le corps des deux fonctions change. Aucun rôle ne les appelle en direct : les
-- fonctions `security definer` qui en auront besoin les liront avec les droits de leur propriétaire.
--
-- `food_allergen` dit, en une ligne par aliment que les règles du semis ont lu, ce qu'il contient (`contains`) et ce
-- qu'on ne peut pas exclure (`unverifiable` : un plat composé, une sauce). Ne pas savoir vaut refus : un aliment sans
-- ligne, entré au référentiel après le semis, ne se vérifie pas ; c'est pourquoi une ligne aux deux listes vides,
-- « ne contient rien », s'écrit explicitement.
--
-- COMPATIBLE avec l'appli en ligne : une table et deux fonctions neuves que rien n'appelle encore.
-- RETOUR ARRIÈRE : `drop function private.allergies_connues(uuid), private.allergies_du_foyer(uuid);` puis
-- `drop table public.food_allergen;` (les règles se rejouent au semis).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Les quatorze allergènes à déclarer (règlement UE 1169/2011, annexe II).
create table public.food_allergen (
  food_id      uuid primary key references public.food (id) on delete cascade,
  contains     text[] not null,
  unverifiable text[] not null,
  -- `<@` ne tient jamais un élément nul pour égal : un tableau qui en porte un est refusé.
  check ((contains || unverifiable) <@ array['peanut', 'tree_nut', 'milk', 'egg', 'gluten', 'fish', 'shellfish', 'soy',
                                             'sesame', 'mustard', 'celery', 'lupin', 'mollusc', 'sulphite']),
  check (not (contains && unverifiable))
);

alter table public.food_allergen enable row level security;
alter table public.food_allergen force row level security;
create policy food_allergen_lecture on public.food_allergen for select to authenticated using (true);

revoke all on table public.food_allergen from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.food_allergen to authenticated;
-- Le semis écrit par `upsert` sur `food_id`.
grant select, insert, update on table public.food_allergen to service_role;

create function private.allergies_du_foyer(p_household uuid) returns table (allergen text)
language sql stable set search_path = '' as $$
  select null::text where false
$$;

create function private.allergies_connues(p_household uuid) returns boolean
language sql stable set search_path = '' as $$
  select false
$$;

revoke all on function private.allergies_du_foyer(uuid), private.allergies_connues(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
