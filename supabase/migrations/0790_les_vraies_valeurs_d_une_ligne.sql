-- ═══════════════════════════════════════════════════════════════════════════
-- 0790 · DONNER LES VRAIES VALEURS D'UNE LIGNE ESTIMÉE (spec Semaine et Frigo § 6, Aujourd'hui § 5.4)
--
-- Sur le détail d'un jour, « estimé » → « Je les donne » : `public.donne_les_valeurs(p_line, p_version, p_kcal,
-- p_protein_g, …)` remplace les valeurs d'une ligne libre notée par une saisie par celles que la personne donne, pour
-- soi ou pour l'autre membre du foyer, jusqu'à 7 jours en arrière :
--  - la ligne n'est plus estimée (`meal_entry_line.estimated`), sa version monte ; sa quantité et son libellé restent ;
--  - les bornes sont celles d'une ligne libre (0236) : 0 à 5000 kcal entières, 0 à 500 g de protéines au dixième ;
--  - une ligne libre n'a que des kcal et des protéines (0236 écrit 0 pour le reste) : elles suffisent à la rendre
--    exacte ;
--  - un aliment connu (`valeurs_connues`) garde les valeurs de sa copie : elles suivent sa quantité ; une part, ou une
--    ligne de l'ancienne appli, ne se change pas (`ligne_non_modifiable`), comme dans `public.change_une_ligne`.
-- Les refus et la réponse sont ceux de `public.change_une_ligne` (0457) : la ligne à jour, les jauges du jour et le
-- morceau d'« Aujourd'hui ».
--
-- Verrous : ceux de `public.change_une_ligne`, dans son ordre (le repas, la case, puis la ligne) ; le stock n'est pas
-- touché. Un téléphone qui change la quantité et un autre qui donne les valeurs s'attendent ; le second trouve une
-- autre version.
--
-- COMPATIBLE avec l'appli en ligne : une fonction neuve.
--
-- RETOUR ARRIÈRE :
--   drop function public.donne_les_valeurs(uuid, integer, numeric, numeric, date, text);
--   les lignes déjà données le restent, non estimées.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function public.donne_les_valeurs(
  p_line uuid, p_version int, p_kcal numeric, p_protein_g numeric, p_today_day date, p_today_meal text
) returns jsonb
language plpgsql volatile security definer set search_path = public, pg_temp as $$
declare
  v_household constant uuid := public.current_household();
  v_today constant date := private.jour_de_paris(public.maintenant());
  v_path constant jsonpath := '$.blocks.*.lines[*] ? (@.line_id == $id)';
  v_id constant jsonb := jsonb_build_object('id', p_line);
  v_line record;
  v_day jsonb;
begin
  if auth.uid() is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_today_day is null or not coalesce(p_today_meal in ('dejeuner', 'diner'), false) then
    raise exception 'moment_invalide' using errcode = '22023';
  end if;

  select e.person_id, e.day, e.meal, l.portion_id, x.aliment_id, x.food_id into v_line
    from public.meal_extra x
    join public.meal_entry_line l on l.extra_id = x.id
    join public.meal_entry e on e.id = l.entry_id
   where x.id = p_line and x.household_id = v_household
     and e.finalisee and e.cancelled_at is null and not e.tombstone;
  if not found then
    return jsonb_build_object('status', private.ligne_hors_saisie(p_line, v_household),
                              'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
  end if;
  if v_line.portion_id is not null then
    return jsonb_build_object('status', 'ligne_non_modifiable',
                              'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
  end if;
  if v_line.aliment_id is not null or v_line.food_id is not null then
    return jsonb_build_object('status', 'valeurs_connues',
                              'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
  end if;
  if v_line.day < v_today - 7 then
    return jsonb_build_object('status', 'cible_impossible',
                              'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
  end if;
  if not (p_kcal between 0 and 5000 and p_kcal = trunc(p_kcal)
          and p_protein_g between 0 and 500 and p_protein_g = round(p_protein_g, 1)) then
    return jsonb_build_object('status', 'donnees_invalides',
                              'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
  end if;

  perform private.verrouille_le_repas(v_line.person_id, v_line.day, v_line.meal);
  perform 1 from public.meal_slot s
    where s.id = (select x.meal_slot_id from public.meal_extra x where x.id = p_line)
      for update;
  -- Relue sous les verrous : un autre téléphone l'a peut-être changée, retirée, ou a annulé sa saisie.
  select e.person_id, e.day, l.version into v_line
    from public.meal_extra x
    join public.meal_entry_line l on l.extra_id = x.id
    join public.meal_entry e on e.id = l.entry_id
   where x.id = p_line and e.cancelled_at is null
     for update of x, l;
  if not found then
    return jsonb_build_object('status', 'introuvable',
                              'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
  end if;
  if p_version is distinct from v_line.version then
    return jsonb_build_object(
      'status', 'version_perimee',
      'line', jsonb_path_query_first(public.jour_detail(v_line.person_id, v_line.day), v_path, v_id),
      'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
  end if;

  update public.meal_extra x set kcal = p_kcal, protein_g = p_protein_g where x.id = p_line;
  update public.meal_entry_line l set estimated = false, version = l.version + 1 where l.extra_id = p_line;

  v_day := public.jour_detail(v_line.person_id, v_line.day);
  return jsonb_build_object('status', 'ok', 'line', jsonb_path_query_first(v_day, v_path, v_id),
                            'gauges', v_day -> 'gauges',
                            'today', private.morceau_d_aujourdhui(p_today_day, p_today_meal));
end $$;
comment on function public.donne_les_valeurs(uuid, integer, numeric, numeric, date, text) is
  'Semaine § 6 : les kcal et protéines dites remplacent l''estimation d''une ligne libre, qui n''est plus estimée.';

revoke all on function public.donne_les_valeurs(uuid, integer, numeric, numeric, date, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.donne_les_valeurs(uuid, integer, numeric, numeric, date, text) to authenticated;
