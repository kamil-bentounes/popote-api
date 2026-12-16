-- ═══════════════════════════════════════════════════════════════════════════
-- 0878 · LE DRESSAGE DIT QUI L'A CHANGÉ (spec Cuisiner § 12.3, critère 38)
--
-- « Tout ranger » refusé parce que l'autre vient de changer le dressage dit : « Léa vient de changer le dressage. »
-- La session ne savait pas qui l'avait changé.
--  - `cook_session.dressing_changed_by` : qui a avancé `dressing_version` en dernier. Un déclencheur le pose à
--    chaque avancée, quelle que soit l'écriture (nombre, partage, pesée, places : 0411, 0881) ; nul quand le
--    profil part, ou quand la base l'avance sans personne connectée (fin de la session).
--
-- COMPATIBLE avec l'appli en ligne : une colonne nulle, une fonction et un déclencheur neufs.
-- RETOUR ARRIÈRE : `drop trigger cook_session_note_qui_change_le_dressage on public.cook_session;
--   drop function private.cuisiner_note_qui_change_le_dressage();
--   alter table public.cook_session drop column dressing_changed_by;`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.cook_session
  add column dressing_changed_by uuid references public.user_profile (id) on delete set null;
comment on column public.cook_session.dressing_changed_by is
  'Qui a avancé `dressing_version` en dernier ; nul sans personne connectée, ou quand son profil part.';

create function private.cuisiner_note_qui_change_le_dressage() returns trigger
language plpgsql set search_path = '' as $$
begin
  new.dressing_changed_by := auth.uid();
  return new;
end $$;

create trigger cook_session_note_qui_change_le_dressage before update of dressing_version
  on public.cook_session
  for each row when (old.dressing_version is distinct from new.dressing_version)
  execute function private.cuisiner_note_qui_change_le_dressage();

revoke all on function private.cuisiner_note_qui_change_le_dressage()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
