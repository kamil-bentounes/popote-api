-- ═══════════════════════════════════════════════════════════════════════════
-- 0351 · LE PLAFOND DE LA VOIX DE POPOTE (plan socle 0.6, J2)
--
-- Huit réponses dites par jour et par foyer : au-delà, la voix de l'appareil lit la réponse. Le jour est celui du
-- quota de l'assistant (`private.ia_fenetres`, de 6 h à 6 h à Paris). Une ligne par foyer et par jour, que seule
-- `private.ia_dit_une_reponse` écrit : elle compte une réponse de plus si le foyer n'a pas atteint le plafond, et
-- efface les jours passés de tous les foyers. Aucune donnée d'une personne : un compte, qui part avec le foyer.
--
-- COMPATIBLE avec l'appli en ligne : une table et une fonction neuves, que seule la route de la voix appelle.
--
-- Retour arrière :
--   drop function private.ia_dit_une_reponse(uuid);
--   drop table public.ia_voix_du_jour;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

create table public.ia_voix_du_jour (
  household_id uuid not null references public.household (id) on delete cascade,
  debut_jour   timestamptz not null,
  dites        integer not null check (dites between 1 and 8),
  primary key (household_id, debut_jour)
);

alter table public.ia_voix_du_jour enable row level security;
alter table public.ia_voix_du_jour force row level security;
revoke all on table public.ia_voix_du_jour
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- Vrai : la réponse peut être dite, elle est comptée. Faux : le foyer a eu ses huit réponses du jour. Deux appels
-- simultanés du même foyer se suivent sur la même ligne : le neuvième ne passe jamais.
create function private.ia_dit_une_reponse(p_household uuid)
returns boolean language plpgsql volatile security definer set search_path = '' as $$
declare
  v_debut timestamptz := (select f.debut_jour from private.ia_fenetres(public.maintenant()) f);
  v_dites integer;
begin
  delete from public.ia_voix_du_jour where debut_jour < v_debut;
  insert into public.ia_voix_du_jour as v (household_id, debut_jour, dites) values (p_household, v_debut, 1)
    on conflict (household_id, debut_jour) do update set dites = v.dites + 1 where v.dites < 8
    returning v.dites into v_dites;
  return v_dites is not null;
end $$;

revoke all on function private.ia_dit_une_reponse(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function private.ia_dit_une_reponse(uuid) to popote_api;
