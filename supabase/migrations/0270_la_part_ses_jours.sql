-- ═══════════════════════════════════════════════════════════════════════════
-- 0270 · LA PART, SES JOURS, SA VERSION, SON PLAT, LES GARDES DE CUISINER (plan Semaine et Frigo, W4, MS1)
--
-- Une part se mange AVANT un jour (`due_on`, jour de Paris, exclu) : frigo 4 jours après la cuisson, congélateur 90 jours après la mise au
-- froid, 2 jours après la sortie du congélateur. Des jours, jamais des heures : un jour de 23 ou 25 h ne décale rien. Une date donnée (un
-- emballage) est inclusive. `version` ne bouge que si la ligne change ; `reservation_seq` est montée par la réservation (MS3).
--
-- COMPATIBLE avec l'appli en ligne : colonnes nulles ou à défaut constant (pas de réécriture de la table) ; les déclencheurs n'écrivent que
-- les colonnes neuves et ne lèvent jamais ; `expires_at`, `state` et `location` restent ceux de l'ancienne appli. Les déclencheurs sont
-- `security definer` : l'ancienne appli écrit `portion` en `authenticated`, à qui `private` est fermé.
--
-- Retour arrière (sans perte : l'ancienne appli ne lit aucune colonne neuve) :
--   drop trigger portion_zz_version on public.portion; drop trigger portion_z_avant_le on public.portion;
--   drop trigger portion_a_avant_le_donnee on public.portion;
--   drop function private.tg_portion_zz_version(), private.tg_portion_z_avant_le(), private.tg_portion_a_avant_le_donnee(),
--     private.congelabilite_du_plat(uuid, date, date), private.recette_se_congele(uuid), private.cuisson_acceptable(date),
--     private.plat_par_defaut(uuid, uuid, uuid, text, date), private.jour_limite(text, text, date, date, date),
--     private.durees_de_garde(), private.jour_de_paris(timestamptz);
--   alter table public.portion drop column version, drop column reservation_seq, drop column dish_id, drop column cooked_on,
--     drop column due_on, drop column taken_out_on, drop column discarded_at, drop column state_before_discard,
--     drop column weight_known, drop column values_estimated;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.portion
  add column version              int     not null default 1,
  add column reservation_seq      int     not null default 0,
  add column dish_id              uuid,
  add column cooked_on            date,
  add column due_on               date,
  add column taken_out_on         date,
  add column discarded_at         timestamptz,
  add column state_before_discard text check (state_before_discard in ('au_frais', 'decongelee')),
  add column weight_known         boolean not null default true,
  add column values_estimated     boolean not null default false;
comment on column public.portion.version is 'Monte d''un à chaque changement de la ligne (portion_zz_version) ; jamais écrite par un client.';
comment on column public.portion.reservation_seq is 'Monte quand la part est posée sur une case ou la quitte (MS3) : la réservation change la version.';
comment on column public.portion.dish_id is 'Le plat : les parts d''une même cuisson. Par défaut, dérivé du foyer, de la session, de la recette (private.plat_par_defaut).';
comment on column public.portion.cooked_on is 'Le jour de cuisson ou d''achat (jour de Paris), corrigeable.';
comment on column public.portion.due_on is
  'À manger AVANT ce jour (jour de Paris, exclu). Posé par portion_z_avant_le ; `expires_at` reste celui de l''ancienne appli.';
comment on column public.portion.taken_out_on is 'Le jour où la part a quitté le congélateur (la dernière sortie).';
comment on column public.portion.discarded_at is 'L''heure du jet (le bilan « ce qu''on a jeté » la compte).';
comment on column public.portion.state_before_discard is 'L''état d''avant le jet, pour « Annuler ».';
comment on column public.portion.weight_known is 'Faux : plat acheté sans poids ; `grams` vaut alors 1.';
comment on column public.portion.values_estimated is 'Vrai : les valeurs nutritionnelles sont estimées, pas lues.';

create function private.jour_de_paris(p timestamptz) returns date
language sql immutable parallel safe set search_path = pg_catalog as $$
  select (p at time zone 'Europe/Paris')::date
$$;

-- Les durées, et nulle part ailleurs : frigo 4 jours, congélateur 90, sortie 2 (à manger le lendemain au plus tard) ; « Congeler » n'est
-- proposé que jusqu'à la cuisson + 2 jours.
create function private.durees_de_garde() returns table (frigo int, congelateur int, sortie int, congeler int)
language sql immutable parallel safe set search_path = pg_catalog as $$ select 4, 90, 2, 2 $$;

create function private.jour_limite(p_location text, p_state text, p_cooked_on date, p_frozen_on date, p_taken_out_on date)
returns date language sql stable set search_path = pg_catalog as $$
  select case
           when p_state = 'decongelee' and p_taken_out_on is not null then p_taken_out_on + g.sortie
           when p_location = 'congelateur' and p_frozen_on is not null then p_frozen_on + g.congelateur
           else p_cooked_on + g.frigo
         end
    from private.durees_de_garde() g
$$;

-- Le plat d'une part sans plat donné : une session et une recette font un plat ; sans session, le nom et le jour de cuisson. Le jour
-- entre en jours depuis 1970 : `date::text` suit le `DateStyle` de la connexion, et deux parts d'une même cuisson auraient deux plats.
create function private.plat_par_defaut(p_household uuid, p_cycle uuid, p_recipe uuid, p_label text, p_cooked_on date)
returns uuid language sql immutable parallel safe set search_path = pg_catalog as $$
  select md5(p_household::text || '|' || coalesce(p_cycle::text, '-') || '|' || coalesce(p_recipe::text, '-') || '|'
             || case when p_cycle is null
                     then coalesce(p_label, '') || '|' || coalesce((p_cooked_on - date '1970-01-01')::text, '') else '' end)::uuid
$$;

-- Les gardes que Cuisiner (« Tout ranger ») appelle : « Cuit le » au plus 3 jours en arrière, pour qu'une part ne naisse jamais « à jeter ».
create function private.cuisson_acceptable(p_cooked_on date) returns boolean
language sql stable set search_path = public, pg_temp as $$
  select p_cooked_on between public.aujourdhui() - 3 and public.aujourdhui()
$$;

-- `recipe.freezable` nul : « on ne sait pas ».
create function private.recette_se_congele(p_recipe uuid) returns text
language sql stable set search_path = public, pg_temp as $$
  select case (select r.freezable from public.recipe r where r.id = p_recipe) when true then 'yes' when false then 'no' else 'check' end
$$;

-- 'yes' | 'check' | 'no' : trop tard après la cuisson + 2 jours ; sans recette, « à vérifier ».
create function private.congelabilite_du_plat(p_recipe uuid, p_cooked_on date, p_today date) returns text
language sql stable set search_path = public, pg_temp as $$
  select case when p_today > p_cooked_on + g.congeler then 'no'
              when p_recipe is null then 'check'
              else private.recette_se_congele(p_recipe) end
    from private.durees_de_garde() g
$$;

-- remplissage : début
-- Les lignes existantes, AVANT les déclencheurs (la table est verrouillée par `alter table` jusqu'à la fin) : leur version reste 1. Une date
-- qui s'écarte de la règle de plus d'un jour a été DONNÉE (un emballage, 0047) : on la garde, inclusive.
update public.portion p
   set cooked_on    = j.cooked_on,
       taken_out_on = j.taken_out_on,
       dish_id      = private.plat_par_defaut(p.household_id, p.cycle_id, p.recipe_id, p.label, j.cooked_on),
       discarded_at = case when p.state = 'jetee' then coalesce(
                        (select max(e.at) from public.portion_event e where e.portion_id = p.id and e.kind = 'jetee'), p.created_at) end,
       due_on       = case when abs(j.by_rule - j.given) <= 1 then j.by_rule else j.given end
  from (select q.id, f.cooked_on, f.taken_out_on,
               private.jour_limite(q.location, q.state, f.cooked_on, private.jour_de_paris(q.frozen_at), f.taken_out_on) as by_rule,
               private.jour_de_paris(q.expires_at - interval '1 second') + 1 as given
          from public.portion q
          cross join lateral (
            select private.jour_de_paris(q.prepared_at) as cooked_on,
                   case when q.state = 'decongelee' then coalesce(
                     (select private.jour_de_paris(max(e.at)) from public.portion_event e
                       where e.portion_id = q.id and e.kind = 'decongelee'),
                     -- l'ancienne appli donnait 24 h à une part sortie
                     private.jour_de_paris(q.expires_at - interval '24 hours')) end as taken_out_on) f) j
 where j.id = p.id;
-- remplissage : fin

-- Passe en premier (ordre des noms) : une date DONNÉE à l'insertion est retenue avant que `portion_peremption` ne comble `expires_at`.
create function private.tg_portion_a_avant_le_donnee() returns trigger
language plpgsql security definer set search_path = public, pg_temp as $$
begin
  -- inclusive : « jusqu'au 20/11 » se mange encore le 20 au soir
  if new.due_on is null and new.expires_at is not null then
    new.due_on := private.jour_de_paris(new.expires_at - interval '1 second') + 1;
  end if;
  return new;
end $$;
create trigger portion_a_avant_le_donnee before insert on public.portion
  for each row execute function private.tg_portion_a_avant_le_donnee();

-- Passe après `portion_peremption` : pose les jours, le plat, la sortie, le jet. Ne lève jamais.
create function private.tg_portion_z_avant_le() returns trigger
language plpgsql security definer set search_path = public, pg_temp as $$
begin
  new.cooked_on := coalesce(new.cooked_on, private.jour_de_paris(new.prepared_at));
  new.dish_id := coalesce(new.dish_id,
    private.plat_par_defaut(new.household_id, new.cycle_id, new.recipe_id, new.label, new.cooked_on));
  -- `portion_peremption` décongèle une part qui quitte le congélateur ; une part ressortie prend le jour de CETTE sortie
  if (tg_op = 'INSERT' and new.state = 'decongelee' and new.taken_out_on is null)
     or (tg_op = 'UPDATE' and old.location = 'congelateur' and new.location = 'frigo'
         and new.taken_out_on is not distinct from old.taken_out_on) then
    new.taken_out_on := public.aujourdhui();
  end if;
  -- posé s'il manque ; recalculé quand un fait change et que l'écrivain n'a pas posé le sien
  if new.due_on is null
     or (tg_op = 'UPDATE' and new.due_on is not distinct from old.due_on
         and (new.location, new.cooked_on, new.frozen_at, new.taken_out_on)
             is distinct from (old.location, old.cooked_on, old.frozen_at, old.taken_out_on)) then
    new.due_on := private.jour_limite(new.location, new.state, new.cooked_on, private.jour_de_paris(new.frozen_at), new.taken_out_on);
  elsif tg_op = 'UPDATE' and new.due_on is not distinct from old.due_on and new.expires_at is distinct from old.expires_at then
    -- l'ancienne appli corrige `expires_at` seul (une date d'emballage) : inclusive
    new.due_on := private.jour_de_paris(new.expires_at - interval '1 second') + 1;
  end if;
  if new.state = 'jetee' and (tg_op = 'INSERT' or old.state is distinct from 'jetee') then
    new.discarded_at := public.maintenant();
    new.state_before_discard := case when tg_op = 'UPDATE' and old.state in ('au_frais', 'decongelee') then old.state end;
  elsif new.state <> 'jetee' then
    new.discarded_at := null;
    new.state_before_discard := null;
  end if;
  return new;
end $$;
create trigger portion_z_avant_le before insert or update on public.portion
  for each row execute function private.tg_portion_z_avant_le();

-- Passe en dernier parmi ceux qui écrivent la ligne : la version regarde la ligne finie.
create function private.tg_portion_zz_version() returns trigger
language plpgsql security definer set search_path = public, pg_temp as $$
begin
  if tg_op = 'INSERT' then
    new.version := 1;
  elsif (to_jsonb(new) - 'version') is distinct from (to_jsonb(old) - 'version') then
    new.version := old.version + 1;
  else
    new.version := old.version;
  end if;
  return new;
end $$;
create trigger portion_zz_version before insert or update on public.portion
  for each row execute function private.tg_portion_zz_version();

revoke all on function private.jour_de_paris(timestamptz), private.durees_de_garde(),
  private.jour_limite(text, text, date, date, date), private.plat_par_defaut(uuid, uuid, uuid, text, date),
  private.cuisson_acceptable(date), private.recette_se_congele(uuid), private.congelabilite_du_plat(uuid, date, date),
  private.tg_portion_a_avant_le_donnee(), private.tg_portion_z_avant_le(), private.tg_portion_zz_version()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
