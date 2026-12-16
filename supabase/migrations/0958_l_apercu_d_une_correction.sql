-- ═══════════════════════════════════════════════════════════════════════════
-- 0958 · L'APERÇU D'UNE CORRECTION DU JOUR DE CUISSON (spec Semaine § 9 : « ce que le geste retire de la semaine,
-- dit avant » ; vu à la vérification du monde Semaine, suite de 0955)
--
-- Reculer le jour de cuisson lâche les repas où une part serait déjà à jeter (0955), mais seule la base connaît la
-- nouvelle date (la règle de conservation, la part congelée, sortie ou datée par l'emballage) : la fiche ne pouvait
-- le dire qu'après. `public.apercu_d_une_correction(p_dish, p_portions, p_cooked_on)` rend ce que la correction
-- ferait, sans rien écrire : les repas qu'elle lâcherait (`released_meals`), ou le même refus.
--
-- Le calcul est celui de la correction même : `private.corrige_les_parts` joue dans un bloc que l'aperçu annule
-- toujours (`PRAPE`), et seule sa réponse en sort ; ses verrous partent avec le bloc. Toute autre erreur remonte.
-- L'aperçu lit les parts telles qu'elles sont, sans version : la correction, elle, vérifie la version vue.
--
-- COMPATIBLE : fonction neuve, que rien n'appelle encore.
--
-- RETOUR ARRIÈRE : drop function public.apercu_d_une_correction(uuid, uuid[], date);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

create function public.apercu_d_une_correction(p_dish uuid, p_portions uuid[], p_cooked_on date) returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_household constant uuid := public.current_household();
  v_parts jsonb;
  v_result jsonb;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  -- Une part qui n'est pas du plat prend la version 0 : `private.parts_ont_change` la dit changée, comme à la correction.
  select jsonb_agg(jsonb_build_object('portion_id', c.id, 'version', coalesce(p.version, 0)) order by c.rang)
    into v_parts
    from unnest(p_portions) with ordinality c(id, rang)
    left join public.portion p on p.id = c.id and p.household_id = v_household and p.dish_id = p_dish;
  begin
    v_result := private.corrige_les_parts(v_household, p_dish, v_parts, jsonb_build_object('cooked_on', p_cooked_on),
                                          public.maintenant());
    raise exception 'apercu' using errcode = 'PRAPE';
  exception when sqlstate 'PRAPE' then
    null;
  end;
  if v_result ->> 'status' in ('parts_changees', 'part_non_eligible') then
    return v_result || jsonb_build_object('dish', public.plat_detail(p_dish));
  end if;
  return v_result;
end $$;
comment on function public.apercu_d_une_correction(uuid, uuid[], date) is
  'Ce que corriger le jour de cuisson de parts choisies ferait (les repas lâchés, ou le refus), sans rien écrire.';

revoke all on function public.apercu_d_une_correction(uuid, uuid[], date)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.apercu_d_une_correction(uuid, uuid[], date) to authenticated;
