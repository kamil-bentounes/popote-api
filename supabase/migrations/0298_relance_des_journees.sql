-- ═══════════════════════════════════════════════════════════════════════════
-- 0298 · LA RELANCE DES JOURNÉES SANS RIEN DE NOTÉ (Foyer et réglages G12b ; spec v2 § 6 et § 12, R-C11)
--
-- À 10 h de Paris, une notification `day_reminder` est mise en file pour chaque personne abonnée qui a au moins un
-- jour vide dans les 7 jours précédant aujourd'hui. Un jour est vide quand la personne n'y a RIEN dit : ni repas mangé
-- ni sauté (« sauté est une réponse, pas un trou », D33), ni extra hors du plan, ni « je ne sais plus » (la carte de
-- rattrapage est éteinte : la notification ne la rallume pas), ni « je ne note pas ce jour » (D22). Une prévision (repas
-- prévu, « pas là », extra planifié) ne remplit pas un jour. Seuls comptent les repas du foyer actuel, comme pour la
-- journée (0231), et jamais un jour d'avant l'arrivée de la personne dans le foyer.
--
-- La condition, revérifiée à l'envoi, tombe dès qu'il ne reste plus de jour vide ; les paramètres (le prénom, le
-- nombre de jours, la forme du texte) sont calculés à l'envoi, à partir du jour de la clé, jamais stockés. La forme
-- choisit le texte : `hier` (le seul jour vide est hier), `un_autre_jour` (un seul jour vide, plus ancien), `plusieurs`.
-- La borne des paramètres de 0297 laisse passer cette quatrième clé, et seulement ces trois valeurs.
--
-- Deux planifications `pg_cron` (08 h et 09 h UTC) : une seule tombe à 10 h de Paris, été comme hiver ; l'autre ne fait
-- rien. La clé du jour (`private.cle_du_jour`) dédoublonne : une seule relance par jour et par appareil, même si une
-- planification est rejouée. La notification vit jusqu'à 22 h de Paris. L'interrupteur « Semaine » est appliqué par la
-- passe, comme pour tout type de ce monde.
--
-- DROITS : aucun ; `pg_cron` planifie en propriétaire, et la condition et les paramètres sont appelés par
-- `push_condition_vraie` et `push_parametres` (0297, `security definer`).
-- COMPATIBLE avec l'appli en ligne : objets neufs ; la borne garde ses trois clés et en accepte une quatrième. Tant que
-- le code ne connaît pas `day_reminder`, la passe classe ses lignes `abandoned` sans rien envoyer.
--
-- RETOUR ARRIÈRE :
--   select cron.unschedule('relance-journees-08'); select cron.unschedule('relance-journees-09');
--   delete from private.push_registre_sql where kind = 'day_reminder';
--   create or replace private.borne_les_parametres_push(jsonb) avec le corps de 0297 ;
--   drop function private.planifie_la_relance_des_journees(timestamptz), private.envoi_de_la_relance(timestamptz),
--     private.push_parametres_relance_des_journees(uuid, text),
--     private.push_condition_relance_des_journees(uuid, text), private.jour_de_la_cle(text), private.jours_vides(uuid, date);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. Les jours vides ──────────────────────────────────────────────────────
/* `p_person` est explicite : la planification n'a pas de personne de session. La création du profil se lit à Paris :
   un profil créé à 23 h 30 UTC l'a été le lendemain à Paris. */
create function private.jours_vides(p_person uuid, p_today date) returns setof date
language sql stable security definer set search_path = '' as $$
  select j.jour
    from public.user_profile p
   cross join pg_catalog.generate_series(1, 7) as n
   cross join lateral (select p_today - n as jour) as j
   where p.id = p_person
     and j.jour >= p.entre_le
     and j.jour >= (p.created_at at time zone 'Europe/Paris')::date
     and not exists (
           select 1 from public.meal_slot s
            where s.household_id = p.household_id and s.user_profile_id = p.id and s.day = j.jour
              and (s.state in ('mange', 'saute') or s.catchup_skipped
                   or exists (select 1 from public.meal_extra e where e.meal_slot_id = s.id and not e.planifie)))
     and not exists (select 1 from public.day_not_noted d where d.person_id = p.id and d.day = j.jour)
   order by j.jour;
$$;

-- ── 2. La condition et les paramètres, à l'envoi ────────────────────────────
-- Le jour de la relance est celui de sa clé (`private.cle_du_jour`) ; une autre clé, ou une date impossible : aucun.
create function private.jour_de_la_cle(p_dedupe_key text) returns date
language sql stable set search_path = '' as $$
  select pg_catalog.substr(p_dedupe_key, 6)::date
   where p_dedupe_key ~ '^jour:\d{4}-\d{2}-\d{2}$'
     and pg_catalog.pg_input_is_valid(pg_catalog.substr(p_dedupe_key, 6), 'date');
$$;

create function private.push_condition_relance_des_journees(p_person uuid, p_dedupe_key text) returns boolean
language sql stable security definer set search_path = '' as $$
  select exists (select 1 from private.jours_vides(p_person, private.jour_de_la_cle(p_dedupe_key)));
$$;

-- Le prénom est rendu brut : la borne (0297) le coupe au premier mot, à 40 signes.
create function private.push_parametres_relance_des_journees(p_person uuid, p_dedupe_key text) returns jsonb
language sql stable security definer set search_path = '' as $$
  select pg_catalog.jsonb_strip_nulls(pg_catalog.jsonb_build_object(
           'prenom', (select p.display_name from public.user_profile p where p.id = p_person),
           'jours', v.nombre,
           'forme', case when v.nombre > 1 then 'plusieurs'
                         when v.nombre = 1 and v.dernier = v.aujourd_hui - 1 then 'hier'
                         when v.nombre = 1 then 'un_autre_jour' end))
    from (select k.aujourd_hui, pg_catalog.count(d.jour)::integer as nombre, pg_catalog.max(d.jour) as dernier
            from (select private.jour_de_la_cle(p_dedupe_key) as aujourd_hui) as k
            left join lateral private.jours_vides(p_person, k.aujourd_hui) as d (jour) on true
           group by k.aujourd_hui) as v;
$$;

/* Le corps de 0297, plus `forme`, fermée à trois valeurs : elle choisit un gabarit, jamais un texte. */
create or replace function private.borne_les_parametres_push(p_brut jsonb) returns jsonb
language sql immutable set search_path = '' as $$
  with invisibles (motif) as (
    values ('[\u0001-\u001f\u007f-\u009f\u200b-\u200f\u202a-\u202e\u2060-\u2069\ufeff]')
  ), nettoye as (
    select case when pg_catalog.jsonb_typeof(p_brut -> 'prenom') = 'string'
                then pg_catalog.regexp_replace(p_brut ->> 'prenom', i.motif, '', 'g') end as prenom,
           case when pg_catalog.jsonb_typeof(p_brut -> 'plat') = 'string'
                then pg_catalog.regexp_replace(p_brut ->> 'plat', i.motif, '', 'g') end as plat,
           case when pg_catalog.jsonb_typeof(p_brut -> 'jours') = 'number' then (p_brut -> 'jours')::numeric end as jours
      from invisibles i
  )
  select pg_catalog.jsonb_strip_nulls(pg_catalog.jsonb_build_object(
           'prenom', public.rappel_prenom(n.prenom, null),
           'plat', nullif(pg_catalog.left(pg_catalog.btrim(n.plat), 80), ''),
           'jours', case when n.jours between 1 and 7 and n.jours = pg_catalog.trunc(n.jours) then n.jours::integer end,
           'forme', case when p_brut -> 'forme' in ('"hier"', '"plusieurs"', '"un_autre_jour"') then p_brut ->> 'forme' end))
    from nettoye n;
$$;

-- ── 3. La planification ─────────────────────────────────────────────────────
-- 10 h de Paris pile si l'instant tombe dans l'heure de 10 h à Paris ; sinon aucun envoi.
create function private.envoi_de_la_relance(p_instant timestamptz) returns timestamptz
language sql immutable set search_path = '' as $$
  select pg_catalog.date_trunc('hour', p_instant at time zone 'Europe/Paris') at time zone 'Europe/Paris'
   where extract(hour from p_instant at time zone 'Europe/Paris') = 10;
$$;

/* L'instant est un paramètre pour éprouver les heures ; `pg_cron` ne le passe pas. Seules les personnes abonnées sont
   parcourues : `met_en_file_push` ne garde ensuite que leurs appareils en service. */
create function private.planifie_la_relance_des_journees(p_instant timestamptz default pg_catalog.now())
returns integer
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_envoi timestamptz := private.envoi_de_la_relance(p_instant);
  v_jour date := (p_instant at time zone 'Europe/Paris')::date;
  v_ttl integer;
  v_personne uuid;
  v_n integer := 0;
begin
  if v_envoi is null then
    return 0;
  end if;
  v_ttl := extract(epoch from ((v_jour + time '22:00') at time zone 'Europe/Paris') - v_envoi)::integer;
  for v_personne in
    select p.id from public.user_profile p
     where exists (select 1 from public.push_subscription ps where ps.person_id = p.id)
       and exists (select 1 from private.jours_vides(p.id, v_jour))
     order by p.id
  loop
    v_n := v_n + private.met_en_file_push('day_reminder', v_personne, private.cle_du_jour(v_envoi), v_envoi, v_ttl);
  end loop;
  return v_n;
end $$;

revoke all on function private.jours_vides(uuid, date), private.jour_de_la_cle(text),
  private.push_condition_relance_des_journees(uuid, text), private.push_parametres_relance_des_journees(uuid, text),
  private.envoi_de_la_relance(timestamptz), private.planifie_la_relance_des_journees(timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

insert into private.push_registre_sql (kind, condition_fn, parametres_fn)
values ('day_reminder', 'private.push_condition_relance_des_journees', 'private.push_parametres_relance_des_journees');

/* Planification gardée comme 0191 : sans `pg_cron`, la migration passe et un avertissement le dit. */
do $$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    begin
      execute $q$select cron.schedule('relance-journees-08', '0 8 * * *',
                                      'select private.planifie_la_relance_des_journees()')$q$;
      execute $q$select cron.schedule('relance-journees-09', '0 9 * * *',
                                      'select private.planifie_la_relance_des_journees()')$q$;
    exception when others then
      raise warning 'LA RELANCE DES JOURNÉES N''EST PAS PLANIFIÉE : % (jobs « relance-journees-08 » et « -09 »).', sqlerrm;
    end;
  else
    raise warning 'LA RELANCE DES JOURNÉES N''EST PAS PLANIFIÉE : pg_cron est absent. Active-le (Database > Extensions), '
      'puis planifie « select private.planifie_la_relance_des_journees() » à 08 h et à 09 h UTC '
      '(jobs « relance-journees-08 » et « relance-journees-09 »).';
  end if;
end $$;
