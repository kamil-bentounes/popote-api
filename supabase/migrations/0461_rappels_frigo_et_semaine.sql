-- ═══════════════════════════════════════════════════════════════════════════
-- 0461 · LES RAPPELS DU FRIGO ET DE LA SEMAINE (plan Semaine et Frigo, W20, MS14 ; spec § 13, S14, D15)
--
-- Trois notifications naissent à l'heure pile de Paris, pour chaque personne abonnée dont l'état les demande À CET
-- INSTANT (D15), et vivent jusqu'au soir, jamais au-delà (`abandonner` : le moment est passé le lendemain) :
--   - `fridge_take_out`, la veille à 19 h, jusqu'à 22 h : une part congelée du foyer attend un repas de demain
--     (`private.parts_a_sortir`) ; chaque membre la reçoit, avec le plat du repas le plus proche ;
--   - `fridge_last_day`, à 9 h, jusqu'à 21 h : une part du frigo vit son dernier jour sans repas d'aujourd'hui pour
--     la manger (`private.parts_a_manger_aujourdhui`) ; chaque membre la reçoit, avec le plat de la plus ancienne ;
--   - `week_empty`, le dimanche à 18 h, jusqu'à 22 h : la personne n'a rien de prévu les trois jours suivants
--     (`private.repas_effectifs` : « Resto », « pas là » et un repas noté comptent comme prévus, critère 51) et il
--     reste au foyer une part bonne et libre à placer (la définition des parts libres du placement, 0278).
-- L'état est relu juste avant l'envoi par `push_condition_vraie` (0297), à l'heure de `public.maintenant()` : une part
-- sortie, mangée ou posée sur un repas entre-temps fait tomber le rappel. Les paramètres (le prénom du destinataire,
-- le plat) sont calculés à l'envoi, jamais stockés ; la borne de 0298 coupe le prénom et le plat.
--
-- `pg_cron` ne connaît que l'UTC : chaque rappel est planifié aux deux heures UTC qui peuvent être la bonne heure de
-- Paris, l'une en été, l'autre en hiver ; `private.heure_pile_a_paris` fait que l'autre ne fait rien. La clé du jour
-- (`private.cle_du_jour`) dédoublonne : un rappel par jour et par appareil, même si une planification est rejouée.
--
-- DROITS : aucun ; `pg_cron` planifie en propriétaire, et les conditions et les paramètres sont appelés par
-- `push_condition_vraie` et `push_parametres` (0297, `security definer`). Toute fonction est fermée à tout rôle.
-- COMPATIBLE avec l'appli en ligne : objets neufs. Tant que le code ne connaît pas ces trois types, la passe classe
-- leurs lignes `abandoned` sans rien envoyer.
--
-- RETOUR ARRIÈRE :
--   select cron.unschedule(j) from unnest(array['rappel-a-sortir-17', 'rappel-a-sortir-18', 'rappel-dernier-jour-07',
--     'rappel-dernier-jour-08', 'rappel-semaine-vide-16', 'rappel-semaine-vide-17']) as j;
--   delete from private.push_registre_sql where kind in ('fridge_take_out', 'fridge_last_day', 'week_empty');
--   drop function private.planifie_le_rappel_de_la_semaine_vide(timestamptz),
--     private.planifie_le_rappel_du_dernier_jour(timestamptz), private.planifie_le_rappel_a_sortir(timestamptz),
--     private.push_parametres_rappel_de_la_semaine_vide(uuid, text), private.push_condition_rappel_de_la_semaine_vide(uuid, text),
--     private.push_parametres_rappel_du_dernier_jour(uuid, text), private.push_condition_rappel_du_dernier_jour(uuid, text),
--     private.push_parametres_rappel_a_sortir(uuid, text), private.push_condition_rappel_a_sortir(uuid, text),
--     private.a_une_semaine_vide(uuid, timestamptz), private.a_une_part_a_son_dernier_jour(uuid, timestamptz),
--     private.a_des_parts_a_sortir(uuid, timestamptz), private.heure_pile_a_paris(timestamptz, integer);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. L'heure pile ─────────────────────────────────────────────────────────
-- L'heure pile, si l'instant tombe dans l'heure demandée à Paris ; sinon aucune.
create function private.heure_pile_a_paris(p_instant timestamptz, p_heure integer) returns timestamptz
language sql immutable set search_path = '' as $$
  select pg_catalog.date_trunc('hour', p_instant at time zone 'Europe/Paris') at time zone 'Europe/Paris'
   where extract(hour from p_instant at time zone 'Europe/Paris') = p_heure;
$$;

-- ── 2. Les états qui demandent un rappel ────────────────────────────────────
create function private.a_des_parts_a_sortir(p_household uuid, p_now timestamptz) returns boolean
language sql stable security definer set search_path = '' as $$
  select exists (select 1 from private.parts_a_sortir(p_household, p_now));
$$;

create function private.a_une_part_a_son_dernier_jour(p_household uuid, p_now timestamptz) returns boolean
language sql stable security definer set search_path = '' as $$
  select exists (select 1 from private.parts_a_manger_aujourdhui(p_household, p_now));
$$;

-- Les trois jours qui suivent celui de `p_now` ; ce jour-là ne compte pas : le rappel parle de la semaine qui vient.
create function private.a_une_semaine_vide(p_person uuid, p_now timestamptz) returns boolean
language sql stable security definer set search_path = '' as $$
  select exists (
    select 1
      from public.user_profile u
     cross join (select private.jour_de_paris(p_now) as aujourd_hui) as j
     where u.id = p_person
       and not exists (
             select 1 from private.repas_effectifs(u.household_id, j.aujourd_hui + 1, j.aujourd_hui + 3, p_now) r
              where r.person_id = u.id and r.state <> 'nothing_planned')
       and exists (
             select 1 from public.portion p
              where p.household_id = u.household_id
                and p.state in ('au_frais', 'decongelee') and p.due_on > j.aujourd_hui
                and not exists (select 1 from private.parts_reservees(u.household_id, p_now) r where r.portion_id = p.id)));
$$;

-- ── 3. Les conditions et les paramètres, à l'envoi ──────────────────────────
-- `volatile` : elles lisent `public.maintenant()`. Le prénom est rendu brut : la borne (0298) le coupe au premier mot.
create function private.push_condition_rappel_a_sortir(p_person uuid, p_dedupe_key text) returns boolean
language sql volatile security definer set search_path = '' as $$
  select coalesce((select private.a_des_parts_a_sortir(u.household_id, public.maintenant())
                     from public.user_profile u where u.id = p_person), false);
$$;

-- Le plat du repas le plus proche.
create function private.push_parametres_rappel_a_sortir(p_person uuid, p_dedupe_key text) returns jsonb
language sql volatile security definer set search_path = '' as $$
  select pg_catalog.jsonb_strip_nulls(pg_catalog.jsonb_build_object(
           'prenom', u.display_name,
           'plat', (select private.nom_court(p.label)
                      from private.parts_a_sortir(u.household_id, public.maintenant()) s
                      join public.portion p on p.id = s.portion_id
                     order by private.fin_du_repas(s.day, s.meal), p.created_at, p.id
                     limit 1)))
    from public.user_profile u where u.id = p_person;
$$;

create function private.push_condition_rappel_du_dernier_jour(p_person uuid, p_dedupe_key text) returns boolean
language sql volatile security definer set search_path = '' as $$
  select coalesce((select private.a_une_part_a_son_dernier_jour(u.household_id, public.maintenant())
                     from public.user_profile u where u.id = p_person), false);
$$;

create function private.push_parametres_rappel_du_dernier_jour(p_person uuid, p_dedupe_key text) returns jsonb
language sql volatile security definer set search_path = '' as $$
  select pg_catalog.jsonb_strip_nulls(pg_catalog.jsonb_build_object(
           'prenom', u.display_name,
           'plat', (select private.nom_court(p.label)
                      from private.parts_a_manger_aujourdhui(u.household_id, public.maintenant()) d
                      join public.portion p on p.id = d.portion_id
                     order by p.created_at, p.id
                     limit 1)))
    from public.user_profile u where u.id = p_person;
$$;

create function private.push_condition_rappel_de_la_semaine_vide(p_person uuid, p_dedupe_key text) returns boolean
language sql volatile security definer set search_path = '' as $$
  select private.a_une_semaine_vide(p_person, public.maintenant());
$$;

create function private.push_parametres_rappel_de_la_semaine_vide(p_person uuid, p_dedupe_key text) returns jsonb
language sql stable security definer set search_path = '' as $$
  select pg_catalog.jsonb_strip_nulls(pg_catalog.jsonb_build_object('prenom', u.display_name))
    from public.user_profile u where u.id = p_person;
$$;

-- ── 4. Les planifications ───────────────────────────────────────────────────
/* L'instant est un paramètre pour éprouver les heures ; `pg_cron` ne le passe pas. L'état est lu à cet instant, la
   notification naît à l'heure pile. Seules les personnes abonnées sont parcourues : `met_en_file_push` ne garde
   ensuite que leurs appareils en service. Les durées de vie vont jusqu'au soir de Paris : aucun changement d'heure
   ne tombe entre 9 h et 22 h. */
create function private.planifie_le_rappel_a_sortir(p_instant timestamptz default pg_catalog.now()) returns integer
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_envoi constant timestamptz := private.heure_pile_a_paris(p_instant, 19);
  v_personne uuid;
  v_n integer := 0;
begin
  if v_envoi is null then
    return 0;
  end if;
  for v_personne in
    select u.id from public.user_profile u
     where exists (select 1 from public.push_subscription ps where ps.person_id = u.id)
       and private.a_des_parts_a_sortir(u.household_id, p_instant)
     order by u.id
  loop
    v_n := v_n + private.met_en_file_push('fridge_take_out', v_personne, private.cle_du_jour(v_envoi), v_envoi, 3 * 3600);
  end loop;
  return v_n;
end $$;

create function private.planifie_le_rappel_du_dernier_jour(p_instant timestamptz default pg_catalog.now()) returns integer
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_envoi constant timestamptz := private.heure_pile_a_paris(p_instant, 9);
  v_personne uuid;
  v_n integer := 0;
begin
  if v_envoi is null then
    return 0;
  end if;
  for v_personne in
    select u.id from public.user_profile u
     where exists (select 1 from public.push_subscription ps where ps.person_id = u.id)
       and private.a_une_part_a_son_dernier_jour(u.household_id, p_instant)
     order by u.id
  loop
    v_n := v_n + private.met_en_file_push('fridge_last_day', v_personne, private.cle_du_jour(v_envoi), v_envoi, 12 * 3600);
  end loop;
  return v_n;
end $$;

create function private.planifie_le_rappel_de_la_semaine_vide(p_instant timestamptz default pg_catalog.now())
returns integer
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_envoi constant timestamptz := private.heure_pile_a_paris(p_instant, 18);
  v_personne uuid;
  v_n integer := 0;
begin
  if v_envoi is null or extract(isodow from p_instant at time zone 'Europe/Paris') <> 7 then
    return 0;
  end if;
  for v_personne in
    select u.id from public.user_profile u
     where exists (select 1 from public.push_subscription ps where ps.person_id = u.id)
       and private.a_une_semaine_vide(u.id, p_instant)
     order by u.id
  loop
    v_n := v_n + private.met_en_file_push('week_empty', v_personne, private.cle_du_jour(v_envoi), v_envoi, 4 * 3600);
  end loop;
  return v_n;
end $$;

revoke all on function private.heure_pile_a_paris(timestamptz, integer),
  private.a_des_parts_a_sortir(uuid, timestamptz), private.a_une_part_a_son_dernier_jour(uuid, timestamptz),
  private.a_une_semaine_vide(uuid, timestamptz),
  private.push_condition_rappel_a_sortir(uuid, text), private.push_parametres_rappel_a_sortir(uuid, text),
  private.push_condition_rappel_du_dernier_jour(uuid, text), private.push_parametres_rappel_du_dernier_jour(uuid, text),
  private.push_condition_rappel_de_la_semaine_vide(uuid, text), private.push_parametres_rappel_de_la_semaine_vide(uuid, text),
  private.planifie_le_rappel_a_sortir(timestamptz), private.planifie_le_rappel_du_dernier_jour(timestamptz),
  private.planifie_le_rappel_de_la_semaine_vide(timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

insert into private.push_registre_sql (kind, condition_fn, parametres_fn)
values ('fridge_take_out', 'private.push_condition_rappel_a_sortir', 'private.push_parametres_rappel_a_sortir'),
       ('fridge_last_day', 'private.push_condition_rappel_du_dernier_jour', 'private.push_parametres_rappel_du_dernier_jour'),
       ('week_empty', 'private.push_condition_rappel_de_la_semaine_vide', 'private.push_parametres_rappel_de_la_semaine_vide');

/* Planification gardée comme 0298 : sans `pg_cron`, la migration passe et un avertissement le dit. 19 h de Paris est
   17 h UTC l'été, 18 h l'hiver ; 9 h, 7 h ou 8 h ; 18 h, 16 h ou 17 h (le dimanche à Paris est un dimanche UTC). */
do $$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    begin
      execute $q$select cron.schedule('rappel-a-sortir-17', '0 17 * * *', 'select private.planifie_le_rappel_a_sortir()')$q$;
      execute $q$select cron.schedule('rappel-a-sortir-18', '0 18 * * *', 'select private.planifie_le_rappel_a_sortir()')$q$;
      execute $q$select cron.schedule('rappel-dernier-jour-07', '0 7 * * *',
                                      'select private.planifie_le_rappel_du_dernier_jour()')$q$;
      execute $q$select cron.schedule('rappel-dernier-jour-08', '0 8 * * *',
                                      'select private.planifie_le_rappel_du_dernier_jour()')$q$;
      execute $q$select cron.schedule('rappel-semaine-vide-16', '0 16 * * 0',
                                      'select private.planifie_le_rappel_de_la_semaine_vide()')$q$;
      execute $q$select cron.schedule('rappel-semaine-vide-17', '0 17 * * 0',
                                      'select private.planifie_le_rappel_de_la_semaine_vide()')$q$;
    exception when others then
      raise warning 'LES RAPPELS DU FRIGO ET DE LA SEMAINE NE SONT PAS PLANIFIÉS : % (jobs « rappel-… »).', sqlerrm;
    end;
  else
    raise warning 'LES RAPPELS DU FRIGO ET DE LA SEMAINE NE SONT PAS PLANIFIÉS : pg_cron est absent. Active-le '
      '(Database > Extensions), puis planifie « select private.planifie_le_rappel_a_sortir() » à 17 h et 18 h UTC, '
      '« select private.planifie_le_rappel_du_dernier_jour() » à 7 h et 8 h UTC, et '
      '« select private.planifie_le_rappel_de_la_semaine_vide() » le dimanche à 16 h et 17 h UTC.';
  end if;
end $$;
