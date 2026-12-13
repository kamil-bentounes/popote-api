-- ═══════════════════════════════════════════════════════════════════════════
-- 0500 · LES ALLERGIES QU'UNE INVENTION DOIT TENIR (plan Cuisiner, voie recettes, R10 ; spec § 4.7, § 8.5)
--
-- `cuisiner_allergies_du_foyer` rend à l'API les allergènes que le foyer de l'appelant a dits et si ses allergies sont
-- connues, lus par l'interface de 0265 (`private.allergies_du_foyer`, `private.allergies_connues`, corps de 0350).
-- L'invention refuse une recette qui en contient un, et dit « Je ne connais pas tes allergies » quand elles ne le sont
-- pas. Le menu (0401) lit la même interface, mais en base : l'invention juge la recette dans l'API, qui n'a aucun droit
-- sur ces fonctions privées.
--
-- Rien de neuf n'est exposé : chaque membre voit déjà les allergies de chacun (`ce_que_mange_le_foyer`, 0350) ; ici,
-- leur union seule, sans personne. Ordre du règlement (`private.allergenes`), sans doublon.
--
-- Statuts : `ok` (`known`, `allergens`), `aucun_foyer`. Aucun verrou : une lecture.
--
-- DROITS : `execute` à `authenticated` seul.
-- COMPATIBLE avec l'appli en ligne : une fonction neuve que rien n'appelle encore.
-- RETOUR ARRIÈRE : `drop function public.cuisiner_allergies_du_foyer();`
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function public.cuisiner_allergies_du_foyer() returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_household constant uuid := public.current_household();
begin
  if v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  return jsonb_build_object(
    'status', 'ok',
    'known', private.allergies_connues(v_household),
    'allergens', coalesce(
      (select jsonb_agg(a.allergen order by pg_catalog.array_position(private.allergenes(), a.allergen))
         from private.allergies_du_foyer(v_household) a),
      '[]'::jsonb));
end $$;

revoke all on function public.cuisiner_allergies_du_foyer()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_allergies_du_foyer() to authenticated;
