-- ═══════════════════════════════════════════════════════════════════════════
-- 0242 · CE QUE LE DOSAGE D'UNE HABITUDE LIT (parcours « Aujourd'hui », A10d ; contrat P6)
--
-- `public.dosage_d_une_habitude(habitude, jour)` rend ce que le calcul lit, et rien ne se calcule ici : le dosage est
-- une fonction pure (`domain/dosage.py`, A2), que l'API appelle sur ce qui est rendu. Dans l'ordre :
--  - `aucun_foyer` sans personne ou sans foyer ;
--  - `habitude_introuvable` pour une habitude inconnue ou d'une autre personne, du foyer ou non : le même statut,
--    rien d'elle ;
--  - `popote_au_repos` et `back_at` quand Popote se repose (`private.popote_disponible`, 0233 : une panne du plan IA
--    laisse Popote disponible). Sans Popote, pas de dosage proposé (spec § 8), même pour une habitude obsolète ;
--  - `habitude_obsolete` quand une ligne n'a plus son aliment dans mon foyer, ou que l'aliment a changé d'unité ou
--    de poids depuis l'instantané : jamais un calcul sur une unité réinterprétée. Le mode suit l'unité (« g » ou une
--    pièce), comparer l'unité et le poids suffit. Une habitude d'un ancien foyer l'est donc aussi. De même quand des
--    valeurs corrigées la portent au-delà de 10 000 kcal (arrondi par ligne, comme 0241 l'a jugée) : la borne de
--    l'enregistrement est aussi celle qui garde le calcul court ;
--  - sinon les lignes dans l'ordre, avec les valeurs de l'aliment MAINTENANT (des valeurs corrigées comptent), et la
--    journée de la personne (`private.journee_de`, 0231 : ses repas de ce jour, ses objectifs).
-- `security definer` : `private` est fermé aux clients, comme pour `public.aujourdhui_etat` (0233). La fonction se
-- borne donc elle-même à `auth.uid()` et à son foyer. Lecture seule : ni usage compté, ni verrou.
--
-- COMPATIBLE avec l'appli en ligne : une fonction neuve, en lecture seule, que rien n'appelle encore.
--
-- RETOUR ARRIÈRE :
--   drop function public.dosage_d_une_habitude(uuid, date);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function public.dosage_d_une_habitude(p_habit uuid, p_day date) returns jsonb
language plpgsql stable security definer set search_path = public, pg_temp as $$
declare
  v_person constant uuid := auth.uid();
  v_household constant uuid := public.current_household();
  v_available boolean;
  v_back_at timestamptz;
  v_items jsonb;
  v_obsolete boolean;
begin
  if p_day is null then
    raise exception 'moment_invalide' using errcode = '22023';
  end if;
  if v_person is null or v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if not exists (select 1 from public.habit h where h.id = p_habit and h.person_id = v_person) then
    return jsonb_build_object('status', 'habitude_introuvable');
  end if;

  select d.available, d.back_at into v_available, v_back_at
    from private.popote_disponible(v_household, public.maintenant()) d;
  if not v_available then
    return jsonb_build_object('status', 'popote_au_repos', 'back_at', v_back_at);
  end if;

  select bool_or(a.id is null or a.unite <> i.unit_label or a.unite_g <> i.unit_g)
           or sum(round(a.kcal_100g * case i.mode when 'gram' then i.usual_quantity
                                                 else i.usual_quantity * i.unit_g end / 100)) > 10000,
         jsonb_agg(jsonb_build_object(
           'food_id', i.food_id, 'name', i.name, 'mode', i.mode, 'unit_label', i.unit_label, 'unit_g', i.unit_g,
           'usual_quantity', i.usual_quantity, 'kcal_100g', a.kcal_100g, 'protein_100g', a.protein_100g)
           order by i.position)
    into v_obsolete, v_items
    from public.habit_item i
    left join public.aliment a on a.id = i.food_id and a.household_id = v_household
   where i.habit_id = p_habit;
  if v_obsolete then
    return jsonb_build_object('status', 'habitude_obsolete');
  end if;

  return (
    select jsonb_build_object(
      'status', 'ok',
      'items', v_items,
      'day', jsonb_build_object(
        'energy', j.energy, 'protein', j.protein, 'energy_exact', j.energy_exact, 'protein_exact', j.protein_exact,
        'goals_set', j.goals_set, 'energy_goal', j.energy_goal, 'protein_goal', j.protein_goal))
      from private.journee_de(v_person, p_day) j
  );
end $$;

revoke all on function public.dosage_d_une_habitude(uuid, date)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.dosage_d_une_habitude(uuid, date) to authenticated;
