-- ═══════════════════════════════════════════════════════════════════════════
-- 0750 · L'ALIMENT APPRIS REND SA VERSION
--
-- `POST /foods` rendait l'aliment sans sa `version` (0293) : pour le corriger aussitôt, l'appli devait relire toute
-- la liste. `public.apprend_un_aliment` (0240) ajoute `version` à l'aliment qu'elle rend, qu'il soit appris,
-- rejoué ou retrouvé par son nom ; elle la lit dans la ligne qu'elle vient d'écrire ou de relire, jamais dans une
-- seconde requête qu'un retrait concurrent pourrait trouver vide. Le reste est la fonction de 0240, inchangée.
--
-- COMPATIBLE avec l'appli en ligne : une clé de plus dans le JSON rendu, que l'ancienne API ignore.
--
-- RETOUR ARRIÈRE : rejouer la définition de 0240 (sans la clé `version`) et ses `revoke`/`grant`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function public.apprend_un_aliment(
  p_id uuid, p_name text, p_basis text, p_kcal numeric, p_protein_g numeric, p_carb_g numeric, p_fat_g numeric,
  p_fiber_g numeric, p_portion_g numeric, p_unit text, p_source text
)
 returns jsonb
 language plpgsql
 security definer
 set search_path = public, pg_temp
as $$
declare
  v_household uuid := public.current_household();
  v_label text := btrim(p_name);
  v_values numeric[] := array[p_kcal, p_protein_g, coalesce(p_carb_g, 0), coalesce(p_fat_g, 0), coalesce(p_fiber_g, 0)];
  v_per_100g numeric[];
  v_unite text;
  v_unite_g numeric;
  v_food public.aliment;
  v_created boolean;
  v_status text := 'ok';
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;

  if p_id is null or v_label is null or v_label ~ '[[:cntrl:]]' or p_unit ~ '[[:cntrl:]]'
     or p_basis is null or p_basis not in ('per_100g', 'per_portion')
     or p_source is null or p_source not in ('manual', 'label')
     or p_kcal is null or p_protein_g is null
     or exists (select 1 from unnest(v_values || p_portion_g) v where v <> round(v, 1))
     or (p_basis = 'per_portion' and p_portion_g is null)
     or (p_portion_g is not null and not p_portion_g between 1 and 5000)
     or (p_portion_g is null and p_unit is not null and lower(btrim(p_unit)) <> 'g')
     or (p_portion_g is not null and lower(btrim(p_unit)) = 'g') then
    return jsonb_build_object('status', 'donnees_invalides');
  end if;

  v_per_100g := case when p_basis = 'per_portion'
                     then array(select round(v * 100 / p_portion_g, 1) from unnest(v_values) with ordinality u(v, n)
                                 order by n)
                     else v_values end;
  v_unite := case when p_portion_g is null then 'g' else coalesce(btrim(p_unit), 'portion') end;
  v_unite_g := coalesce(p_portion_g, 1);

  begin
    insert into public.aliment (id, household_id, label, kcal_100g, protein_100g, carb_100g, fat_100g, fiber_100g,
                                unite, unite_g, source)
    values (p_id, v_household, v_label, v_per_100g[1], v_per_100g[2], v_per_100g[3], v_per_100g[4], v_per_100g[5],
            v_unite, v_unite_g, case p_source when 'label' then 'etiquette' else 'main' end)
    on conflict do nothing
    returning * into v_food;
  exception when check_violation then
    return jsonb_build_object('status', 'donnees_invalides');
  end;
  v_created := v_food.id is not null;

  if not v_created then
    select * into v_food from public.aliment a where a.id = p_id;
    if not found then
      select * into v_food from public.aliment a
       where a.household_id = v_household and public.nom_comparable(a.label) = public.nom_comparable(v_label);
      if not found then
        -- L'aliment qui a fait buter l'`insert` a disparu depuis : la requête se rejoue.
        raise exception 'aliment disparu pendant l''apprentissage' using errcode = '40001';
      end if;
    elsif v_food.household_id <> v_household then
      return jsonb_build_object('status', 'identifiant_deja_utilise');
    end if;

    if (public.nom_comparable(v_food.label), v_food.kcal_100g, v_food.protein_100g, v_food.carb_100g,
        v_food.fat_100g, v_food.fiber_100g, v_food.unite, v_food.unite_g)
       is distinct from (public.nom_comparable(v_label), v_per_100g[1], v_per_100g[2], v_per_100g[3], v_per_100g[4],
                         v_per_100g[5], v_unite, v_unite_g) then
      if v_food.id = p_id then
        return jsonb_build_object('status', 'identifiant_deja_utilise');
      end if;
      v_status := 'aliment_existe';
    end if;
  end if;

  return jsonb_build_object(
    'status', v_status, 'created', v_created,
    'food', jsonb_build_object('id', v_food.id, 'label', v_food.label, 'kcal_100g', v_food.kcal_100g,
                               'protein_100g', v_food.protein_100g, 'unite', v_food.unite, 'unite_g', v_food.unite_g,
                               'source', v_food.source, 'version', v_food.version));
end;
$$;

revoke all on function public.apprend_un_aliment(uuid, text, text, numeric, numeric, numeric, numeric, numeric,
                                                 numeric, text, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.apprend_un_aliment(uuid, text, text, numeric, numeric, numeric, numeric, numeric,
                                                    numeric, text, text) to authenticated;
