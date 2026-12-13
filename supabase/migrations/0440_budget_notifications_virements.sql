-- ═══════════════════════════════════════════════════════════════════════════
-- 0440 · LES NOTIFICATIONS DES VIREMENTS DU BUDGET (Budget cœur C11b, C11c, C11d, C11h ; spec Budget § 16, B13)
--
-- Quatre types, chacun avec sa condition revérifiée à l'envoi (0297) :
--   `budget_transfer_due`        le jour de préparation (le 29, ou le dernier jour du mois) à 9 h de Paris, pour chaque virement
--                                préparé du mois suivant encore à faire ; clé = le mois (`2026-12`).
--   `budget_transfer_late`       le 6 à 9 h de Paris, pour chaque virement du mois en retard (ni annoncé ni reçu) ; clé = le mois.
--   `budget_transfer_nudge`      « Lui rappeler » : `budget_rappelle_le_virement` met en file pour l'autre, dans sa transaction ;
--                                clé = le jour de Paris (`private.cle_du_jour`), comme son « un rappel par jour ».
--   `budget_partner_transferred` de 9 h à 21 h de Paris, pour chaque personne dont l'autre a viré (reçu ou annoncé) et pas elle,
--                                sur le mois que montrent les virements (le suivant dès qu'il est préparé, D46) ; clé = `<personne>:<mois>`.
-- L'état d'un virement est celui que lit l'écran (`private.budget_virements_lus`) : jamais une place sans personne, jamais une part à
-- confirmer, jamais un virement de 0 €. Le garde commun `private.budget_notifie` ne notifie qu'une personne qui a une place d'un budget
-- posé. Le texte nomme l'autre membre du foyer (`{prenom}`), lu dans `user_profile` seulement : aucune table du Budget, aucun montant.
--
-- L'heure jouée (`public.maintenant()`) décide de ce qui est dû et forme la clé ; l'envoi part MAINTENANT (`pg_catalog.now()`) : en
-- production les deux sont le même instant, et `met_en_file_push` refuse un envoi passé.
--
-- DROITS : aucun nouveau ; les passes tournent en propriétaire sous `pg_cron`, la condition et les paramètres sont appelés par
-- `push_condition_vraie` et `push_parametres` (0297, `security definer`). `budget_rappelle_le_virement` garde ses droits (create or replace).
-- COMPATIBLE avec l'appli en ligne : objets neufs ; le rappel rend la même réponse. Tant que le code ne connaît pas ces types, la passe
-- d'envoi classe leurs lignes `abandoned` sans rien envoyer.
--
-- RETOUR ARRIÈRE :
--   select cron.unschedule('budget-rappel-virement-a-preparer'); select cron.unschedule('budget-rappel-virement-en-retard');
--   select cron.unschedule('budget-rappel-l-autre-a-vire');
--   delete from private.push_registre_sql
--    where kind in ('budget_transfer_due', 'budget_transfer_late', 'budget_transfer_nudge', 'budget_partner_transferred');
--   create or replace public.budget_rappelle_le_virement(uuid) avec le corps de 0178 ;
--   drop function private.budget_rappel_l_autre_a_vire(timestamptz), private.budget_rappel_virement_en_retard(timestamptz),
--     private.budget_rappel_virement_a_preparer(timestamptz), private.budget_notifie_les_virements(text, date, text, timestamptz, integer),
--     private.push_condition_budget_l_autre_a_vire(uuid, text), private.push_condition_budget_virement_non_recu(uuid, text),
--     private.push_condition_budget_virement_en_retard(uuid, text), private.push_condition_budget_virement_a_faire(uuid, text),
--     private.push_parametres_budget_l_autre(uuid, text), private.budget_attendent_leur_virement(uuid, date, timestamptz),
--     private.budget_etat_du_virement_de(uuid, date), private.budget_mois_des_virements(uuid, timestamptz),
--     private.budget_mois_de_la_cle(text), private.budget_etats_des_virements(uuid, date, timestamptz),
--     private.budget_notifie(text, uuid, text, integer);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. Le garde commun, l'état des virements ────────────────────────────────
-- Seulement une personne qui a une place d'un budget posé ; la mise en file ne garde ensuite que ses appareils en service.
create function private.budget_notifie(p_kind text, p_person uuid, p_dedupe_key text, p_ttl_s integer) returns integer
language sql volatile security definer set search_path = '' as $$
  select coalesce((select private.met_en_file_push(p_kind, p_person, p_dedupe_key, pg_catalog.now(), p_ttl_s)
                    where exists (select 1 from public.budget_seat s join public.budget_plan p on p.household_id = s.household_id
                                   where s.person_id = p_person and p.state = 'posed')), 0);
$$;

-- Les virements préparés du mois, dans l'état que lit l'écran à cet instant ; une prévision (sans virement) n'y est pas.
create function private.budget_etats_des_virements(p_foyer uuid, p_mois date, p_now timestamptz)
returns table (person_id uuid, state text, amount_cents bigint)
language sql stable set search_path = '' as $$
  select s.person_id, e.value ->> 'state', t.amount_cents
    from pg_catalog.jsonb_array_elements(private.budget_virements_lus(
           p_foyer, p_mois, null, (p_now at time zone 'Europe/Paris')::date,
           pg_catalog.date_trunc('month', p_now at time zone 'Europe/Paris')::date)) as e
    join public.budget_transfer t on t.id = (e.value ->> 'id')::uuid
    join public.budget_seat s on s.id = t.seat_id;
$$;

-- Le virement de la personne pour ce mois, s'il existe et n'est pas nul ; l'heure est celle du Budget, comme à l'écran.
create function private.budget_etat_du_virement_de(p_person uuid, p_mois date) returns text
language sql stable set search_path = '' as $$
  select e.state
    from public.budget_seat s
   cross join lateral private.budget_etats_des_virements(s.household_id, p_mois, public.maintenant()) as e
   where p_mois is not null and s.person_id = p_person and e.person_id = p_person and e.amount_cents > 0;
$$;

-- Le mois que montrent les virements : le suivant dès le jour de préparation, s'il est préparé (D46, comme `transfers_focus` de 0169).
create function private.budget_mois_des_virements(p_foyer uuid, p_now timestamptz) returns date
language sql stable set search_path = '' as $$
  select case when (p_now at time zone 'Europe/Paris')::date >= public.budget_jour_de_preparation(m.courant)
                   and exists (select 1 from public.budget_month b
                                where b.household_id = p_foyer and b.month = m.suivant and b.prepared_at is not null)
              then m.suivant else m.courant end
    from (select pg_catalog.date_trunc('month', p_now at time zone 'Europe/Paris')::date as courant,
                 (pg_catalog.date_trunc('month', p_now at time zone 'Europe/Paris') + interval '1 month')::date as suivant) as m;
$$;

-- `2026-12` : le 1er décembre 2026 ; toute autre clé : aucun mois.
create function private.budget_mois_de_la_cle(p_cle text) returns date
language sql stable set search_path = '' as $$
  select (p_cle || '-01')::date where p_cle ~ '^\d{4}-(0[1-9]|1[0-2])$';
$$;

-- Ceux dont l'autre a viré (reçu ou annoncé, par n'importe quel chemin, D47) et pas eux.
create function private.budget_attendent_leur_virement(p_foyer uuid, p_mois date, p_now timestamptz) returns setof uuid
language sql stable set search_path = '' as $$
  with e as (select * from private.budget_etats_des_virements(p_foyer, p_mois, p_now))
  select moi.person_id from e as moi
   where moi.state in ('to_pay', 'late') and moi.amount_cents > 0
     and exists (select 1 from e as autre where autre.person_id <> moi.person_id and autre.state in ('received', 'announced'));
$$;

-- ── 2. Les conditions et le prénom, à l'envoi ───────────────────────────────
create function private.push_condition_budget_virement_a_faire(p_person uuid, p_dedupe_key text) returns boolean
language sql stable security definer set search_path = '' as $$
  select private.budget_etat_du_virement_de(p_person, private.budget_mois_de_la_cle(p_dedupe_key)) = 'to_pay';
$$;

create function private.push_condition_budget_virement_en_retard(p_person uuid, p_dedupe_key text) returns boolean
language sql stable security definer set search_path = '' as $$
  select private.budget_etat_du_virement_de(p_person, private.budget_mois_de_la_cle(p_dedupe_key)) = 'late';
$$;

-- Le virement rappelé ce jour-là (le jour de la clé) n'est ni reçu ni annoncé.
create function private.push_condition_budget_virement_non_recu(p_person uuid, p_dedupe_key text) returns boolean
language sql stable security definer set search_path = '' as $$
  select exists (select 1 from public.budget_transfer t join public.budget_seat s on s.id = t.seat_id
                  where s.person_id = p_person and t.nudged_on = private.jour_de_la_cle(p_dedupe_key)
                    and t.received_on is null and t.announced_at is null);
$$;

create function private.push_condition_budget_l_autre_a_vire(p_person uuid, p_dedupe_key text) returns boolean
language sql stable security definer set search_path = '' as $$
  select exists (select 1 from public.budget_seat s
                  cross join lateral private.budget_attendent_leur_virement(
                    s.household_id, private.budget_mois_de_la_cle(pg_catalog.substr(p_dedupe_key, 38)), public.maintenant()) as a (person_id)
                  where s.person_id = p_person and a.person_id = p_person
                    and pg_catalog.starts_with(p_dedupe_key, p_person::text || ':'));
$$;

-- L'autre membre du foyer (un foyer a deux places) : le prénom brut, que la borne (0297) coupe au premier mot.
create function private.push_parametres_budget_l_autre(p_person uuid, p_dedupe_key text) returns jsonb
language sql stable security definer set search_path = '' as $$
  select pg_catalog.jsonb_build_object('prenom', autre.display_name)
    from public.user_profile moi
    join public.user_profile autre on autre.household_id = moi.household_id and autre.id <> moi.id
   where moi.id = p_person;
$$;

-- ── 3. Les passes ───────────────────────────────────────────────────────────
-- Chaque virement préparé du mois dans l'état dit : une notification, clé = le mois. Un foyer qui échoue n'arrête pas les autres.
create function private.budget_notifie_les_virements(p_kind text, p_mois date, p_etat text, p_now timestamptz, p_ttl_s integer)
returns integer
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_foyer uuid;
  v_personne uuid;
  v_n integer := 0;
begin
  for v_foyer in select household_id from public.budget_plan where state = 'posed' order by household_id loop
    begin
      for v_personne in
        select e.person_id from private.budget_etats_des_virements(v_foyer, p_mois, p_now) as e
         where e.state = p_etat and e.amount_cents > 0
         order by e.person_id
      loop
        v_n := v_n + private.budget_notifie(p_kind, v_personne, pg_catalog.to_char(p_mois, 'YYYY-MM'), p_ttl_s);
      end loop;
    exception when others then
      raise warning 'budget : % n''a pas pu être mis en file pour le foyer % (sqlstate %).', p_kind, v_foyer, sqlstate;
    end;
  end loop;
  return v_n;
end $$;

-- L'instant est un paramètre pour éprouver les heures ; `pg_cron` ne le passe pas.
create function private.budget_rappel_virement_a_preparer(p_now timestamptz default null) returns integer
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_now constant timestamptz := coalesce(p_now, public.maintenant());
  v_paris constant timestamp := v_now at time zone 'Europe/Paris';
  v_mois constant date := pg_catalog.date_trunc('month', v_paris)::date;
begin
  if extract(hour from v_paris) <> 9 or v_paris::date <> public.budget_jour_de_preparation(v_mois) then
    return 0;
  end if;
  return private.budget_notifie_les_virements('budget_transfer_due', (v_mois + interval '1 month')::date, 'to_pay', v_now, 12 * 3600);
end $$;

-- `late` vaut dès le 6 (`budget_virements_lus`) : une seule relance, ce jour-là.
create function private.budget_rappel_virement_en_retard(p_now timestamptz default null) returns integer
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_now constant timestamptz := coalesce(p_now, public.maintenant());
  v_paris constant timestamp := v_now at time zone 'Europe/Paris';
begin
  if extract(hour from v_paris) <> 9 or extract(day from v_paris) <> 6 then
    return 0;
  end if;
  return private.budget_notifie_les_virements('budget_transfer_late', pg_catalog.date_trunc('month', v_paris)::date, 'late', v_now, 12 * 3600);
end $$;

-- Hors de 9 h à 21 h de Paris, rien : la notification n'est pas reportée au matin, la passe de 9 h la trouvera.
create function private.budget_rappel_l_autre_a_vire(p_now timestamptz default null) returns integer
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_now constant timestamptz := coalesce(p_now, public.maintenant());
  v_foyer uuid;
  v_mois date;
  v_personne uuid;
  v_n integer := 0;
begin
  if extract(hour from v_now at time zone 'Europe/Paris') not between 9 and 21 then
    return 0;
  end if;
  for v_foyer in select household_id from public.budget_plan where state = 'posed' order by household_id loop
    begin
      v_mois := private.budget_mois_des_virements(v_foyer, v_now);
      for v_personne in
        select a.person_id from private.budget_attendent_leur_virement(v_foyer, v_mois, v_now) as a (person_id) order by a.person_id
      loop
        v_n := v_n + private.budget_notifie('budget_partner_transferred', v_personne,
                                            v_personne::text || ':' || pg_catalog.to_char(v_mois, 'YYYY-MM'), 12 * 3600);
      end loop;
    exception when others then
      raise warning 'budget : budget_partner_transferred n''a pas pu être mis en file pour le foyer % (sqlstate %).', v_foyer, sqlstate;
    end;
  end loop;
  return v_n;
end $$;

-- ── 4. « Lui rappeler » met en file pour l'autre (voie a) ───────────────────
-- Le corps de 0178, plus la mise en file dans la même transaction : la clé du jour de Paris, comme `nudged_on`. Une seconde demande
-- le même jour s'arrête avant (`rappel_deja_envoye`) ; un autre virement rappelé le même jour garde la ligne déjà en file.
create or replace function public.budget_rappelle_le_virement(p_transfer uuid) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_maintenant constant timestamptz := public.maintenant();
  v_aujourdhui constant date := (v_maintenant at time zone 'Europe/Paris')::date;
  v_virement public.budget_transfer;
  v_place public.budget_seat;
  v_de_l_autre public.budget_seat;
  v_plan_etat text;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_virement from public.budget_transfer where id = p_transfer and household_id = v_foyer;
  select * into v_place from public.budget_seat where household_id = v_foyer and person_id = v_personne;
  if v_virement.id is null or v_place.id is null then
    return jsonb_build_object('status', 'virement_inconnu');
  end if;
  if v_virement.seat_id = v_place.id then
    return jsonb_build_object('status', 'rappel_de_soi');
  end if;
  select * into v_de_l_autre from public.budget_seat where id = v_virement.seat_id;
  select state into v_plan_etat from public.budget_plan where household_id = v_foyer;
  if v_plan_etat is distinct from 'posed' then
    return jsonb_build_object('status', 'plan_non_pose');
  end if;
  if v_de_l_autre.person_id is null then
    return jsonb_build_object('status', 'autre_absent');
  end if;
  if v_de_l_autre.share_accepted_at is null then
    return jsonb_build_object('status', 'part_a_confirmer');
  end if;
  if v_virement.received_on is not null then
    return jsonb_build_object('status', 'virement_recu');
  end if;
  if v_virement.announced_at is not null then
    return jsonb_build_object('status', 'virement_deja_annonce');
  end if;
  if v_virement.nudged_on = v_aujourdhui then
    return jsonb_build_object(
      'status', 'rappel_deja_envoye',
      'retry_after_s', ceil(extract(epoch from (((v_aujourdhui + 1)::timestamp at time zone 'Europe/Paris') - v_maintenant)))::int);
  end if;
  update public.budget_transfer set nudged_on = v_aujourdhui where id = v_virement.id;
  perform private.met_en_file_push('budget_transfer_nudge', v_de_l_autre.person_id, private.cle_du_jour(v_maintenant),
                                   pg_catalog.now(), 24 * 3600);
  return jsonb_build_object('status', 'ok', 'reminded_on', v_aujourdhui);
end $$;

revoke all on function private.budget_notifie(text, uuid, text, integer),
  private.budget_etats_des_virements(uuid, date, timestamptz), private.budget_etat_du_virement_de(uuid, date),
  private.budget_mois_des_virements(uuid, timestamptz), private.budget_mois_de_la_cle(text),
  private.budget_attendent_leur_virement(uuid, date, timestamptz),
  private.push_condition_budget_virement_a_faire(uuid, text), private.push_condition_budget_virement_en_retard(uuid, text),
  private.push_condition_budget_virement_non_recu(uuid, text), private.push_condition_budget_l_autre_a_vire(uuid, text),
  private.push_parametres_budget_l_autre(uuid, text),
  private.budget_notifie_les_virements(text, date, text, timestamptz, integer),
  private.budget_rappel_virement_a_preparer(timestamptz), private.budget_rappel_virement_en_retard(timestamptz),
  private.budget_rappel_l_autre_a_vire(timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

insert into private.push_registre_sql (kind, condition_fn, parametres_fn) values
  ('budget_transfer_due', 'private.push_condition_budget_virement_a_faire', null),
  ('budget_transfer_late', 'private.push_condition_budget_virement_en_retard', null),
  ('budget_transfer_nudge', 'private.push_condition_budget_virement_non_recu', 'private.push_parametres_budget_l_autre'),
  ('budget_partner_transferred', 'private.push_condition_budget_l_autre_a_vire', 'private.push_parametres_budget_l_autre');

-- ── 5. La planification ─────────────────────────────────────────────────────
/* À chaque heure pile : chaque passe ne fait rien hors de son heure de Paris, été comme hiver. Gardée comme 0298 : sans `pg_cron`, la
   migration passe et un avertissement le dit. */
do $$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    begin
      execute $q$select cron.schedule('budget-rappel-virement-a-preparer', '0 * * * *',
                                      'select private.budget_rappel_virement_a_preparer()')$q$;
      execute $q$select cron.schedule('budget-rappel-virement-en-retard', '0 * * * *',
                                      'select private.budget_rappel_virement_en_retard()')$q$;
      execute $q$select cron.schedule('budget-rappel-l-autre-a-vire', '0 * * * *',
                                      'select private.budget_rappel_l_autre_a_vire()')$q$;
    exception when others then
      raise warning 'LES RAPPELS DE VIREMENT NE SONT PAS PLANIFIÉS : % (jobs « budget-rappel-… »).', sqlerrm;
    end;
  else
    raise warning 'LES RAPPELS DE VIREMENT NE SONT PAS PLANIFIÉS : pg_cron est absent. Active-le (Database > Extensions), puis planifie '
      'à chaque heure pile (« 0 * * * * ») « select private.budget_rappel_virement_a_preparer() », '
      '« select private.budget_rappel_virement_en_retard() » et « select private.budget_rappel_l_autre_a_vire() » '
      '(jobs « budget-rappel-virement-a-preparer », « budget-rappel-virement-en-retard », « budget-rappel-l-autre-a-vire »).';
  end if;
end $$;
