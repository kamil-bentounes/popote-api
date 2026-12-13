-- ═══════════════════════════════════════════════════════════════════════════
-- 0230 · LA SAISIE D'UN REPAS (parcours « Aujourd'hui », A3 ; spec § 5 : « une saisie est l'unité de l'annulation »)
--
-- `meal_entry` : une saisie, ce qu'un « Mangé » ou un « Ajouter » de la personne a écrit, avec de quoi l'annuler
-- exactement (la part consommée, ce que la case portait avant, si la case a été créée). L'identifiant vient du client :
-- le rejeu relit au lieu d'écrire. Un index unique partiel porte la clé naturelle : un repas noté vivant (`kind = 'meal'`)
-- au plus par personne, jour et repas ; les ajouts (`addition`) n'en ont pas (on peut vouloir deux yaourts).
-- `meal_entry_line` : les extras qu'une saisie a écrits. Aucune colonne n'est ajoutée à `meal_extra` : sa RLS est au
-- foyer, une métadonnée personnelle y fuirait vers l'autre membre.
-- `meal_slot_mange_par_personne` : l'index des repas mangés d'une personne, que la journée et la série liront (A4).
--
-- Données de santé au sens large : RLS par PERSONNE (l'autre membre du foyer ne lit rien), cascade avec le profil, export
-- de la personne. `authenticated` n'a que `select` : seules les fonctions `security definer` des écritures (A7, A8) y
-- écrivent, sous leurs verrous. Les gardes (déclencheurs) tiennent quel que soit le rôle qui écrit :
--  - une saisie garde son identité (id, foyer, personne, jour, repas, date de création, contenu) ;
--  - la fonction d'écriture la finalise (genre, part, état d'avant, habitude) tant que `finalisee` est faux ; ensuite
--    tout est figé, sauf une part qui disparaît (clé étrangère `set null`) ;
--  - l'annulation ne se pose qu'une fois, sur une saisie finalisée, avec `version + 1` ; `version` ne bouge pas autrement ;
--  - une ligne ne porte qu'un extra de la case de sa saisie (même foyer, même personne, même jour, même repas).
--
-- COMPATIBLE avec l'appli en ligne : deux tables neuves que rien n'appelle encore, un index sur `meal_slot` qui n'ajoute
-- aucune contrainte, `public.export_my_data()` gagne une clé. Un `delete` de case ou d'extra par l'ancienne appli emporte
-- les lignes (cascade) et laisse la saisie : la lecture la tolère.
--
-- RETOUR ARRIÈRE (vider d'abord : `delete from public.meal_entry;`) :
--   drop table public.meal_entry_line, public.meal_entry;
--   drop function private.garde_la_saisie(), private.garde_la_ligne_de_saisie();
--   drop index public.meal_slot_mange_par_personne;
--   `create or replace public.export_my_data()` avec la définition d'avant (sans la clé `meal_entries`).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── 1. Les tables ───────────────────────────────────────────────────────────
create table public.meal_entry (
  id              uuid primary key,
  household_id    uuid not null references public.household (id) on delete cascade,
  person_id       uuid not null references public.user_profile (id) on delete cascade,
  day             date not null,
  meal            text not null check (meal in ('dejeuner', 'diner')),
  kind            text not null check (kind in ('meal', 'addition')),
  version         int  not null default 1 check (version >= 1),
  -- La part consommée, et ce que la case portait avant (« autre chose » libère le plat prévu) : de quoi tout rendre.
  portion_id      uuid references public.portion (id) on delete set null,
  slot_created    boolean not null default false,
  prev_portion_id uuid references public.portion (id) on delete set null,
  prev_state      text check (prev_state in ('prevu', 'mange', 'saute')),
  -- L'habitude reprise ; sa table vient avec A10.
  habit_id        uuid,
  -- Posé à vrai en dernière étape de la création : la finalisation ne se rejoue pas.
  finalisee       boolean not null default false,
  -- SHA-256 du jour, du repas et des lignes : reconnaît le même envoi sous un autre identifiant.
  contenu         bytea not null check (octet_length(contenu) = 32),
  created_at      timestamptz not null default now(),
  cancelled_at    timestamptz
);
-- La clé naturelle : un repas noté vivant par personne, jour et repas.
create unique index meal_entry_un_repas_vivant on public.meal_entry (person_id, day, meal)
  where kind = 'meal' and cancelled_at is null;
create index meal_entry_par_repas on public.meal_entry (person_id, day, meal, created_at desc);
-- Les clés étrangères `set null` vers `portion` : sans index, chaque part supprimée parcourrait toutes les saisies.
create index meal_entry_part on public.meal_entry (portion_id) where portion_id is not null;
create index meal_entry_part_d_avant on public.meal_entry (prev_portion_id) where prev_portion_id is not null;

create table public.meal_entry_line (
  entry_id  uuid not null references public.meal_entry (id) on delete cascade,
  extra_id  uuid not null references public.meal_extra (id) on delete cascade,
  estimated boolean not null default false,
  primary key (entry_id, extra_id)
);
create index meal_entry_line_extra on public.meal_entry_line (extra_id);

create index meal_slot_mange_par_personne on public.meal_slot (user_profile_id, day) where state = 'mange';

-- ── 2. Les droits : la personne lit les siennes, personne n'écrit ───────────
alter table public.meal_entry enable row level security;
alter table public.meal_entry force row level security;
alter table public.meal_entry_line enable row level security;
alter table public.meal_entry_line force row level security;

create policy meal_entry_lecture on public.meal_entry for select to authenticated
  using (person_id = (select auth.uid()));
create policy meal_entry_line_lecture on public.meal_entry_line for select to authenticated
  using (exists (select 1 from public.meal_entry e where e.id = entry_id and e.person_id = (select auth.uid())));

revoke all on table public.meal_entry, public.meal_entry_line
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.meal_entry, public.meal_entry_line to authenticated;

-- ── 3. Les gardes ───────────────────────────────────────────────────────────
-- `security invoker` et sans test du rôle : la fonction d'écriture, qui tourne en propriétaire, y est tenue comme les autres.
create function private.garde_la_saisie() returns trigger
language plpgsql set search_path = '' as $$
begin
  if (new.id, new.household_id, new.person_id, new.day, new.meal, new.created_at, new.contenu)
     is distinct from (old.id, old.household_id, old.person_id, old.day, old.meal, old.created_at, old.contenu) then
    raise exception 'saisie_figee' using errcode = '42501';
  end if;
  if old.finalisee then
    if not new.finalisee
       or (new.kind, new.slot_created, new.prev_state, new.habit_id)
          is distinct from (old.kind, old.slot_created, old.prev_state, old.habit_id) then
      raise exception 'finalisation_figee' using errcode = '42501';
    end if;
    -- Une part ne se perd que parce qu'elle a disparu (clé étrangère `set null`) : jamais remplacée, jamais retirée à la main.
    if (new.portion_id is distinct from old.portion_id
        and (new.portion_id is not null or exists (select 1 from public.portion p where p.id = old.portion_id)))
       or (new.prev_portion_id is distinct from old.prev_portion_id
           and (new.prev_portion_id is not null or exists (select 1 from public.portion p where p.id = old.prev_portion_id))) then
      raise exception 'finalisation_figee' using errcode = '42501';
    end if;
  end if;
  if new.cancelled_at is distinct from old.cancelled_at then
    if old.cancelled_at is not null or new.cancelled_at is null or not old.finalisee
       or new.version <> old.version + 1 then
      raise exception 'annulation_interdite' using errcode = '42501';
    end if;
  elsif new.version <> old.version then
    raise exception 'version_figee' using errcode = '42501';
  end if;
  return new;
end $$;
create trigger meal_entry_garde before update on public.meal_entry
  for each row execute function private.garde_la_saisie();

create function private.garde_la_ligne_de_saisie() returns trigger
language plpgsql set search_path = '' as $$
begin
  if not exists (
       select 1
         from public.meal_entry e
         join public.meal_slot s
           on s.household_id = e.household_id and s.user_profile_id = e.person_id and s.day = e.day and s.meal = e.meal
         join public.meal_extra x on x.meal_slot_id = s.id
        where e.id = new.entry_id and x.id = new.extra_id) then
    raise exception 'extra_hors_de_la_case' using errcode = '23514';
  end if;
  return new;
end $$;
create trigger meal_entry_line_appartenance before insert or update of entry_id, extra_id on public.meal_entry_line
  for each row execute function private.garde_la_ligne_de_saisie();

revoke all on function private.garde_la_saisie(), private.garde_la_ligne_de_saisie()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 4. L'export de la personne connaît ses saisies ──────────────────────────
-- Les siennes seulement, avec leurs lignes ; le contenu (une empreinte) n'apprend rien de plus.
-- `export_my_data` est `security definer` : les droits des tables ne comptent pas ici.
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text :=
    E'    ,\n    \'meal_entries\', (select coalesce(jsonb_agg(jsonb_build_object(\'id\', e.id, \'day\', e.day, \'meal\', e.meal,\n'
    || E'                              \'kind\', e.kind, \'version\', e.version, \'portion_id\', e.portion_id,\n'
    || E'                              \'slot_created\', e.slot_created, \'prev_portion_id\', e.prev_portion_id,\n'
    || E'                              \'prev_state\', e.prev_state, \'habit_id\', e.habit_id, \'created_at\', e.created_at,\n'
    || E'                              \'cancelled_at\', e.cancelled_at,\n'
    || E'                              \'lines\', (select coalesce(jsonb_agg(jsonb_build_object(\'extra_id\', l.extra_id,\n'
    || E'                                                   \'estimated\', l.estimated) order by l.extra_id), \'[]\'::jsonb)\n'
    || E'                                            from public.meal_entry_line l where l.entry_id = e.id))\n'
    || E'                              order by e.created_at, e.id), \'[]\'::jsonb)\n'
    || E'                            from public.meal_entry e where e.person_id = auth.uid())\n';
begin
  if v_corps not like '%meal_entries%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%meal_entries%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;
