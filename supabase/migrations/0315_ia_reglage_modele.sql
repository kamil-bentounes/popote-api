-- ═══════════════════════════════════════════════════════════════════════════
-- 0315 · LE RÉGLAGE DE MODÈLE PAR TÂCHE (plan socle 0.5 IA, I17d, § 11)
--
-- Un réglage du foyer, pas de la personne : un préréglage (« Économe », « Équilibré », « Qualité ») et, tâche par
-- tâche, le premier maillon choisi (`premiers`, `{tâche: maillon}`). La chaîne de repli ne change pas : le routeur ne
-- fait que passer le maillon choisi en tête. La liste fermée (le maillon admis, capable, permis pour la classe de la
-- donnée) est celle de `llm-config.yaml`, que la base ne connaît pas : l'API la vérifie avant d'écrire ; la base
-- vérifie la forme des noms. La preuve récente se vérifie aussi dans la route : les fonctions des membres refusent
-- toute autre connexion que celle de l'API (PostgREST emprunte `authenticated` sans preuve), comme l'export (0253).
--
-- Chaque changement écrit une ligne de `ia_reglage_journal` (qui, quand, avant, après) ; un choix qui ne change rien
-- n'en écrit pas. Aucun rôle n'a de droit sur les tables : tout passe par les fonctions.
--
-- Ordre des verrous, celui de `docs/securite.md` : le foyer, puis la personne (`for key share`), puis la ligne.
--
-- Le compte supprimé : `modifie_par` et la personne du journal passent à null, la ligne reste au foyer ; le foyer
-- supprimé emporte son réglage et son journal (clés étrangères).
--
-- COMPATIBLE avec l'appli en ligne : tables et fonctions neuves ; le routeur qui les lit vient avec la même version.
--
-- Retour arrière (le réglage des foyers est perdu : chacun repart de « Équilibré ») :
--   drop function public.ia_reglage_du_foyer(), public.ia_choisis_le_prereglage(text),
--     public.ia_choisis_le_premier(text, text), private.ia_reglage_lit(uuid, uuid), private.ia_reglage_qui(),
--     private.ia_reglage_tient(uuid), private.ia_reglage_ecrit(uuid, uuid, text, jsonb);
--   drop table public.ia_reglage_journal, public.ia_reglage_modele;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

create table public.ia_reglage_modele (
  household_id uuid primary key references public.household (id) on delete cascade,
  preset       text not null check (preset in ('econome', 'equilibre', 'qualite')),
  -- `{tâche: maillon}` : 64 tâches au plus, les noms vérifiés par `private.ia_reglage_ecrit`.
  premiers     jsonb not null check (pg_catalog.jsonb_typeof(premiers) = 'object'),
  modifie_par  uuid references public.user_profile (id) on delete set null,
  modifie_le   timestamptz not null
);
create index ia_reglage_modele_modifie_par on public.ia_reglage_modele (modifie_par);

create table public.ia_reglage_journal (
  id           bigint generated always as identity primary key,
  household_id uuid not null references public.household (id) on delete cascade,
  person_id    uuid references public.user_profile (id) on delete set null,
  -- `{preset, premiers}` avant et après le changement.
  avant        jsonb not null,
  apres        jsonb not null,
  cree_le      timestamptz not null
);
create index ia_reglage_journal_foyer on public.ia_reglage_journal (household_id, cree_le);
create index ia_reglage_journal_personne on public.ia_reglage_journal (person_id);

alter table public.ia_reglage_modele enable row level security;
alter table public.ia_reglage_modele force row level security;
alter table public.ia_reglage_journal enable row level security;
alter table public.ia_reglage_journal force row level security;
revoke all on table public.ia_reglage_modele, public.ia_reglage_journal
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on sequence public.ia_reglage_journal_id_seq
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 1. Qui règle ────────────────────────────────────────────────────────────
-- La personne du contexte et son foyer, sous la connexion de l'API seulement ; le foyer puis la personne tenus
-- (`for key share`) jusqu'à la fin de la transaction : une suppression en cours est attendue.
create function private.ia_reglage_qui(out personne uuid, out foyer uuid)
language plpgsql volatile security definer set search_path = '' as $$
begin
  if session_user <> 'popote_api' then
    raise exception 'Le réglage de l''assistant ne passe que par l''API.' using errcode = 'insufficient_privilege';
  end if;
  personne := auth.uid();
  if personne is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  select p.household_id into foyer from public.user_profile p where p.id = personne;
  if foyer is null then
    raise exception 'La personne n''a pas de foyer.' using errcode = 'insufficient_privilege';
  end if;
  perform from public.household where id = foyer for key share;
  perform from public.user_profile where id = personne and household_id = foyer for key share;
  if not found then
    raise exception 'La personne a quitté le foyer.' using errcode = 'insufficient_privilege';
  end if;
end $$;

-- ── 2. Écrire, et le journal ────────────────────────────────────────────────
-- La ligne du foyer, créée à « Équilibré » s'il n'a jamais réglé, et tenue (`for update`) : deux réglages
-- simultanés s'appliquent l'un après l'autre, chacun sur ce que l'autre a écrit.
create function private.ia_reglage_tient(p_foyer uuid, out preset text, out premiers jsonb)
language plpgsql volatile security definer set search_path = '' as $$
begin
  insert into public.ia_reglage_modele (household_id, preset, premiers, modifie_par, modifie_le)
  values (p_foyer, 'equilibre', '{}', null, public.maintenant())
  on conflict (household_id) do nothing;
  select r.preset, r.premiers into preset, premiers
    from public.ia_reglage_modele r where r.household_id = p_foyer for update;
end $$;

-- Remplace le réglage du foyer par (`p_preset`, `p_premiers`) ; une ligne de journal si quelque chose change.
create function private.ia_reglage_ecrit(p_foyer uuid, p_personne uuid, p_preset text, p_premiers jsonb)
returns void language plpgsql volatile security definer set search_path = '' as $$
declare
  v_avant jsonb;
  v_apres jsonb := pg_catalog.jsonb_build_object('preset', p_preset, 'premiers', p_premiers);
  v_maintenant timestamptz := public.maintenant();
begin
  if pg_catalog.jsonb_typeof(p_premiers) is distinct from 'object' then
    raise exception 'premiers : un objet {tâche: maillon}' using errcode = 'invalid_parameter_value';
  end if;
  if (select count(*) from pg_catalog.jsonb_object_keys(p_premiers)) > 64 then
    raise exception 'premiers : 64 tâches au plus' using errcode = 'invalid_parameter_value';
  end if;
  if exists (
    select from pg_catalog.jsonb_each(p_premiers) e
     where e.key !~ '^[a-z][a-z0-9_]{0,62}$'
        or pg_catalog.jsonb_typeof(e.value) <> 'string'
        or (e.value #>> '{}') !~ '^[a-z_]{1,40}/@?[a-z0-9][a-z0-9./_-]{0,99}$'
  ) then
    raise exception 'premiers : une tâche ou un maillon mal nommé' using errcode = 'invalid_parameter_value';
  end if;
  select pg_catalog.jsonb_build_object('preset', t.preset, 'premiers', t.premiers) into v_avant
    from private.ia_reglage_tient(p_foyer) t;
  if v_avant = v_apres then
    return;
  end if;
  update public.ia_reglage_modele
     set preset = p_preset, premiers = p_premiers, modifie_par = p_personne, modifie_le = v_maintenant
   where household_id = p_foyer;
  insert into public.ia_reglage_journal (household_id, person_id, avant, apres, cree_le)
  values (p_foyer, p_personne, v_avant, v_apres, v_maintenant);
end $$;

-- Un préréglage choisi repart de ses propres premiers : les choix tâche par tâche sont effacés.
create function public.ia_choisis_le_prereglage(p_preset text)
returns void language plpgsql volatile security definer set search_path = '' as $$
declare v_qui record;
begin
  select * into v_qui from private.ia_reglage_qui();
  perform private.ia_reglage_ecrit(v_qui.foyer, v_qui.personne, p_preset, '{}');
end $$;

-- `p_maillon` null : la tâche reprend le premier de son préréglage.
create function public.ia_choisis_le_premier(p_tache text, p_maillon text)
returns void language plpgsql volatile security definer set search_path = '' as $$
declare
  v_qui record;
  v_reglage record;
begin
  select * into v_qui from private.ia_reglage_qui();
  select * into v_reglage from private.ia_reglage_tient(v_qui.foyer);
  perform private.ia_reglage_ecrit(
    v_qui.foyer, v_qui.personne, v_reglage.preset,
    case when p_maillon is null then v_reglage.premiers - p_tache
         else v_reglage.premiers || pg_catalog.jsonb_build_object(p_tache, p_maillon) end);
end $$;

-- ── 3. Lire ─────────────────────────────────────────────────────────────────
-- Le réglage du foyer de la personne (« Équilibré » sans choix s'il n'a jamais réglé), le taux du jour (l'écran
-- annonce ses coûts en euros) et le maximum par foyer que fixe le propriétaire, en micro-dollars au même taux et
-- arrondi comme le quota (0310) : un préréglage dont le mois le dépasse ne se choisit pas. Le plafond que le foyer
-- se donne n'entre pas ici : il borne la dépense, pas le choix.
create function public.ia_reglage_du_foyer()
returns table (preset text, premiers jsonb, usd_par_eur numeric, plafond_microusd bigint)
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_qui record;
  v_maximum_foyer numeric := (select (s.value ->> 'amount')::numeric from public.instance_setting s
                               where s.key = 'ia_plafond_foyer_max_eur');
begin
  select * into v_qui from private.ia_reglage_qui();
  if v_maximum_foyer is null then
    raise exception 'ia_plafond_foyer_max_eur n''est pas posé' using errcode = 'object_not_in_prerequisite_state';
  end if;
  return query
    select coalesce(r.preset, 'equilibre'), coalesce(r.premiers, '{}'::jsonb), t.usd_par_eur,
           pg_catalog.floor(v_maximum_foyer * t.usd_par_eur * 1000000)::bigint
      from private.ia_taux_courant(public.maintenant()) t
      left join public.ia_reglage_modele r on r.household_id = v_qui.foyer;
end $$;

-- Le routeur, sous `popote_api` : le réglage du foyer de l'appel, dont la personne est membre.
create function private.ia_reglage_lit(p_foyer uuid, p_personne uuid)
returns table (preset text, premiers jsonb)
language plpgsql stable security definer set search_path = '' as $$
begin
  if not exists (select from public.user_profile where id = p_personne and household_id = p_foyer) then
    raise exception 'la personne n''est pas du foyer' using errcode = 'invalid_parameter_value';
  end if;
  return query
    select coalesce(r.preset, 'equilibre'), coalesce(r.premiers, '{}'::jsonb)
      from (select) as rien
      left join public.ia_reglage_modele r on r.household_id = p_foyer;
end $$;

revoke all on function
  private.ia_reglage_qui(), private.ia_reglage_tient(uuid), private.ia_reglage_ecrit(uuid, uuid, text, jsonb),
  public.ia_choisis_le_prereglage(text), public.ia_choisis_le_premier(text, text), public.ia_reglage_du_foyer(),
  private.ia_reglage_lit(uuid, uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function
  public.ia_choisis_le_prereglage(text), public.ia_choisis_le_premier(text, text), public.ia_reglage_du_foyer()
  to authenticated;
grant execute on function private.ia_reglage_lit(uuid, uuid) to popote_api;
