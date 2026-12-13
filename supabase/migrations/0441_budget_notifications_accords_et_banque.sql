-- ═══════════════════════════════════════════════════════════════════════════
-- 0441 · LES AUTRES NOTIFICATIONS DU BUDGET (Budget cœur C11a, C11e, C11f, C11g, C11i ; spec Budget § 16, B13)
--
-- Cinq types, chacun avec sa condition revérifiée à l'envoi (0297) :
--   `budget_share_to_confirm`  le budget passe à `posed` : chaque autre place occupée qui n'a pas dit « D'accord » ; clé = `<place>:<version>`.
--   `budget_to_sort`           après le classement d'une lecture du soir réussie (ou de sa reprise, jusqu'à 3 h) : le joint prévient chaque
--                              membre, un perso son titulaire, s'il a des opérations à ranger ; clé = `<personne>:<jour du soir>`.
--   `budget_bank_access`       à 9 h de Paris, sept jours avant la fin d'un accord bancaire vivant puis le jour même, pour qui l'a donné ;
--                              clé = `<consentement>:7j` ou `:0j`. Sans monde : la couper laisserait la lecture s'arrêter en silence.
--   `budget_month_review`      le 1er, dès que le point du mois d'avant est dû (`budget_point_du` : à 0 h sans banque, après la lecture du
--                              matin, à midi au plus tard) et pas validé : chaque membre ; clé = `<foyer>:<mois>`.
--   `budget_proposal`          une proposition s'ouvre : l'autre place occupée ; clé = `<place>:<proposition>`.
-- Le garde commun `private.budget_notifie` (0440) ne notifie qu'une personne qui a une place d'un budget posé. Le texte nomme l'autre
-- membre (`push_parametres_budget_l_autre`, 0440) : aucune table du Budget, aucun montant.
--
-- Les déclencheurs et le crochet du classement ne lèvent jamais : une mise en file qui échoue ne défait ni le budget posé, ni la
-- proposition, ni le rangement d'une lecture (un avertissement le dit).
--
-- DROITS : aucun nouveau ; les passes tournent en propriétaire sous `pg_cron`, les déclencheurs en propriétaire, la condition est appelée
-- par `push_condition_vraie` (0297, `security definer`). `budget_apres_classement` garde ses droits (create or replace).
-- COMPATIBLE avec l'appli en ligne : objets neufs ; le crochet vide de 0210 se remplit. Tant que le code ne connaît pas ces types, la passe
-- d'envoi classe leurs lignes `abandoned` sans rien envoyer.
--
-- RETOUR ARRIÈRE :
--   select cron.unschedule('budget-acces-banque-a-renouveler'); select cron.unschedule('budget-point-du-mois');
--   drop trigger budget_plan_part_a_confirmer on public.budget_plan;
--   drop trigger budget_proposal_a_l_autre on public.budget_proposal;
--   delete from private.push_registre_sql
--    where kind in ('budget_share_to_confirm', 'budget_to_sort', 'budget_bank_access', 'budget_month_review', 'budget_proposal');
--   create or replace private.budget_apres_classement(uuid, uuid, text, timestamptz) avec le corps vide de 0210 ;
--   drop function private.budget_rappel_point_du_mois(timestamptz), private.budget_rappel_acces_banque(timestamptz),
--     private.budget_notifie_la_proposition(), private.budget_notifie_la_part_a_confirmer(),
--     private.push_condition_budget_proposition_ouverte(uuid, text), private.push_condition_budget_point_a_faire(uuid, text),
--     private.push_condition_budget_acces_a_renouveler(uuid, text), private.push_condition_budget_a_ranger(uuid, text),
--     private.push_condition_budget_a_confirmer(uuid, text), private.budget_a_ranger_de(uuid, uuid);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. La part à confirmer (C11a) ───────────────────────────────────────────
-- Celui qui pose a déjà dit « D'accord » (`budget_valide_le_budget`) ; l'auteur est écarté aussi pour qu'aucun chemin ne le prévienne
-- de son propre geste.
create function private.budget_notifie_la_part_a_confirmer() returns trigger
language plpgsql security definer set search_path = '' as $$
declare
  v_place record;
begin
  begin
    for v_place in
      select s.id, s.person_id from public.budget_seat s
       where s.household_id = new.household_id and s.person_id is not null and s.share_accepted_at is null
         and s.person_id is distinct from new.author_id
       order by s.slot
    loop
      perform private.budget_notifie('budget_share_to_confirm', v_place.person_id, v_place.id::text || ':' || new.version, 24 * 3600);
    end loop;
  exception when others then
    raise warning 'budget : budget_share_to_confirm n''a pas pu être mis en file pour le foyer % (sqlstate %).', new.household_id, sqlstate;
  end;
  return null;
end $$;

create trigger budget_plan_part_a_confirmer after update of state on public.budget_plan
  for each row when (old.state is distinct from 'posed' and new.state = 'posed')
  execute function private.budget_notifie_la_part_a_confirmer();

create function private.push_condition_budget_a_confirmer(p_person uuid, p_dedupe_key text) returns boolean
language sql stable security definer set search_path = '' as $$
  select exists (select 1 from public.budget_seat s join public.budget_plan p on p.household_id = s.household_id
                  where s.id::text = pg_catalog.split_part(p_dedupe_key, ':', 1) and s.person_id = p_person
                    and s.share_accepted_at is null and p.state = 'posed');
$$;

-- ── 2. Les opérations à ranger, après la lecture du soir (C11e) ─────────────
-- Les mêmes comptes que l'écran (`budget_etat_operations`, 0219) : celles du joint et celles de son perso, sans le débit qui attend
-- encore son crédit.
create function private.budget_a_ranger_de(p_foyer uuid, p_person uuid) returns bigint
language sql stable set search_path = '' as $$
  select (select count(*) from private.budget_ops_du_foyer(p_foyer) o where o.state in ('proposed', 'to_tell'))
       + (select count(*) from private.budget_ops_perso_de(p_foyer, p_person) o
           where o.state in ('proposed', 'to_tell') and not public.budget_attend_le_credit(o.link_state, o.op_date));
$$;

-- Le crochet vide de 0210. Seule une lecture du soir réussie, ou sa reprise dans le créneau du soir, prévient : le matin range ce que
-- la journée apporte, et « Actualiser » est un geste de la personne, qui regarde déjà. Le jour du soir commence à 21 h de Paris : une
-- reprise de 0 h 30 compte pour la veille.
create or replace function private.budget_apres_classement(p_household uuid, p_read uuid, p_kind text, p_now timestamptz) returns void
language plpgsql set search_path = '' as $$
declare
  v_lecture record;
  v_soir date;
  v_personne uuid;
begin
  begin
    if p_kind = 'evening' or (p_kind = 'retry' and (select c.kind from private.budget_creneau(p_now) c) = 'evening') then
      v_soir := ((p_now at time zone 'Europe/Paris') - interval '21 hours')::date;
    else
      return;
    end if;
    select c.account_use, c.granted_by into v_lecture
      from public.budget_bank_read r join public.budget_bank_connection c on c.id = r.connection_id
     where r.id = p_read and c.household_id = p_household and r.outcome in ('ok', 'partial');
    if not found then
      return;
    end if;
    for v_personne in
      select s.person_id from public.budget_seat s
       where s.household_id = p_household and s.person_id is not null
         and (v_lecture.account_use = 'joint' or s.person_id = v_lecture.granted_by)
       order by s.slot
    loop
      if private.budget_a_ranger_de(p_household, v_personne) > 0 then
        perform private.budget_notifie('budget_to_sort', v_personne,
                                       v_personne::text || ':' || pg_catalog.to_char(v_soir, 'YYYY-MM-DD'), 10 * 3600);
      end if;
    end loop;
  exception when others then
    raise warning 'budget : budget_to_sort n''a pas pu être mis en file pour le foyer % (sqlstate %).', p_household, sqlstate;
  end;
end $$;

create function private.push_condition_budget_a_ranger(p_person uuid, p_dedupe_key text) returns boolean
language sql stable security definer set search_path = '' as $$
  select pg_catalog.starts_with(p_dedupe_key, p_person::text || ':')
         and exists (select 1 from public.budget_seat s
                      where s.person_id = p_person and private.budget_a_ranger_de(s.household_id, p_person) > 0);
$$;

-- ── 3. L'accès à la banque à renouveler (C11f) ──────────────────────────────
-- Un accord vivant (`budget_le_joint`, 0214) qui finit au plus tard dans sept jours (jours de Paris) et dont la personne est la donneuse.
create function private.push_condition_budget_acces_a_renouveler(p_person uuid, p_dedupe_key text) returns boolean
language sql stable security definer set search_path = '' as $$
  select exists (select 1 from public.budget_bank_connection c
                  where c.id::text = pg_catalog.split_part(p_dedupe_key, ':', 1) and c.granted_by = p_person
                    and c.state in ('reading', 'connected', 'unreachable')
                    and (c.valid_until at time zone 'Europe/Paris')::date
                        <= (public.maintenant() at time zone 'Europe/Paris')::date + 7);
$$;

-- À chaque heure pile ; rien hors de 9 h de Paris. Un accord qui échoue n'arrête pas les autres.
create function private.budget_rappel_acces_banque(p_now timestamptz default null) returns integer
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_now constant timestamptz := coalesce(p_now, public.maintenant());
  v_paris constant timestamp := v_now at time zone 'Europe/Paris';
  v_accord record;
  v_n integer := 0;
begin
  if extract(hour from v_paris) <> 9 then
    return 0;
  end if;
  for v_accord in
    select c.id, c.granted_by, (c.valid_until at time zone 'Europe/Paris')::date - v_paris::date as jours
      from public.budget_bank_connection c
     where c.state in ('reading', 'connected', 'unreachable') and c.granted_by is not null
       and (c.valid_until at time zone 'Europe/Paris')::date - v_paris::date in (7, 0)
     order by c.id
  loop
    begin
      v_n := v_n + private.budget_notifie('budget_bank_access', v_accord.granted_by, v_accord.id::text || ':' || v_accord.jours || 'j',
                                          24 * 3600);
    exception when others then
      raise warning 'budget : budget_bank_access n''a pas pu être mis en file pour l''accord % (sqlstate %).', v_accord.id, sqlstate;
    end;
  end loop;
  return v_n;
end $$;

-- ── 4. Le point du mois (C11g) ──────────────────────────────────────────────
create function private.push_condition_budget_point_a_faire(p_person uuid, p_dedupe_key text) returns boolean
language sql stable security definer set search_path = '' as $$
  select exists (select 1 from public.budget_seat s
                   cross join lateral (select private.budget_mois_de_la_cle(pg_catalog.split_part(p_dedupe_key, ':', 2)) as mois) m
                  where s.person_id = p_person and s.household_id::text = pg_catalog.split_part(p_dedupe_key, ':', 1)
                    and m.mois is not null and not private.budget_point_valide(s.household_id, m.mois));
$$;

-- À chaque heure et demie du 1er de Paris : le point du mois d'avant devient dû à une heure qui dépend du foyer ; la clé garde un seul
-- envoi par mois.
create function private.budget_rappel_point_du_mois(p_now timestamptz default null) returns integer
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_now constant timestamptz := coalesce(p_now, public.maintenant());
  v_paris constant timestamp := v_now at time zone 'Europe/Paris';
  v_mois constant date := (pg_catalog.date_trunc('month', v_paris) - interval '1 month')::date;
  v_foyer uuid;
  v_personne uuid;
  v_n integer := 0;
begin
  if extract(day from v_paris) <> 1 then
    return 0;
  end if;
  for v_foyer in select household_id from public.budget_plan where state = 'posed' order by household_id loop
    begin
      if private.budget_point_du(v_foyer, v_now) = v_mois and not private.budget_point_valide(v_foyer, v_mois) then
        for v_personne in
          select s.person_id from public.budget_seat s where s.household_id = v_foyer and s.person_id is not null order by s.slot
        loop
          v_n := v_n + private.budget_notifie('budget_month_review', v_personne,
                                              v_foyer::text || ':' || pg_catalog.to_char(v_mois, 'YYYY-MM'), 12 * 3600);
        end loop;
      end if;
    exception when others then
      raise warning 'budget : budget_month_review n''a pas pu être mis en file pour le foyer % (sqlstate %).', v_foyer, sqlstate;
    end;
  end loop;
  return v_n;
end $$;

-- ── 5. La proposition de l'autre (C11i) ─────────────────────────────────────
create function private.budget_notifie_la_proposition() returns trigger
language plpgsql security definer set search_path = '' as $$
declare
  v_place record;
begin
  begin
    for v_place in
      select s.id, s.person_id from public.budget_seat s
       where s.household_id = new.household_id and s.id <> new.author_seat_id and s.person_id is not null
    loop
      perform private.budget_notifie('budget_proposal', v_place.person_id, v_place.id::text || ':' || new.id::text, 24 * 3600);
    end loop;
  exception when others then
    raise warning 'budget : budget_proposal n''a pas pu être mis en file pour le foyer % (sqlstate %).', new.household_id, sqlstate;
  end;
  return null;
end $$;

create trigger budget_proposal_a_l_autre after insert on public.budget_proposal
  for each row when (new.state = 'open')
  execute function private.budget_notifie_la_proposition();

create function private.push_condition_budget_proposition_ouverte(p_person uuid, p_dedupe_key text) returns boolean
language sql stable security definer set search_path = '' as $$
  select exists (select 1 from public.budget_seat s join public.budget_proposal p on p.household_id = s.household_id
                  where s.id::text = pg_catalog.split_part(p_dedupe_key, ':', 1) and s.person_id = p_person
                    and p.id::text = pg_catalog.split_part(p_dedupe_key, ':', 2) and p.state = 'open'
                    and p.author_seat_id <> s.id);
$$;

revoke all on function private.budget_notifie_la_part_a_confirmer(), private.push_condition_budget_a_confirmer(uuid, text),
  private.budget_a_ranger_de(uuid, uuid), private.push_condition_budget_a_ranger(uuid, text),
  private.push_condition_budget_acces_a_renouveler(uuid, text), private.budget_rappel_acces_banque(timestamptz),
  private.push_condition_budget_point_a_faire(uuid, text), private.budget_rappel_point_du_mois(timestamptz),
  private.budget_notifie_la_proposition(), private.push_condition_budget_proposition_ouverte(uuid, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

insert into private.push_registre_sql (kind, condition_fn, parametres_fn) values
  ('budget_share_to_confirm', 'private.push_condition_budget_a_confirmer', 'private.push_parametres_budget_l_autre'),
  ('budget_to_sort', 'private.push_condition_budget_a_ranger', null),
  ('budget_bank_access', 'private.push_condition_budget_acces_a_renouveler', null),
  ('budget_month_review', 'private.push_condition_budget_point_a_faire', null),
  ('budget_proposal', 'private.push_condition_budget_proposition_ouverte', 'private.push_parametres_budget_l_autre');

-- ── 6. La planification ─────────────────────────────────────────────────────
/* Chaque passe ne fait rien hors de son heure ou de son jour de Paris, été comme hiver. Gardée comme 0440 : sans `pg_cron`, la migration
   passe et un avertissement le dit. */
do $$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    begin
      execute $q$select cron.schedule('budget-acces-banque-a-renouveler', '0 * * * *',
                                      'select private.budget_rappel_acces_banque()')$q$;
      execute $q$select cron.schedule('budget-point-du-mois', '30 * * * *',
                                      'select private.budget_rappel_point_du_mois()')$q$;
    exception when others then
      raise warning 'L''ACCÈS À LA BANQUE ET LE POINT DU MOIS NE SONT PAS PLANIFIÉS : % (jobs « budget-acces-banque-a-renouveler », '
        '« budget-point-du-mois »).', sqlerrm;
    end;
  else
    raise warning 'L''ACCÈS À LA BANQUE ET LE POINT DU MOIS NE SONT PAS PLANIFIÉS : pg_cron est absent. Active-le (Database > Extensions), '
      'puis planifie « select private.budget_rappel_acces_banque() » à chaque heure pile (« 0 * * * * », job '
      '« budget-acces-banque-a-renouveler ») et « select private.budget_rappel_point_du_mois() » à chaque heure et demie '
      '(« 30 * * * * », job « budget-point-du-mois »).';
  end if;
end $$;
