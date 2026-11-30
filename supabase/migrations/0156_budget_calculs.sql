-- ═══════════════════════════════════════════════════════════════════════════
-- 0156 · LES RÈGLES DE CALCUL DU BUDGET, EN FONCTIONS SQL PURES (voie Cœur C1, migration C-M1 ; spec Budget § 4, § 5.4, § 10)
--
-- Une seule implémentation de chaque règle : la tuile, l'ouverture du mois par `pg_cron` et l'état du budget l'appellent sans passer par
-- Python. Elles sont dans `public` (une fonction `security invoker` ne peut pas appeler `private.*`), ne lisent aucune table, aucune
-- horloge : rien à protéger, `immutable`. Tout est en centimes (`bigint`). Un oracle Python indépendant les éprouve (tests/unit/oracle_budget.py).
--
-- Entrées : une valeur hors du domaine `budget_centimes` (plus de 10^10 centimes en valeur absolue) lève 23514 AVANT tout calcul ; un
-- argument invalide lève 22023 (22003 pour un total à répartir hors bornes ; date infinie : 22023). Une entrée NULL rend NULL, jamais un
-- chiffre inventé (l'appelant décide d'un `coalesce`) ; seules `budget_repartit` et `budget_parts_du_reste` la refusent (22003, 22023) et
-- `budget_a_une_question` rend faux. Une charge mensuelle n'a pas de mois d'échéance : NULL y est admis.
--
-- DROITS : `authenticated`, `service_role` et `popote_api` exécutent ; `public` et `anon` : rien.
-- COMPATIBLE avec l'appli en ligne : des fonctions et des domaines neufs, aucun objet existant ne change.
-- RETOUR ARRIÈRE : `drop function` de chacune des fonctions ci-dessous, puis `drop domain public.budget_periode, public.budget_centimes`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create domain public.budget_periode as text check (value in ('month', 'quarter', 'year'));
create domain public.budget_centimes as bigint check (value between -10000000000 and 10000000000);

-- L'arrondi des parts : un euro, une seule constante.
create function public.budget_arrondi_des_parts() returns bigint
language sql immutable parallel safe set search_path = pg_catalog as $$ select 100::bigint $$;

-- Au moins cet argent à l'un des deux pour que le reste du mois soit une question (D45) : 1 €.
create function public.budget_seuil_du_reste() returns bigint
language sql immutable parallel safe set search_path = pg_catalog as $$ select 100::bigint $$;

-- Répartit un montant selon des poids (un ou deux), chaque part arrondie à l'euro : 'haut' (supérieur) ou 'bas' (inférieur).
create function public.budget_repartit(p_total_cents public.budget_centimes, p_poids bigint[], p_sens text)
returns bigint[] language plpgsql immutable parallel safe set search_path = pg_catalog as $$
declare
  v_pas constant bigint := public.budget_arrondi_des_parts();
  v_nombre int := cardinality(p_poids);
  v_premier bigint := p_poids[array_lower(p_poids, 1)];
  v_second bigint := p_poids[array_lower(p_poids, 1) + 1];
  v_diviseur bigint;
  v_parts bigint[];
begin
  if p_total_cents is null or p_total_cents < 0 or p_total_cents > 100000000 then
    raise exception 'total_hors_bornes' using errcode = '22003';
  end if;
  if p_sens is null or p_sens not in ('haut', 'bas') or v_nombre is null or v_nombre not between 1 and 2 or array_ndims(p_poids) <> 1 then
    raise exception 'arguments_invalides' using errcode = '22023';
  end if;
  if v_premier is null or v_premier not between 0 and 100000000
     or (v_nombre = 2 and (v_second is null or v_second not between 0 and 100000000)) then
    raise exception 'poids_invalides' using errcode = '22023';
  end if;
  v_diviseur := (v_premier + coalesce(v_second, 0)) * v_pas;
  if v_diviseur <= 0 then
    raise exception 'poids_invalides' using errcode = '22023';
  end if;
  if p_sens = 'haut' then
    v_parts := array[((p_total_cents * v_premier + v_diviseur - 1) / v_diviseur) * v_pas];
    if v_nombre = 2 then
      v_parts := v_parts || (((p_total_cents * v_second + v_diviseur - 1) / v_diviseur) * v_pas);
    end if;
  else
    v_parts := array[(p_total_cents * v_premier / v_diviseur) * v_pas];
    if v_nombre = 2 then
      v_parts := v_parts || ((p_total_cents * v_second / v_diviseur) * v_pas);
    end if;
  end if;
  return v_parts;
end $$;

-- Le montant par mois d'une charge : au centime SUPÉRIEUR, au profit du compte joint ; l'écart va au coussin.
create function public.budget_mensualise(p_montant_cents public.budget_centimes, p_periode public.budget_periode)
returns bigint language plpgsql immutable strict parallel safe set search_path = pg_catalog as $$
declare
  v_mois constant bigint := case p_periode when 'month' then 1 when 'quarter' then 3 else 12 end;
begin
  if p_montant_cents < 0 then
    raise exception 'montant_negatif' using errcode = '22023';
  end if;
  return (p_montant_cents + v_mois - 1) / v_mois;
end $$;

-- Le gardé d'une charge qui ne tombe pas chaque mois (D20) : r = mois écoulés depuis la dernière échéance, ce mois compris, 0 le mois d'une
-- échéance ; mensualité × r sans jamais dépasser le montant ; le mois de l'échéance : le montant entier. 0 pour une charge mensuelle.
-- Il retombe à 0 quand l'opération est vue : c'est `budget_reserve` qui le dit.
create function public.budget_garde_du_mois(p_montant_cents public.budget_centimes, p_periode public.budget_periode, p_mois_d_echeance int, p_mois int)
returns bigint language plpgsql immutable parallel safe set search_path = pg_catalog as $$
declare
  v_mois constant int := case p_periode when 'quarter' then 3 when 'year' then 12 end;
  v_ecoules int;
begin
  if p_montant_cents is null or p_periode is null then
    return null;
  end if;
  if p_periode = 'month' then
    return 0;
  end if;
  if p_mois_d_echeance is null or p_mois is null then
    return null;
  end if;
  if p_mois_d_echeance not between 1 and 12 or p_mois not between 1 and 12 then
    raise exception 'mois_invalide' using errcode = '22023';
  end if;
  v_ecoules := (((p_mois - p_mois_d_echeance) % v_mois) + v_mois) % v_mois;
  if v_ecoules = 0 then
    return p_montant_cents;
  end if;
  return least(p_montant_cents, public.budget_mensualise(p_montant_cents, p_periode) * v_ecoules);
end $$;

-- La réserve d'une charge fixe : UNE seule, jamais deux (tableau « Ce qui est réservé » de la spec).
--   `p_passee` : l'opération est vue (validée ou estimée), ou la charge est avancée, ou elle est EN ATTENTE chez la banque (déjà
--   retranchée comme opération en attente). Mensuelle : son montant tant qu'elle n'est pas passée ; non mensuelle : son gardé.
create function public.budget_reserve(p_montant_cents public.budget_centimes, p_periode public.budget_periode, p_mois_d_echeance int, p_mois int, p_passee boolean)
returns bigint language sql immutable parallel safe set search_path = pg_catalog as $$
  select case when p_montant_cents is null or p_periode is null or p_passee is null then null
              when p_passee then 0
              when p_periode = 'month' then p_montant_cents
              else public.budget_garde_du_mois(p_montant_cents, p_periode, p_mois_d_echeance, p_mois) end $$;

-- Ce qui manquera à l'échéance d'une charge posée en cours de cycle (D20) : le montant moins la mensualité des mois collectés (du premier mois
-- au mois d'échéance compris, au plus un cycle). Ajouté aux virements de ce mois-là, selon le partage. 0 pour une charge mensuelle.
create function public.budget_manque_d_echeance(p_montant_cents public.budget_centimes, p_periode public.budget_periode, p_premier_mois date, p_mois_d_echeance date)
returns bigint language plpgsql immutable parallel safe set search_path = pg_catalog as $$
declare
  v_cycle constant int := case p_periode when 'quarter' then 3 when 'year' then 12 end;
  v_collectes int;
begin
  if p_montant_cents is null or p_periode is null then
    return null;
  end if;
  if p_periode = 'month' then
    return 0;
  end if;
  if p_premier_mois is null or p_mois_d_echeance is null then
    return null;
  end if;
  if not isfinite(p_premier_mois) or not isfinite(p_mois_d_echeance) then
    raise exception 'date_infinie' using errcode = '22023';
  end if;
  v_collectes := least(v_cycle, greatest(0, (extract(year from p_mois_d_echeance) * 12 + extract(month from p_mois_d_echeance))::int
                                         - (extract(year from p_premier_mois) * 12 + extract(month from p_premier_mois))::int + 1));
  return p_montant_cents - least(p_montant_cents, public.budget_mensualise(p_montant_cents, p_periode) * v_collectes);
end $$;

-- Le surplus d'arrondi du mois (D23) : ce que les parts arrondies à l'euro apportent de plus que le total exact. Il va au coussin.
create function public.budget_surplus_d_arrondi(p_parts_cents bigint[], p_total_cents public.budget_centimes) returns bigint
language sql immutable strict parallel safe set search_path = pg_catalog as $$
  select coalesce((select sum(p) from unnest(p_parts_cents) as p), 0) - p_total_cents $$;

-- L'euro inférieur, y compris pour un montant négatif (−4 150 donne −4 200 : « Il manque 42 € »). Entrée `bigint` nue : elle reçoit des sommes
-- que les fonctions appelantes ont déjà bornées par le domaine.
create function public.budget_plancher_euro(p_cents bigint) returns bigint
language sql immutable strict parallel safe set search_path = pg_catalog as $$ select p_cents - (((p_cents % 100) + 100) % 100) $$;

-- « Pour finir le mois » et « par jour » : le solde comptable, moins ce qui est en attente chez la banque (une fois), moins ce qui est réservé,
-- moins le coussin, moins ce qui est mis de côté (D45) ; euro inférieur. « Par jour » : ce montant divisé par les jours qui restent,
-- euro inférieur ; nul sous 0 et sans jour restant.
create function public.budget_finir_le_mois(p_solde_cents public.budget_centimes, p_en_attente_cents public.budget_centimes, p_reserve_cents public.budget_centimes,
                                             p_coussin_cents public.budget_centimes, p_mis_de_cote_cents public.budget_centimes, p_jours_restants int)
returns table (amount_cents bigint, per_day_cents bigint) language sql immutable parallel safe set search_path = pg_catalog as $$
  with m as (select public.budget_plancher_euro(p_solde_cents - p_en_attente_cents - p_reserve_cents - p_coussin_cents - p_mis_de_cote_cents) as montant)
  select m.montant, case when m.montant >= 0 and p_jours_restants >= 1 then ((m.montant / p_jours_restants) / 100) * 100 end from m
$$;

-- Sans banque : les virements ANNONCÉS du mois, plus le gardé et le coussin REPORTÉS des mois passés, moins les dépenses notées.
create function public.budget_solde_sans_banque(p_annonces_cents public.budget_centimes, p_report_garde_cents public.budget_centimes,
                                                 p_report_coussin_cents public.budget_centimes, p_depenses_notees_cents public.budget_centimes)
returns bigint language sql immutable strict parallel safe set search_path = pg_catalog as $$
  select p_annonces_cents + p_report_garde_cents + p_report_coussin_cents - p_depenses_notees_cents $$;

-- Au point du mois : une charge qui ne tombe pas chaque mois compte pour sa MENSUALITÉ, pas pour son débit ; une charge mensuelle, pour son débit réel.
create function public.budget_compte_au_point(p_montant_cents public.budget_centimes, p_periode public.budget_periode, p_debit_cents public.budget_centimes)
returns bigint language sql immutable strict parallel safe set search_path = pg_catalog as $$
  select case when p_periode = 'month' then p_debit_cents else public.budget_mensualise(p_montant_cents, p_periode) end $$;

-- Les jours qui restent dans le mois, aujourd'hui compris.
create function public.budget_jours_restants(p_jour date) returns int
language plpgsql immutable strict parallel safe set search_path = pg_catalog as $$
begin
  if not isfinite(p_jour) then
    raise exception 'date_infinie' using errcode = '22023';
  end if;
  return ((date_trunc('month', p_jour::timestamp) + interval '1 month')::date - p_jour)::int;
end $$;

-- Le virement du mois : jamais sous 0 € ; ce qui dépasse (avances, report) est reporté au mois suivant. Rien ne se perd :
-- amount_cents − carry_out_cents = part + ajustement + manque − avances − report.
create function public.budget_virement(p_part_cents public.budget_centimes, p_ajustement_cents public.budget_centimes, p_manque_cents public.budget_centimes,
                                        p_avances_cents public.budget_centimes, p_report_cents public.budget_centimes)
returns table (amount_cents bigint, carry_out_cents bigint) language sql immutable parallel safe set search_path = pg_catalog as $$
  with t as (select p_part_cents + p_ajustement_cents + p_manque_cents - p_avances_cents - p_report_cents as net)
  select case when net >= 0 then net when net < 0 then 0 end,
         case when net < 0 then -net when net >= 0 then 0 end
    from t
$$;

-- Le reste ou le manque du point : le reste à l'euro inférieur, le manque à l'euro supérieur ; l'écart d'arrondi va au coussin, pas au reste.
create function public.budget_point(p_prevu_cents public.budget_centimes, p_depense_cents public.budget_centimes)
returns table (leftover_cents bigint, shortfall_cents bigint) language sql immutable parallel safe set search_path = pg_catalog as $$
  with t as (select p_prevu_cents - p_depense_cents as ecart)
  select case when ecart >= 0 then public.budget_plancher_euro(ecart) when ecart < 0 then 0 end,
         case when ecart < 0 then -public.budget_plancher_euro(ecart) when ecart >= 0 then 0 end
    from t
$$;

-- La part du revenu qu'une part représente : pourcentage entier, demi vers le haut ; nul si le revenu n'est pas positif ou la part négative.
create function public.budget_effort_percent(p_part_cents public.budget_centimes, p_revenu_cents public.budget_centimes) returns int
language sql immutable strict parallel safe set search_path = pg_catalog as $$
  select case when p_revenu_cents > 0 and p_part_cents >= 0 then least(100000, (p_part_cents * 200 + p_revenu_cents) / (p_revenu_cents * 2))::int end $$;

-- Le jour où les virements du mois suivant sont préparés (D46) : le 29 du mois, ou son dernier jour s'il n'a pas de 29.
create function public.budget_jour_de_preparation(p_mois date) returns date
language plpgsql immutable strict parallel safe set search_path = pg_catalog as $$
begin
  if not isfinite(p_mois) then
    raise exception 'date_infinie' using errcode = '22023';
  end if;
  return least(date_trunc('month', p_mois::timestamp)::date + 28,
               (date_trunc('month', p_mois::timestamp) + interval '1 month' - interval '1 day')::date);
end $$;

-- Le reste du mois réparti selon les poids (D45) : les parts et l'écart que l'arrondi ne distribue pas (au coussin).
-- Avec 'bas' (le seul sens du reste) : somme des parts + écart = reste, chaque part est un multiple de 100 et ne dépasse pas le reste ;
-- avec 'haut', l'écart est négatif : c'est ce que l'arrondi ajoute.
create function public.budget_parts_du_reste(p_reste_cents public.budget_centimes, p_poids bigint[], p_sens text)
returns table (parts bigint[], ecart_au_coussin bigint) language sql immutable parallel safe set search_path = pg_catalog as $$
  select r.repartition, p_reste_cents - (select coalesce(sum(x), 0) from unnest(r.repartition) as x)
    from (select public.budget_repartit(p_reste_cents, p_poids, p_sens) as repartition) as r
$$;

-- Le reste mérite une question aux deux si l'un des deux en reçoit au moins le seuil (1 €).
create function public.budget_a_une_question(p_parts_cents bigint[]) returns boolean
language sql immutable parallel safe set search_path = pg_catalog as $$
  select exists (select 1 from unnest(p_parts_cents) as p where p >= public.budget_seuil_du_reste()) $$;

do $$
declare f regprocedure;
begin
  for f in select p.oid::regprocedure from pg_catalog.pg_proc p join pg_catalog.pg_namespace n on n.oid = p.pronamespace
            where n.nspname = 'public' and p.proname = any (array['budget_arrondi_des_parts', 'budget_seuil_du_reste', 'budget_repartit', 'budget_mensualise',
              'budget_garde_du_mois', 'budget_reserve', 'budget_manque_d_echeance', 'budget_surplus_d_arrondi', 'budget_plancher_euro', 'budget_finir_le_mois',
              'budget_solde_sans_banque', 'budget_compte_au_point', 'budget_jours_restants', 'budget_virement', 'budget_point', 'budget_effort_percent',
              'budget_jour_de_preparation', 'budget_parts_du_reste', 'budget_a_une_question'])
  loop
    execute format('revoke all on function %s from public, anon', f);
    execute format('grant execute on function %s to authenticated, service_role, popote_api', f);
  end loop;
end $$;
