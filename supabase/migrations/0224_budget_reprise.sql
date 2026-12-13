-- ═══════════════════════════════════════════════════════════════════════════
-- 0224 · LA REPRISE DE L'ANCIEN BUDGET, EN BROUILLON (voie Cœur C13, migration C-M10 ; décision D13)
--
-- `public.budget_reprend_l_ancien()` pose dans le brouillon du foyer ce que l'ancien budget savait :
--   - le revenu de chaque membre : son dernier montant daté au plus tard aujourd'hui (`revenu`), sur une place qui n'en a pas encore ;
--   - la règle de partage (`regle_partage`) : `prorata` devient `income`, `moitie` devient `half`, si le brouillon n'en a pas ;
--   - les charges non archivées et pas finies (`charge`, `charge_participant`) : deux participants ou plus font une charge à deux, un
--     seul une charge de sa place ; mêmes périodes ; `au_fil` devient un poste, les autres façons une charge fixe ; la catégorie
--     devient un thème par la table de `budget_theme_de_l_ancien` ; une charge déjà là (même portée, même place, même nom
--     comparable, qu'elle ait une pastille ou non) n'est pas reprise une seconde fois.
-- Rien d'autre n'est repris : ni saisies, factures, relevés et clôtures (remis à zéro le 22/10, un autre modèle de calcul : on ne
-- reconstruit pas de faux virements), ni l'épargne, ni les comptes et enveloppes. Les anciennes tables ne sont que lues, bornées au
-- foyer de l'appelant (`household_id = current_household()`, comme leur RLS) ; aucune n'est modifiée.
--
-- L'échéance d'une charge non mensuelle n'existe pas dans l'ancien modèle : elle reste vide et se demande. D'où trois changements :
--   1. `budget_charge_echeance` permet une charge non mensuelle sans échéance (une charge mensuelle n'en a toujours pas) ;
--   2. deux déclencheurs gardent cette absence au brouillon : une telle charge ne s'écrit que dans un plan `drafting`, et le plan n'en
--      sort pas tant qu'il en reste une (les calculs du mois posé lisent l'échéance) ;
--   3. `private.budget_ce_qui_manque` (0162) gagne `echeance_manquante` : le brouillon n'est pas validable avant.
-- La pose (`budget_pose_une_charge`) et la correction exigent toujours une échéance : c'est la correction qui la donne.
--
-- La date est celle du serveur (`public.aujourdhui()`), jamais un argument : une personne ne choisit pas sa date (B19).
--
-- DROITS : `authenticated` seul exécute la fonction publique ; les aides de `private` ne sont exécutables par aucun rôle.
-- COMPATIBLE avec l'appli en ligne : une fonction neuve, une contrainte élargie, deux déclencheurs qui ne refusent rien de ce qu'elle
-- écrit ; le motif `echeance_manquante` n'apparaît qu'après une reprise, que seule la version qui le connaît déclenche.
-- RETOUR ARRIÈRE : `delete from public.budget_charge where period <> 'month' and due_month is null` (des brouillons repris), puis
-- `drop trigger budget_charge_echeance_du_brouillon on public.budget_charge`, `drop trigger budget_plan_echeances on
-- public.budget_plan`, `drop function` de `public.budget_reprend_l_ancien()`, `private.budget_theme_de_l_ancien(text)`,
-- `private.budget_garde_l_echeance()` et `private.budget_garde_les_echeances_du_plan()`, la contrainte rétablie
-- (`check ((period = 'month') = (due_month is null))`) et `private.budget_ce_qui_manque` reprise de 0162.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.budget_charge
  drop constraint budget_charge_echeance,
  add constraint budget_charge_echeance check (period <> 'month' or due_month is null);

create function private.budget_garde_l_echeance() returns trigger
language plpgsql set search_path = '' as $$
begin
  if new.period <> 'month' and new.due_month is null
     and not exists (select 1 from public.budget_plan where household_id = new.household_id and state = 'drafting') then
    raise exception 'echeance_manquante' using errcode = '23514';
  end if;
  return new;
end $$;

create function private.budget_garde_les_echeances_du_plan() returns trigger
language plpgsql set search_path = '' as $$
begin
  if exists (select 1 from public.budget_charge where household_id = new.household_id and period <> 'month' and due_month is null) then
    raise exception 'echeance_manquante' using errcode = '23514';
  end if;
  return new;
end $$;

create trigger budget_charge_echeance_du_brouillon before insert or update on public.budget_charge
  for each row execute function private.budget_garde_l_echeance();
create trigger budget_plan_echeances before update of state on public.budget_plan
  for each row when (old.state = 'drafting' and new.state <> 'drafting')
  execute function private.budget_garde_les_echeances_du_plan();

-- Ce qui manque à un budget pour être posé, dans l'ordre de la spec ; vide quand il est complet. Seul ajout à 0162 : l'échéance.
create or replace function private.budget_ce_qui_manque(p_foyer uuid) returns text[]
language plpgsql stable set search_path = '' as $$
declare
  v_regle constant text := (select share_rule from public.budget_plan where household_id = p_foyer);
  v_places constant public.budget_seat[] := array(select s from public.budget_seat s where s.household_id = p_foyer order by s.slot);
  v_manque text[] := '{}';
begin
  if cardinality(v_places) <> 2 then
    v_manque := array_append(v_manque, 'place_de_l_autre_manquante');
  end if;
  if exists (select 1 from unnest(v_places) as p where p.income_cents is null) then
    v_manque := array_append(v_manque, 'revenu_manquant');
  end if;
  if not exists (select 1 from public.budget_charge where household_id = p_foyer and scope = 'shared') then
    v_manque := array_append(v_manque, 'aucune_charge_a_deux');
  end if;
  if cardinality(v_places) = 2 then
    if v_regle is null then
      v_manque := array_append(v_manque, 'regle_manquante');
    elsif v_regle = 'income' and not exists (select 1 from unnest(v_places) as p where p.income_cents is null)
          and (select sum(p.income_cents) from unnest(v_places) as p) = 0 then
      v_manque := array_append(v_manque, 'revenus_nuls');
    elsif v_regle = 'custom' and exists (select 1 from unnest(v_places) as p where p.share_bps is null) then
      v_manque := array_append(v_manque, 'parts_manquantes');
    end if;
  end if;
  if exists (select 1 from public.budget_charge where household_id = p_foyer and period <> 'month' and due_month is null) then
    v_manque := array_append(v_manque, 'echeance_manquante');
  end if;
  return v_manque;
end $$;

-- La table des catégories de l'ancien budget vers les thèmes du catalogue. « Impôts » va au logement (la taxe foncière y est),
-- « Autre » aux loisirs : la personne revoit chaque charge reprise avant de valider.
create function private.budget_theme_de_l_ancien(p_categorie text) returns smallint
language sql immutable set search_path = '' as $$
  select t.theme from (values ('maison', 1::smallint), ('impots', 1::smallint), ('credits', 2::smallint), ('auto', 3::smallint),
                              ('vie_courante', 4::smallint), ('abonnements', 5::smallint), ('sante', 6::smallint),
                              ('autre', 6::smallint)) as t (categorie, theme)
   where t.categorie = p_categorie $$;

-- Reprend l'ancien budget du foyer dans son brouillon (créé s'il n'existe pas). Rejouée, elle ne double rien : un revenu ou une
-- règle déjà dits restent, une charge déjà là compte dans `already_there`. Rend des nombres, jamais une donnée.
create function public.budget_reprend_l_ancien() returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_jour constant date := public.aujourdhui();
  v_plan public.budget_plan;
  v_regle text;
  v_regle_prise boolean := false;
  v_revenus int;
  v_a_deux int := 0;
  v_a_soi int := 0;
  v_deja_la int := 0;
  v_ecartees int := 0;
  v_ancienne record;
  v_portee text;
  v_place uuid;
  v_periode text;
  v_nature text;
  v_nom text;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_plan from public.budget_plan where household_id = v_foyer;
  if found and v_plan.state <> 'drafting' then
    return jsonb_build_object('status', 'plan_non_modifiable', 'state', v_plan.state);
  end if;
  insert into public.budget_plan (household_id, author_id) values (v_foyer, v_personne) on conflict (household_id) do nothing;
  perform private.budget_lie_les_membres(v_foyer, v_personne);
  select * into v_plan from public.budget_plan where household_id = v_foyer;

  -- Le dernier revenu daté de chaque membre ; hors des bornes du budget, il n'est pas repris (le précédent non plus : il est périmé).
  with dernier as (
    select distinct on (r.user_profile_id) r.user_profile_id, r.net_mensuel_cents
      from public.revenu r
     where r.household_id = v_foyer and r.valid_from <= v_jour
     order by r.user_profile_id, r.valid_from desc)
  update public.budget_seat s set income_cents = d.net_mensuel_cents
    from dernier d
   where s.household_id = v_foyer and s.person_id = d.user_profile_id and s.income_cents is null
     and d.net_mensuel_cents between 0 and 9999900;
  get diagnostics v_revenus = row_count;

  -- La règle n'a de sens qu'à deux places ; « selon les revenus » attend des revenus non nuls, comme `budget_choisit_le_partage`.
  select case r.cle when 'prorata' then 'income' else 'half' end into v_regle
    from public.regle_partage r
   where r.household_id = v_foyer and r.valid_from <= v_jour
   order by r.valid_from desc limit 1;
  if v_regle is not null and v_plan.share_rule is null
     and (select count(*) from public.budget_seat where household_id = v_foyer) = 2
     and (v_regle = 'half' or (select coalesce(sum(income_cents), 0) from public.budget_seat where household_id = v_foyer) > 0) then
    update public.budget_plan set share_rule = v_regle where household_id = v_foyer;
    v_regle_prise := true;
  end if;

  for v_ancienne in
    select btrim(c.libelle) as libelle, c.montant_cents::bigint as montant_cents, c.periodicite, c.mode,
           private.budget_theme_de_l_ancien(c.categorie) as theme,
           array(select s.id from public.charge_participant cp
                   join public.budget_seat s on s.person_id = cp.user_profile_id and s.household_id = v_foyer
                  where cp.charge_id = c.id order by s.slot) as places
      from public.charge c
     where c.household_id = v_foyer and c.archive_le is null and (c.fin is null or c.fin >= v_jour)
     order by c.created_at, c.id
  loop
    v_portee := case when cardinality(v_ancienne.places) >= 2 then 'shared' when cardinality(v_ancienne.places) = 1 then 'seat' end;
    v_place := case when v_portee = 'seat' then v_ancienne.places[1] end;
    v_periode := case v_ancienne.periodicite when 'mensuel' then 'month' when 'trimestriel' then 'quarter' else 'year' end;
    v_nature := case when v_ancienne.mode = 'au_fil' then 'post' else 'fixed' end;
    v_nom := public.nom_comparable(v_ancienne.libelle);
    -- L'échéance absente se demande ensuite : le contrôle commun de la pose la suppose dite.
    if v_portee is null
       or private.budget_refus_de_charge(v_ancienne.libelle, null, v_ancienne.theme, v_ancienne.montant_cents, v_periode,
                                         case when v_periode <> 'month' then 1::smallint end, v_nature) is not null then
      v_ecartees := v_ecartees + 1;
    elsif exists (select 1 from public.budget_charge
                   where household_id = v_foyer and scope = v_portee and owner_seat_id is not distinct from v_place
                     and public.nom_comparable(label) = v_nom) then
      v_deja_la := v_deja_la + 1;
    else
      insert into public.budget_charge (id, household_id, scope, owner_seat_id, label, theme, amount_cents, period, nature, natural_key)
      values (gen_random_uuid(), v_foyer, v_portee, v_place, v_ancienne.libelle, v_ancienne.theme, v_ancienne.montant_cents,
              v_periode, v_nature, 'l:' || v_nom);
      if v_portee = 'shared' then v_a_deux := v_a_deux + 1; else v_a_soi := v_a_soi + 1; end if;
    end if;
  end loop;

  return jsonb_build_object(
    'status', 'ok',
    'plan_version', (select version from public.budget_plan where household_id = v_foyer),
    'incomes', v_revenus,
    'share_rule', v_regle_prise,
    'shared_charges', v_a_deux,
    'seat_charges', v_a_soi,
    'already_there', v_deja_la,
    'skipped', v_ecartees,
    'missing_due_months', (select count(*) from public.budget_charge
                            where household_id = v_foyer and period <> 'month' and due_month is null));
end $$;

revoke all on function private.budget_garde_l_echeance(), private.budget_garde_les_echeances_du_plan(),
  private.budget_theme_de_l_ancien(text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.budget_reprend_l_ancien()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_reprend_l_ancien() to authenticated;
