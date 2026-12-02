-- ═══════════════════════════════════════════════════════════════════════════
-- 0174 · LES RÉGLAGES PUSH PAR MONDE ET LE CROCHET D'EFFACEMENT (plan des notifications push, N1b)
-- Un interrupteur par monde et par personne. Ce que le monde contient est dans le registre du code ; la base ne connaît que la FORME.
-- COMPATIBLE avec l'appli en ligne : objets neufs.
-- Retour arrière : drop function private.efface_les_donnees_push(uuid), public.mes_reglages_push(), public.regle_mon_push(text, boolean);
--                  drop table public.push_setting;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

create table public.push_setting (
  person_id uuid not null references auth.users (id) on delete cascade,
  world text not null check (world ~ '^[a-z][a-z0-9_]{2,40}$'),
  enabled boolean not null,
  updated_at timestamptz not null default now(),
  primary key (person_id, world)
);
alter table public.push_setting enable row level security;
alter table public.push_setting force row level security;
revoke all on public.push_setting from public, anon, authenticated, service_role, popote_api, popote_internal;

-- Le crochet d'effacement : appelé par `private.efface_le_compte` (A6) SI elle le trouve (`to_regprocedure`). M2a le redéfinit pour `push_essai`.
create function private.efface_les_donnees_push(p_person uuid) returns void
language sql volatile security definer set search_path = '' as $$
  delete from public.push_setting where person_id = p_person;
$$;
revoke all on function private.efface_les_donnees_push(uuid) from public, anon, authenticated, service_role, popote_api, popote_internal;

create function public.mes_reglages_push() returns table (world text, enabled boolean)
language plpgsql stable security definer set search_path = '' as $$
begin
  if auth.uid() is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  return query select s.world, s.enabled from public.push_setting s where s.person_id = auth.uid() order by s.world;
end $$;

create function public.regle_mon_push(p_world text, p_enabled boolean) returns void
language plpgsql volatile security definer set search_path = '' as $$
begin
  if auth.uid() is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  insert into public.push_setting as s (person_id, world, enabled) values (auth.uid(), p_world, p_enabled)
  on conflict (person_id, world) do update set enabled = excluded.enabled, updated_at = pg_catalog.now();
end $$;

-- Les deux fonctions de CE bloc, et elles seules.
revoke all on function public.mes_reglages_push(), public.regle_mon_push(text, boolean)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.mes_reglages_push(), public.regle_mon_push(text, boolean) to authenticated;
