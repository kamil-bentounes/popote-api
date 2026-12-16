-- ═══════════════════════════════════════════════════════════════════════════
-- 0932 · EFFACER LE NOM DU FOYER L'OUBLIE (monde Foyer et réglages, spec § 8 : « sans nom, le foyer s'appelle
-- Sam et Léa »)
--
-- 0303 laissait `household.name` garder le dernier nom choisi quand on l'efface, pour l'ancienne appli : le nom
-- effacé restait en base et revenait dans « Télécharger mes données ». Effacer le nom remet désormais `name` à
-- « Mon foyer », le nom que l'ancienne appli donne à un foyer qu'on n'a pas nommé (0091). Le reste de 0303 ne
-- change pas : un `name` écrit par l'ancienne appli devient le nom choisi s'il en a la forme, et reste tel
-- quel sinon.
--
-- Rattrapage : un foyer sans nom choisi dont la version a bougé a vu son dernier changement effacer le nom ; si
-- son `name` a la forme d'un nom choisi, c'est le nom effacé (un `name` valide écrit par l'ancienne appli serait
-- devenu le nom choisi). Le déclencheur est coupé le temps de cette écriture, qu'il prendrait sinon pour un
-- nom écrit par l'ancienne appli.
--
-- COMPATIBLE avec l'appli en ligne : elle lit « Mon foyer » au lieu du nom effacé ; ce qu'elle écrit suit 0303.
--
-- RETOUR ARRIÈRE : redéfinir private.tg_household_version() avec le corps de 0303 (les noms effacés oubliés ne
-- reviennent pas).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

create or replace function private.tg_household_version()
returns trigger
language plpgsql
security invoker
set search_path = pg_catalog
as $$
declare
  v_written_name constant text := btrim(new.name);
begin
  if new.name is distinct from old.name and new.custom_name is not distinct from old.custom_name then
    new.custom_name := case when pg_input_is_valid(v_written_name, 'public.nom_de_foyer') then v_written_name end;
  elsif new.custom_name is null and old.custom_name is not null then
    new.name := 'Mon foyer';
  end if;
  new.name_version := case when new.custom_name is distinct from old.custom_name
                           then old.name_version + 1 else old.name_version end;
  new.name := coalesce(new.custom_name, new.name);
  return new;
end;
$$;
revoke all on function private.tg_household_version()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

alter table public.household disable trigger household_version;
update public.household h
   set name = 'Mon foyer'
 where h.custom_name is null
   and h.name_version > 1
   and h.name <> 'Mon foyer'
   and pg_catalog.pg_input_is_valid(h.name, 'public.nom_de_foyer');
alter table public.household enable trigger household_version;
