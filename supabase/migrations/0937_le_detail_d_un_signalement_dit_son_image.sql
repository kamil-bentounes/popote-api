-- ═══════════════════════════════════════════════════════════════════════════
-- 0937 · LE DÉTAIL D'UN SIGNALEMENT DIT SON IMAGE (défaut verif-monde-foyer, tour 4)
--
-- Toucher une ligne de « Mes signalements » montre ce qui a été envoyé (spec Foyer et réglages § 10.2) : l'image
-- jointe en fait partie, mais `public.un_signalement` (0299) ne disait pas qu'il y en avait une, et l'écran ne
-- pouvait ni la montrer ni la mentionner. La fonction rend `o_has_image` : vrai tant que l'image est là (0305 la
-- retire au passage à Réparé ou Fermé), et c'est alors que `l_image_d_un_signalement` la rend.
--
-- DROITS : inchangés, à `authenticated` seul.
-- COMPATIBLE avec l'appli en ligne : elle lit les colonnes par leur nom, la nouvelle est en dernier.
-- RETOUR ARRIÈRE : recréer la fonction de 0299 (§ 3) et ses droits après
--   drop function public.un_signalement(uuid);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

drop function public.un_signalement(uuid);

create function public.un_signalement(p_id uuid)
returns table (
  o_id uuid, o_text text, o_screen text, o_app_version text, o_error_refs text[], o_device_os text,
  o_device_browser text, o_state text, o_created_at timestamptz, o_state_at timestamptz, o_messages jsonb,
  o_has_image boolean
)
language plpgsql
stable
security definer
set search_path = ''
as $$
declare
  v_person uuid := auth.uid();
begin
  if v_person is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  return query
  select r.id, r.text, r.screen, r.app_version, r.error_refs, r.device_os, r.device_browser, r.state,
         r.created_at, r.state_at,
         coalesce((select pg_catalog.jsonb_agg(
                     pg_catalog.jsonb_build_object('id', m.id, 'author', m.author, 'body', m.body,
                                                   'created_at', m.created_at)
                     order by m.created_at, m.id)
                     from public.bug_report_message m where m.report_id = r.id), '[]'::jsonb),
         exists (select 1 from public.bug_report_image i where i.report_id = r.id)
    from public.bug_report r
   where r.id = p_id and r.person_id = v_person;
end $$;
comment on function public.un_signalement(uuid) is
  'Un signalement de la personne, ses mots et la présence de son image ; rien s''il est inconnu ou à un autre. '
  'authenticated seul.';

revoke all on function public.un_signalement(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.un_signalement(uuid) to authenticated;
