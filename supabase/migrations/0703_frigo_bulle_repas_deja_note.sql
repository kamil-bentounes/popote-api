-- ═══════════════════════════════════════════════════════════════════════════
-- 0703 · « JE LA MANGE CE SOIR » NE S'OFFRE PAS POUR UN REPAS DÉJÀ NOTÉ (spec Semaine et Frigo § 8, bulle 4 ; ES-42)
--
-- La bulle 4 du frigo (`eat_today`) propose de prévoir une part sur le repas du moment de la personne : le midi
-- jusqu'à 15 h, le soir ensuite (`private.fin_du_repas`, 0272). Quand ce repas est déjà noté (mangé, autre chose, ou
-- rien), `public.change_un_repas` (0281) refuse `repas_note` : la bulle offrait un bouton voué au refus.
-- `public.frigo_etat` ne la rend plus dans ce cas, et passe à la bulle 5. Noté se lit comme dans 0281 et
-- `private.repas_effectifs` : la case de la personne est `mange` ou `saute`. « Pas là » n'est pas noté : la bulle reste.
--
-- Le reste du corps est celui de 0452, à l'identique.
--
-- DROITS : `create or replace` garde ceux de 0276 ; ils sont redits.
-- COMPATIBLE avec l'appli en ligne : même signature, mêmes bulles ; `eat_today` sort moins souvent.
-- RETOUR ARRIÈRE : remettre le corps de `public.frigo_etat` de 0452.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function public.frigo_etat(p_arrival text) returns jsonb
language plpgsql stable security definer set search_path = public, pg_temp as $$
declare
  v_household constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
begin
  if p_arrival <> 'take_out_reminder' then
    raise exception 'arrivée inconnue' using errcode = '22023';
  end if;
  if auth.uid() is null or v_household is null then
    return null;
  end if;
  return jsonb_build_object(
    'server_now', v_now,
    'door', private.etat_du_frigo(v_household, v_now),
    'bubble', coalesce(
      private.chose_a_faire_du_foyer(v_household, v_now),
      (select jsonb_build_object('kind', 'eat_today', 'dish_id', m.dish_id,
                                 'dish_short_name', private.nom_court(min(p.label)),
                                 'portion_ids', to_jsonb((array_agg(m.portion_id order by m.portion_id))[1:50]))
         from private.parts_a_manger_aujourdhui(v_household, v_now) m
         join public.portion p on p.id = m.portion_id
        where not exists (
                select 1
                  from private.repas_effectifs(v_household, private.jour_de_paris(v_now),
                                               private.jour_de_paris(v_now), v_now) r
                 where r.person_id = auth.uid()
                   and r.meal = case when private.fin_du_repas(private.jour_de_paris(v_now), 'dejeuner') > v_now
                                     then 'dejeuner' else 'diner' end
                   and r.state in ('eaten', 'eaten_other', 'nothing_eaten'))
        group by m.dish_id
        order by m.dish_id
        limit 1),
      jsonb_build_object('kind', case when p_arrival = 'take_out_reminder' then 'nothing_to_take_out'
                                      else 'all_fresh' end)),
    'places', private.lieux_du_frigo(v_household, v_now));
end $$;

-- ── 4. Une ligne du lot ─────────────────────────────────────────────────────

revoke all on function public.frigo_etat(text) from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.frigo_etat(text) to authenticated;
