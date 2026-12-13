-- ═══════════════════════════════════════════════════════════════════════════
-- 0305 · L'IMAGE D'UN SIGNALEMENT (plan Foyer et réglages, G16, migration GM6b ; spec § 10.1)
--
-- Une capture par signalement, jointe par son auteur, relue par lui seul. L'API la borne, la décode et la
-- réencode à partir des seuls pixels avant de l'écrire : la base ne garde jamais les octets reçus, seulement leur
-- empreinte (`received_sha256`), qui fait l'idempotence de l'envoi (les mêmes octets : `already_done`).
--
--  - `public.bug_report_image` : RLS forcée, aucune politique, aucun droit ; lue et écrite par les deux fonctions
--    ci-dessous seulement. Le type est l'un des deux que l'API produit ; 2 Mio au plus, comme l'envoi.
--  - `public.joint_une_image(p_report_id, p_content_type, p_received_sha256, p_data)` : sous la ligne du signalement
--    `for no key update` (comme `ajoute_un_mot` : deux envois ne joignent pas deux images, le passage du
--    propriétaire qui clôt attend ou fait attendre) ; inconnu ou d'un autre : `signalement_introuvable` ; une image
--    déjà là : `already_done` si l'empreinte est la même, sinon `image_deja_jointe` ; Réparé ou Fermé :
--    `signalement_clos` ; sinon `done`.
--  - `public.l_image_d_un_signalement(p_report_id)` : le type et les octets, pour l'auteur seul ; rien sinon.
--  - `private.tg_signalement_efface_l_image` (après le passage à Réparé ou Fermé) : l'image part dans la même
--    transaction, quel que soit l'auteur du passage. L'effacement du compte l'emporte avec le signalement (cascade).
--
-- DROITS : la table, à personne ; les deux fonctions publiques, `authenticated` seul ; le déclencheur, à personne.
-- COMPATIBLE avec l'appli en ligne : table et fonctions neuves ; le déclencheur n'agit que sur cette table.
-- RETOUR ARRIÈRE :
--   drop trigger bug_report_efface_l_image on public.bug_report;
--   drop function private.tg_signalement_efface_l_image(), public.l_image_d_un_signalement(uuid),
--     public.joint_une_image(uuid, text, bytea, bytea);
--   drop table public.bug_report_image;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. Les données ──────────────────────────────────────────────────────────
create table public.bug_report_image (
  report_id uuid primary key references public.bug_report (id) on delete cascade,
  content_type text not null check (content_type in ('image/jpeg', 'image/png')),
  received_sha256 bytea not null check (octet_length(received_sha256) = 32),
  data bytea not null check (octet_length(data) between 1 and 2097152)
);
comment on table public.bug_report_image is
  'L''image réencodée d''un signalement, une au plus. Aucun droit : joint_une_image et l_image_d_un_signalement seules.';

alter table public.bug_report_image enable row level security;
alter table public.bug_report_image force row level security;
revoke all on public.bug_report_image from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── 2. Joindre ──────────────────────────────────────────────────────────────
-- Rend `o_status` : `done`, `already_done`, `signalement_introuvable`, `image_deja_jointe` ou `signalement_clos`.
-- Un type, une empreinte ou des octets hors bornes lèvent `check_violation` (422 à la frontière).
create function public.joint_une_image(
  p_report_id uuid, p_content_type text, p_received_sha256 bytea, p_data bytea
)
returns table (o_status text)
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_person uuid := auth.uid();
  v_report public.bug_report%rowtype;
  v_received_sha256 bytea;
begin
  if v_person is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  if p_report_id is null or p_content_type is null or p_received_sha256 is null or p_data is null then
    raise exception 'Le signalement, le type, l''empreinte et l''image sont obligatoires.'
      using errcode = 'invalid_parameter_value';
  end if;
  select * into v_report from public.bug_report r
   where r.id = p_report_id and r.person_id = v_person
   for no key update;
  if not found then
    return query select 'signalement_introuvable'::text;
    return;
  end if;

  select i.received_sha256 into v_received_sha256 from public.bug_report_image i where i.report_id = p_report_id;
  if found and v_received_sha256 = p_received_sha256 then
    return query select 'already_done'::text;
    return;
  end if;
  if found then
    return query select 'image_deja_jointe'::text;
    return;
  end if;

  if v_report.state in ('fixed', 'closed') then
    return query select 'signalement_clos'::text;
    return;
  end if;

  insert into public.bug_report_image (report_id, content_type, received_sha256, data)
  values (p_report_id, p_content_type, p_received_sha256, p_data);
  return query select 'done'::text;
end $$;
comment on function public.joint_une_image(uuid, text, bytea, bytea) is
  'Joint l''image réencodée par l''API au signalement ouvert de la personne, une au plus. authenticated seul.';

-- ── 3. Relire ───────────────────────────────────────────────────────────────
create function public.l_image_d_un_signalement(p_report_id uuid)
returns table (o_content_type text, o_data bytea)
language sql
stable
security definer
set search_path = ''
as $$
  select i.content_type, i.data
    from public.bug_report_image i
    join public.bug_report r on r.id = i.report_id
   where i.report_id = p_report_id and r.person_id = (select auth.uid())
$$;
comment on function public.l_image_d_un_signalement(uuid) is
  'L''image d''un signalement de la personne, avec son type ; rien pour un autre ou un inconnu. authenticated seul.';

revoke all on function public.joint_une_image(uuid, text, bytea, bytea), public.l_image_d_un_signalement(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.joint_une_image(uuid, text, bytea, bytea), public.l_image_d_un_signalement(uuid)
  to authenticated;

-- ── 4. L'effacement à Réparé ou Fermé ───────────────────────────────────────
-- Après la garde de 0300, qui a validé le passage : ces deux états sont définitifs.
create function private.tg_signalement_efface_l_image()
returns trigger
language plpgsql
security definer
set search_path = ''
as $$
begin
  delete from public.bug_report_image i where i.report_id = new.id;
  return null;
end $$;
comment on function private.tg_signalement_efface_l_image() is
  'Efface l''image d''un signalement qui passe à Réparé ou Fermé, dans la même transaction. Déclencheur.';
create trigger bug_report_efface_l_image after update of state on public.bug_report
  for each row when (new.state in ('fixed', 'closed') and old.state is distinct from new.state)
  execute function private.tg_signalement_efface_l_image();

revoke all on function private.tg_signalement_efface_l_image()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
