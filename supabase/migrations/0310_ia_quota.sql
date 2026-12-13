-- ═══════════════════════════════════════════════════════════════════════════
-- 0310 · LE QUOTA DE DÉPENSE DE L'ASSISTANT (plan socle 0.5 IA, I4a)
--
-- Un seul compteur de dépense, en micro-dollars (µ$, l'unité de la facture du palier payant), et quatre lignes
-- d'agrégat par appel : le global du mois, le foyer du mois, le foyer du jour, la personne du jour. Le jour court de
-- 6 h à 6 h (Paris), le mois du 1er à 6 h au 1er suivant à 6 h. Avant chaque appel payant, l'API réserve le pire
-- cas (`private.ia_reserve`) ; après, elle règle le coût réel (`private.ia_regle`). Une réservation que personne ne
-- règle (processus tué, client coupé) est imputée en entier au bout de 5 minutes (`private.ia_reserve_expirees`).
-- Un appel gratuit réserve 0 µ$ : il ne passe que le kill switch et le garde-fou par personne, rien n'est écrit.
--
-- Les plafonds :
--   - jour du foyer : `instance_setting.ia_plafond_jour_microusd` ;
--   - personne : 60 % du plafond du jour (une limite de débit : un membre ne vide pas le portefeuille de l'autre) ;
--   - mois du foyer : `least(household.llm_monthly_cap_eur, ia_plafond_foyer_max_eur)` en euros : un membre peut
--     baisser son plafond, jamais le relever au-delà du maximum ;
--   - global du mois : `llm_global_monthly_cap_eur` (le réglage de 0007, absent : 0, comme `llm_global_budget_remaining`) ;
--   - solde prépayé : `ia_solde_prepaye_microusd`, déclaré à chaque recharge, décompté au règlement, moins ce que
--     les appels en vol tiennent déjà.
-- Les plafonds en euros sont convertis au taux de `ia_taux_change` (ajout seulement), le plus récent déjà valable ;
-- aucun taux valable : un appel payant lève, il ne passe jamais à un taux deviné.
--
-- Ordre des verrous, celui de `docs/securite.md` : `ia_reserve` prend d'abord le foyer puis la personne (`for key
-- share` : il n'attend qu'une suppression), comme la suppression d'un compte ou d'un foyer qui descend ensuite vers
-- leurs lignes ; puis, partout, la réservation (quand il y en a une), les lignes d'agrégat dans l'ordre global,
-- foyer-mois, foyer-jour, personne-jour, et enfin le réglage du solde.
--
-- L'effacement : `private.efface_ia_quota(p_person)` est la fonction « par objet » que le répartiteur
-- `private.efface_l_ia_de` (0.4ter F3, corps en I2b) appellera ; il n'existe pas encore, sa ligne viendra avec lui.
-- La suppression d'un compte n'attend pas : les clés étrangères emportent ses agrégats et le détachent de ses
-- réservations.
--
-- COMPATIBLE avec l'appli en ligne : tables, fonctions et réglages neufs ; `household.llm_monthly_cap_eur` et
-- `llm_usage` ne sont pas modifiés (l'ancienne appli continue de les lire).
--
-- Retour arrière (les réservations en vol sont perdues : rien ne les règle plus) :
--   select cron.unschedule('ia-reserve-expirees');   -- si pg_cron est là
--   drop function private.ia_reserve(uuid, uuid, bigint), private.ia_regle(uuid, bigint),
--     private.ia_reserve_expirees(), private.ia_impute(public.ia_reservation, bigint, text),
--     private.efface_ia_quota(uuid), private.ia_taux_courant(timestamptz), private.ia_fenetres(timestamptz);
--   drop table public.ia_quota, public.ia_reservation, public.ia_taux_change;
--   drop function private.ia_taux_change_ajout_seulement();
--   revoke usage on schema private from popote_api;
--   alter policy instance_setting_read on public.instance_setting using (true);
--   delete from public.instance_setting where key in ('assistant_actif', 'ia_paliers_coupes',
--     'ia_plafond_jour_microusd', 'ia_plafond_foyer_max_eur', 'ia_solde_prepaye_microusd', 'ia_seuil_jaune_pct');
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

grant usage on schema private to popote_api;

-- ── 1. Le taux de change : ajout seulement ──────────────────────────────────
create table public.ia_taux_change (
  version        integer primary key check (version > 0),
  usd_par_eur    numeric(12, 6) not null check (usd_par_eur > 0),
  valable_depuis timestamptz not null,
  cree_le        timestamptz not null default now()
);

create function private.ia_taux_change_ajout_seulement() returns trigger
language plpgsql set search_path = '' as $$
begin
  raise exception 'ia_taux_change : ajout seulement (un nouveau taux est une nouvelle version)'
    using errcode = 'insufficient_privilege';
end $$;

create trigger ia_taux_change_ajout_seulement before update or delete on public.ia_taux_change
  for each row execute function private.ia_taux_change_ajout_seulement();
create trigger ia_taux_change_ajout_seulement_vidage before truncate on public.ia_taux_change
  for each statement execute function private.ia_taux_change_ajout_seulement();

-- Conservateur : 1,00 $ pour 1 € sous-estime le plafond en dollars tant que l'euro vaut plus.
insert into public.ia_taux_change (version, usd_par_eur, valable_depuis)
values (1, 1.00, '2026-11-13 00:00:00 Europe/Paris');

-- Le taux le plus récent déjà valable à cet instant ; aucune ligne avant la première.
create function private.ia_taux_courant(p_instant timestamptz)
returns table (version integer, usd_par_eur numeric)
language sql stable security definer set search_path = '' as $$
  select t.version, t.usd_par_eur from public.ia_taux_change t
   where t.valable_depuis <= p_instant
   order by t.valable_depuis desc, t.version desc
   limit 1
$$;

-- ── 2. Les fenêtres : de 6 h à 6 h, heure de Paris ──────────────────────────
-- À 05:59 de Paris, c'est encore la veille ; à 06:00, le jour neuf. Les jours de changement d'heure durent 23 ou 25 h.
create function private.ia_fenetres(p_instant timestamptz)
returns table (debut_jour timestamptz, fin_jour timestamptz, debut_mois timestamptz, fin_mois timestamptz)
language sql stable security definer set search_path = '' as $$
  with l as (select (p_instant at time zone 'Europe/Paris') - interval '6 hours' as decale)
  select (pg_catalog.date_trunc('day', l.decale) + interval '6 hours') at time zone 'Europe/Paris',
         (pg_catalog.date_trunc('day', l.decale) + interval '1 day 6 hours') at time zone 'Europe/Paris',
         (pg_catalog.date_trunc('month', l.decale) + interval '6 hours') at time zone 'Europe/Paris',
         (pg_catalog.date_trunc('month', l.decale) + interval '1 month 6 hours') at time zone 'Europe/Paris'
    from l
$$;

-- ── 3. Les réservations et les agrégats ─────────────────────────────────────
-- Créée AVANT `ia_quota` : à la suppression d'un compte, les actions des clés étrangères de `user_profile` se
-- déclenchent dans l'ordre de leur création ; la réservation passe donc avant les agrégats, comme dans `ia_regle`.
-- Pas de clé étrangère vers le foyer : une réservation en vol d'un foyer supprimé doit encore expirer, sans quoi
-- la réserve qu'elle tient sur la ligne globale ne serait jamais rendue.
create table public.ia_reservation (
  id               uuid primary key default gen_random_uuid(),
  household_id     uuid not null,
  person_id        uuid references public.user_profile (id) on delete set null,
  debut_jour       timestamptz not null,
  debut_mois       timestamptz not null,
  montant_microusd bigint not null check (montant_microusd > 0),
  taux_version     integer not null references public.ia_taux_change (version),
  cree_le          timestamptz not null,
  expire_a         timestamptz not null,
  regle_le         timestamptz,
  cout_microusd    bigint check (cout_microusd >= 0),
  issue            text check (issue in ('reglee', 'expiree')),
  check ((regle_le is null) = (cout_microusd is null) and (regle_le is null) = (issue is null))
);
create index ia_reservation_en_vol on public.ia_reservation (expire_a) where regle_le is null;
create index ia_reservation_reglees on public.ia_reservation (regle_le) where regle_le is not null;
create index ia_reservation_personne on public.ia_reservation (person_id) where person_id is not null;
create index ia_reservation_foyer on public.ia_reservation (household_id);

create table public.ia_quota (
  id                uuid primary key default gen_random_uuid(),
  portee            text not null check (portee in ('global_mois', 'foyer_mois', 'foyer_jour', 'personne_jour')),
  household_id      uuid references public.household (id) on delete cascade,
  person_id         uuid references public.user_profile (id) on delete cascade,
  debut             timestamptz not null,
  consomme_microusd bigint not null default 0 check (consomme_microusd >= 0),
  reserve_microusd  bigint not null default 0 check (reserve_microusd >= 0),
  check ((household_id is null) = (portee = 'global_mois') and (person_id is null) = (portee <> 'personne_jour')),
  unique nulls not distinct (portee, household_id, person_id, debut)
);
create index ia_quota_personne on public.ia_quota (person_id) where person_id is not null;

-- Aucun rôle ne lit ni n'écrit ces tables : tout passe par les fonctions ci-dessous. Un membre ne lit donc ni le
-- détail d'un autre membre, ni celui de son foyer (le reste se lit en pourcentages, par `ia_limite()`, I4b).
alter table public.ia_taux_change enable row level security;
alter table public.ia_taux_change force row level security;
alter table public.ia_reservation enable row level security;
alter table public.ia_reservation force row level security;
alter table public.ia_quota enable row level security;
alter table public.ia_quota force row level security;
revoke all on table public.ia_taux_change, public.ia_reservation, public.ia_quota
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 4. Les réglages ─────────────────────────────────────────────────────────
-- Les montants de la v3 du plan (§ 10) : 1,00 $ par jour, 15 € par mois au plus ; ceux de `llm-config.yaml` (un test
-- les compare). Le solde part de 0 : le payant reste fermé tant que le propriétaire n'a pas déclaré sa recharge.
-- Les membres lisent les réglages de l'instance, sauf le solde : il baisse à chaque appel réglé, et dirait à un
-- foyer quand et combien les autres se servent de l'assistant.
insert into public.instance_setting (key, value) values
  ('assistant_actif', '{"enabled": true}'),
  ('ia_paliers_coupes', '{"tiers": []}'),
  ('ia_plafond_jour_microusd', '{"amount": 1000000}'),
  ('ia_plafond_foyer_max_eur', '{"amount": 15}'),
  ('ia_solde_prepaye_microusd', '{"amount": 0}'),
  ('ia_seuil_jaune_pct', '{"percent": null}')
on conflict (key) do nothing;

alter policy instance_setting_read on public.instance_setting using (key <> 'ia_solde_prepaye_microusd');

-- ── 5. Réserver ─────────────────────────────────────────────────────────────
-- Refus : `cause` parmi off (kill switch), balance (solde prépayé), global, month, day, person ; `retour_a` dit quand
-- la limite se lève (null si personne ne le sait : kill switch, solde). Les causes sont rendues de la plus durable à la
-- plus courte. Jamais lire-puis-écrire : les lignes sont créées si besoin, verrouillées, vérifiées, puis écrites,
-- dans la même transaction ; le premier appel du jour est vérifié comme les autres.
create function private.ia_reserve(p_foyer uuid, p_personne uuid, p_micros_max bigint)
returns table (ok boolean, reservation uuid, cause text, retour_a timestamptz)
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_maintenant timestamptz := public.maintenant();
  v_fenetre record;
  v_taux record;
  v_plafond_jour bigint;
  v_plafond_personne bigint;
  v_plafond_mois bigint;
  v_maximum_foyer numeric;
  v_plafond_global bigint;
  v_solde bigint;
  v_global public.ia_quota;
  v_mois public.ia_quota;
  v_jour public.ia_quota;
  v_personne public.ia_quota;
  v_tenu bigint;
  v_id uuid;
begin
  if p_foyer is null or p_personne is null or p_micros_max is null or p_micros_max < 0 then
    raise exception 'réservation invalide' using errcode = 'invalid_parameter_value';
  end if;
  -- Le foyer, puis la personne, avant toute ligne : une suppression en cours les tient, et la réservation l'attend
  -- ici au lieu de former un cycle avec ses cascades. Ces verrous gardent aussi la personne dans le foyer jusqu'à
  -- la fin de la transaction.
  perform from public.household where id = p_foyer for key share;
  perform from public.user_profile where id = p_personne and household_id = p_foyer for key share;
  if not found then
    raise exception 'la personne n''est pas du foyer' using errcode = 'invalid_parameter_value';
  end if;
  if not coalesce((select (s.value ->> 'enabled')::boolean from public.instance_setting s
                    where s.key = 'assistant_actif'), false) then
    return query select false, null::uuid, 'off'::text, null::timestamptz;
    return;
  end if;
  select * into v_fenetre from private.ia_fenetres(v_maintenant);
  v_plafond_jour := (select (s.value ->> 'amount')::bigint from public.instance_setting s
                      where s.key = 'ia_plafond_jour_microusd');
  if v_plafond_jour is null then
    raise exception 'ia_plafond_jour_microusd n''est pas posé' using errcode = 'object_not_in_prerequisite_state';
  end if;
  v_plafond_personne := v_plafond_jour * 6 / 10;

  if p_micros_max = 0 then
    -- Rien n'est réservé : une lecture suffit, et l'appel gratuit ne fait pas la queue derrière les payants.
    v_tenu := coalesce((select q.consomme_microusd + q.reserve_microusd from public.ia_quota q
                         where q.portee = 'personne_jour' and q.household_id = p_foyer and q.person_id = p_personne
                           and q.debut = v_fenetre.debut_jour), 0);
    if v_tenu >= v_plafond_personne then
      return query select false, null::uuid, 'person'::text, v_fenetre.fin_jour;
    else
      return query select true, null::uuid, null::text, null::timestamptz;
    end if;
    return;
  end if;

  select * into v_taux from private.ia_taux_courant(v_maintenant);
  if not found then
    raise exception 'aucun taux de change valable' using errcode = 'object_not_in_prerequisite_state';
  end if;

  insert into public.ia_quota (portee, household_id, person_id, debut) values
    ('global_mois', null, null, v_fenetre.debut_mois),
    ('foyer_mois', p_foyer, null, v_fenetre.debut_mois),
    ('foyer_jour', p_foyer, null, v_fenetre.debut_jour),
    ('personne_jour', p_foyer, p_personne, v_fenetre.debut_jour)
  on conflict do nothing;
  select * into strict v_global from public.ia_quota
   where portee = 'global_mois' and household_id is null and debut = v_fenetre.debut_mois for update;
  select * into strict v_mois from public.ia_quota
   where portee = 'foyer_mois' and household_id = p_foyer and debut = v_fenetre.debut_mois for update;
  select * into strict v_jour from public.ia_quota
   where portee = 'foyer_jour' and household_id = p_foyer and debut = v_fenetre.debut_jour for update;
  select * into strict v_personne from public.ia_quota
   where portee = 'personne_jour' and household_id = p_foyer and person_id = p_personne
     and debut = v_fenetre.debut_jour for update;

  -- Le solde, verrouillé en dernier comme dans `ia_impute` : un règlement en cours, même d'une réservation du mois
  -- fini (une autre ligne globale), a fini de le décompter, et l'instruction suivante le voit réglé. Ce qui reste
  -- disponible ôte toutes les réservations en vol, de ce mois comme du précédent.
  select (s.value ->> 'amount')::bigint into v_solde from public.instance_setting s
   where s.key = 'ia_solde_prepaye_microusd' for update;
  v_solde := coalesce(v_solde, 0)
             - (select coalesce(pg_catalog.sum(r.montant_microusd), 0) from public.ia_reservation r
                 where r.regle_le is null);
  v_plafond_global := pg_catalog.floor(coalesce((select (s.value ->> 'amount')::numeric from public.instance_setting s
                                                  where s.key = 'llm_global_monthly_cap_eur'), 0)
                                       * v_taux.usd_par_eur * 1000000);
  -- `least` ignore un nul : sans maximum, le plafond serait celui que le foyer se donne.
  v_maximum_foyer := (select (s.value ->> 'amount')::numeric from public.instance_setting s
                       where s.key = 'ia_plafond_foyer_max_eur');
  if v_maximum_foyer is null then
    raise exception 'ia_plafond_foyer_max_eur n''est pas posé' using errcode = 'object_not_in_prerequisite_state';
  end if;
  v_plafond_mois := pg_catalog.floor(
    least((select h.llm_monthly_cap_eur from public.household h where h.id = p_foyer), v_maximum_foyer)
    * v_taux.usd_par_eur * 1000000);

  if v_solde < p_micros_max then
    return query select false, null::uuid, 'balance'::text, null::timestamptz;
  elsif v_global.consomme_microusd + v_global.reserve_microusd + p_micros_max > v_plafond_global then
    return query select false, null::uuid, 'global'::text, v_fenetre.fin_mois;
  elsif v_mois.consomme_microusd + v_mois.reserve_microusd + p_micros_max > v_plafond_mois then
    return query select false, null::uuid, 'month'::text, v_fenetre.fin_mois;
  elsif v_jour.consomme_microusd + v_jour.reserve_microusd + p_micros_max > v_plafond_jour then
    return query select false, null::uuid, 'day'::text, v_fenetre.fin_jour;
  elsif v_personne.consomme_microusd + v_personne.reserve_microusd + p_micros_max > v_plafond_personne then
    return query select false, null::uuid, 'person'::text, v_fenetre.fin_jour;
  else
    update public.ia_quota set reserve_microusd = reserve_microusd + p_micros_max
     where id in (v_global.id, v_mois.id, v_jour.id, v_personne.id);
    insert into public.ia_reservation (household_id, person_id, debut_jour, debut_mois, montant_microusd,
                                       taux_version, cree_le, expire_a)
    values (p_foyer, p_personne, v_fenetre.debut_jour, v_fenetre.debut_mois, p_micros_max,
            v_taux.version, v_maintenant, v_maintenant + interval '5 minutes')
    returning id into v_id;
    return query select true, v_id, null::text, null::timestamptz;
  end if;
end $$;

-- ── 6. Imputer, régler, expirer ─────────────────────────────────────────────
-- Rend la réserve et compte le coût, sur les lignes que la réservation a chargées (même si l'heure a passé 6 h
-- depuis) et dans l'ordre de `ia_reserve`. Le coût réel est compté tel quel, même au-delà de la réserve : c'est la
-- facture. Une ligne de personne effacée entre-temps (départ) n'est plus comptée.
-- Le solde prépayé ne descend pas sous zéro : c'est un montant déclaré, pas un compte du fournisseur.
create function private.ia_impute(p_reservation public.ia_reservation, p_cout bigint, p_issue text)
returns void language plpgsql volatile security definer set search_path = '' as $$
begin
  update public.ia_quota set reserve_microusd = reserve_microusd - p_reservation.montant_microusd,
                             consomme_microusd = consomme_microusd + p_cout
   where portee = 'global_mois' and household_id is null and debut = p_reservation.debut_mois;
  update public.ia_quota set reserve_microusd = reserve_microusd - p_reservation.montant_microusd,
                             consomme_microusd = consomme_microusd + p_cout
   where portee = 'foyer_mois' and household_id = p_reservation.household_id and debut = p_reservation.debut_mois;
  update public.ia_quota set reserve_microusd = reserve_microusd - p_reservation.montant_microusd,
                             consomme_microusd = consomme_microusd + p_cout
   where portee = 'foyer_jour' and household_id = p_reservation.household_id and debut = p_reservation.debut_jour;
  update public.ia_quota set reserve_microusd = reserve_microusd - p_reservation.montant_microusd,
                             consomme_microusd = consomme_microusd + p_cout
   where portee = 'personne_jour' and household_id = p_reservation.household_id
     and person_id = p_reservation.person_id and debut = p_reservation.debut_jour;
  update public.instance_setting
     set value = pg_catalog.jsonb_build_object('amount', greatest((value ->> 'amount')::bigint - p_cout, 0))
   where key = 'ia_solde_prepaye_microusd';
  update public.ia_reservation set regle_le = public.maintenant(), cout_microusd = p_cout, issue = p_issue
   where id = p_reservation.id;
end $$;

-- Faux si la réservation est déjà réglée ou expirée (imputée en entier) : un coût n'est jamais compté deux fois.
create function private.ia_regle(p_reservation uuid, p_cout_micros bigint)
returns boolean language plpgsql volatile security definer set search_path = '' as $$
declare v_reservation public.ia_reservation;
begin
  if p_reservation is null or p_cout_micros is null or p_cout_micros < 0 then
    raise exception 'règlement invalide' using errcode = 'invalid_parameter_value';
  end if;
  select * into v_reservation from public.ia_reservation where id = p_reservation for update;
  if not found then
    raise exception 'réservation inconnue' using errcode = 'no_data_found';
  end if;
  if v_reservation.regle_le is not null then
    return false;
  end if;
  perform private.ia_impute(v_reservation, p_cout_micros, 'reglee');
  return true;
end $$;

-- Toutes les 5 minutes : une réservation échue est imputée en entier (l'appel a pu partir et coûter jusqu'au pire
-- cas). Une réservation qu'un règlement tient en ce moment est laissée : il la règle. Les réservations réglées et les
-- agrégats par personne partent après 90 jours (la conservation de la trace des appels).
create function private.ia_reserve_expirees()
returns integer language plpgsql volatile security definer set search_path = '' as $$
declare
  v_reservation public.ia_reservation;
  v_imputees integer := 0;
begin
  for v_reservation in
    select * from public.ia_reservation
     where regle_le is null and expire_a <= public.maintenant()
     order by expire_a
       for update skip locked
  loop
    perform private.ia_impute(v_reservation, v_reservation.montant_microusd, 'expiree');
    v_imputees := v_imputees + 1;
  end loop;
  delete from public.ia_reservation where regle_le < public.maintenant() - interval '90 days';
  delete from public.ia_quota where portee = 'personne_jour' and debut < public.maintenant() - interval '90 days';
  return v_imputees;
end $$;

-- ── 7. L'effacement d'une personne (départ du foyer) ────────────────────────
-- Ses agrégats partent ; ses réservations restent, détachées, pour être réglées ou expirer sur les lignes du foyer.
-- Réservations d'abord, agrégats ensuite : l'ordre de `ia_regle`.
create function private.efface_ia_quota(p_person uuid)
returns void language plpgsql volatile security definer set search_path = '' as $$
begin
  update public.ia_reservation set person_id = null where person_id = p_person;
  delete from public.ia_quota where person_id = p_person;
end $$;

revoke all on function private.ia_taux_change_ajout_seulement(), private.ia_taux_courant(timestamptz),
  private.ia_fenetres(timestamptz), private.ia_reserve(uuid, uuid, bigint),
  private.ia_impute(public.ia_reservation, bigint, text), private.ia_regle(uuid, bigint),
  private.ia_reserve_expirees(), private.efface_ia_quota(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
-- L'expiration n'est qu'à pg_cron, qui l'exécute en propriétaire.
grant execute on function private.ia_reserve(uuid, uuid, bigint), private.ia_regle(uuid, bigint) to popote_api;

/* Planification gardée comme 0191 : sans `pg_cron`, la migration passe et un avertissement le dit. */
do $$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    begin
      execute $q$select cron.schedule('ia-reserve-expirees', '*/5 * * * *', 'select private.ia_reserve_expirees()')$q$;
    exception when others then
      raise warning 'L''EXPIRATION DES RÉSERVATIONS DE L''ASSISTANT N''EST PAS PLANIFIÉE : % (job « ia-reserve-expirees »).',
        sqlerrm;
    end;
  else
    raise warning 'L''EXPIRATION DES RÉSERVATIONS DE L''ASSISTANT N''EST PAS PLANIFIÉE : pg_cron est absent. Active-le '
      '(Database > Extensions), puis : select cron.schedule(''ia-reserve-expirees'', ''*/5 * * * *'', '
      '''select private.ia_reserve_expirees()'').';
  end if;
end $$;
