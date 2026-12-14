-- ═══════════════════════════════════════════════════════════════════════════
-- 0352 · LE TICKET LU (plan Cuisiner, C8c ; spec § 13 ; critère 47)
--
-- `receipt_draft` : la lecture d'un ticket de caisse, le temps que la personne la relise. Une ligne par photo et par
-- personne (`photo_fingerprint`, l'empreinte du JPEG ré-encodé, jamais la photo) : la même photo relue rend le même
-- brouillon, sans modèle ni quota. Son contenu est ce que l'API a gardé du ticket, déjà nettoyé (`domain.receipt` :
-- aucun numéro de carte, de fidélité ni code-barres) et rapproché des aliments ; la base n'en vérifie que la forme
-- d'objet et la taille. Il est à la personne qui a lu, dans le foyer où elle a lu ; il vit sept jours, et
-- `private.cuisiner_purge_les_tickets_lus` efface chaque nuit les échus.
--
-- Aucun rôle de personne n'écrit le brouillon ni ne l'enregistre : trois fonctions `security definer`, exécutables
-- par `popote_api` seul (`base.connexion()`), à qui l'API passe la personne de la session. Un client Supabase ne
-- peut donc ni y écrire un contenu que l'API n'a pas nettoyé, ni en tirer un ticket.
--  - `cuisiner_garde_un_ticket_lu` : garde une lecture ; la même photo de la même personne rend `deja_lu` et son
--    brouillon, sauf échu ou d'un autre foyer, que la lecture remplace (la version continue : un `If-Match` d'avant
--    ne vaut plus).
--  - `cuisiner_corrige_un_ticket` : écrit une correction à la version lue, tant que le ticket n'est pas enregistré.
--  - `cuisiner_enregistre_un_ticket` : « Enregistrer », à la version lue. Écrit `receipt` et ses `receipt_line`
--    (une ligne sans prix ou une remise n'apprend aucun prix : elle n'en a pas) ; le déclencheur de `receipt_line`
--    apprend le prix (`household_price`), que l'estimation de la liste lit (0373). Une seule fois par brouillon :
--    rejoué, sur deux téléphones ou après une réponse perdue, il rend le même ticket (`deja_enregistre`).
--    `receipt_id` n'a pas de clé étrangère : un ticket supprimé ensuite a été enregistré, et ne se refait pas.
-- Inconnu, échu, d'une autre personne ou d'un autre foyer : `brouillon_introuvable`, la même réponse.
--
-- VERROUS : la ligne du brouillon (`for update`), puis les lignes neuves du ticket ; le déclencheur prend celles de
-- `household_price` qu'il met à jour. Ni foyer, ni personne.
--
-- COMPATIBLE avec l'appli en ligne : une table neuve, quatre fonctions neuves, une clé de plus dans l'export ; les
-- tickets s'écrivent dans les tables de 0024 comme l'ancienne appli les écrit.
-- RETOUR ARRIÈRE : `select cron.unschedule('receipt-draft-purge');` (si pg_cron est là), `drop function
-- private.cuisiner_purge_les_tickets_lus(), public.cuisiner_enregistre_un_ticket(uuid, uuid, integer),
-- public.cuisiner_corrige_un_ticket(uuid, uuid, integer, jsonb), public.cuisiner_garde_un_ticket_lu(uuid, text,
-- jsonb);`, `create or replace public.export_my_data()` avec sa définition d'avant cette migration, sans
-- `receipt_drafts`, puis `drop table public.receipt_draft;` (les brouillons partent, les tickets enregistrés restent).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create table public.receipt_draft (
  id                uuid primary key default gen_random_uuid(),
  household_id      uuid not null references public.household (id) on delete cascade,
  person_id         uuid not null references public.user_profile (id) on delete cascade,
  photo_fingerprint text not null check (photo_fingerprint ~ '^[0-9a-f]{64}$'),
  content           jsonb not null check (jsonb_typeof(content) = 'object' and octet_length(content::text) <= 65536),
  version           int not null default 1 check (version > 0),
  receipt_id        uuid,
  created_at        timestamptz not null default now(),
  expires_at        timestamptz not null default now() + interval '7 days',
  unique (person_id, photo_fingerprint)
);
-- La clé unique sert la personne ; la suppression d'un foyer et la purge ont chacune leur index.
create index receipt_draft_par_foyer on public.receipt_draft (household_id);
create index receipt_draft_par_echeance on public.receipt_draft (expires_at);

alter table public.receipt_draft enable row level security;
alter table public.receipt_draft force row level security;
create policy receipt_draft_lecture on public.receipt_draft for select to authenticated
  using (person_id = (select auth.uid()) and household_id = (select public.current_household()));

revoke all on table public.receipt_draft from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.receipt_draft to authenticated;

-- ── Garder une lecture ──────────────────────────────────────────────────────
/* L'insertion d'abord : deux lectures de la même photo se sérialisent sur la clé unique, et la seconde trouve la
   première. La boucle couvre la purge qui effacerait la ligne entre l'insertion refusée et le verrou. */
create function public.cuisiner_garde_un_ticket_lu(p_person uuid, p_fingerprint text, p_content jsonb)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_household constant uuid := (select p.household_id from public.user_profile p where p.id = p_person);
  v_now constant timestamptz := public.maintenant();
  v_draft public.receipt_draft;
begin
  if v_household is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;

  loop
    insert into public.receipt_draft (household_id, person_id, photo_fingerprint, content, created_at, expires_at)
    values (v_household, p_person, p_fingerprint, p_content, v_now, v_now + interval '7 days')
    on conflict (person_id, photo_fingerprint) do nothing
    returning * into v_draft;
    if found then
      return jsonb_build_object('status', 'ok', 'id', v_draft.id);
    end if;
    select * into v_draft from public.receipt_draft
     where person_id = p_person and photo_fingerprint = p_fingerprint
       for update;
    exit when found;
  end loop;

  if v_draft.household_id = v_household and v_draft.expires_at > v_now then
    return jsonb_build_object('status', 'deja_lu', 'id', v_draft.id);
  end if;
  update public.receipt_draft
     set household_id = v_household, content = p_content, version = version + 1, receipt_id = null,
         created_at = v_now, expires_at = v_now + interval '7 days'
   where id = v_draft.id;
  return jsonb_build_object('status', 'ok', 'id', v_draft.id);
end $$;

-- ── Corriger ────────────────────────────────────────────────────────────────
create function public.cuisiner_corrige_un_ticket(p_person uuid, p_draft uuid, p_version int, p_content jsonb)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_draft public.receipt_draft;
begin
  select d.* into v_draft from public.receipt_draft d
    join public.user_profile p on p.id = d.person_id and p.household_id = d.household_id
   where d.id = p_draft and d.person_id = p_person and d.expires_at > public.maintenant()
     for update of d;
  if not found then
    return jsonb_build_object('status', 'brouillon_introuvable');
  end if;
  if v_draft.receipt_id is not null then
    return jsonb_build_object('status', 'deja_enregistre', 'receipt_id', v_draft.receipt_id);
  end if;
  if v_draft.version <> p_version then
    return jsonb_build_object('status', 'version_perimee', 'version', v_draft.version);
  end if;

  update public.receipt_draft set content = p_content, version = version + 1 where id = p_draft;
  return jsonb_build_object('status', 'ok');
end $$;

-- ── Enregistrer ─────────────────────────────────────────────────────────────
/* Le contenu n'a été écrit que par les deux fonctions précédentes, donc par l'API : nettoyé, aux bornes de
   `domain.receipt`. Un aliment supprimé depuis la lecture laisse sa ligne, sans aliment. */
create function public.cuisiner_enregistre_un_ticket(p_person uuid, p_draft uuid, p_version int)
returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_draft public.receipt_draft;
  v_receipt uuid;
begin
  select d.* into v_draft from public.receipt_draft d
    join public.user_profile p on p.id = d.person_id and p.household_id = d.household_id
   where d.id = p_draft and d.person_id = p_person and d.expires_at > public.maintenant()
     for update of d;
  if not found then
    return jsonb_build_object('status', 'brouillon_introuvable');
  end if;
  if v_draft.receipt_id is not null then
    return jsonb_build_object('status', 'deja_enregistre', 'receipt_id', v_draft.receipt_id);
  end if;
  if v_draft.version <> p_version then
    return jsonb_build_object('status', 'version_perimee', 'version', v_draft.version);
  end if;

  insert into public.receipt (household_id, bought_at, total_eur)
  values (v_draft.household_id, public.aujourdhui(), (v_draft.content ->> 'total_cents')::numeric / 100)
  returning id into v_receipt;
  insert into public.receipt_line (receipt_id, household_id, label, quantity, unit, price_eur, food_id, confidence)
  select v_receipt, v_draft.household_id, l.label, l.quantity, l.unit, l.price_cents::numeric / 100, f.id,
         coalesce(l.confidence, 0)
    from jsonb_to_recordset(v_draft.content -> 'lines')
           as l (label text, quantity numeric, unit text, price_cents int, food_id uuid, confidence numeric)
    left join public.food f on f.id = l.food_id
   where l.price_cents >= 0;
  update public.receipt_draft set receipt_id = v_receipt where id = p_draft;
  return jsonb_build_object('status', 'ok', 'receipt_id', v_receipt);
end $$;

revoke all on function public.cuisiner_garde_un_ticket_lu(uuid, text, jsonb),
                       public.cuisiner_corrige_un_ticket(uuid, uuid, integer, jsonb),
                       public.cuisiner_enregistre_un_ticket(uuid, uuid, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.cuisiner_garde_un_ticket_lu(uuid, text, jsonb),
                          public.cuisiner_corrige_un_ticket(uuid, uuid, integer, jsonb),
                          public.cuisiner_enregistre_un_ticket(uuid, uuid, integer)
  to popote_api;

-- ── La purge ────────────────────────────────────────────────────────────────
/* Comme celle des brouillons de recette (0262) : par lots de 1000, l'échéance relue sur la ligne supprimée. */
create function private.cuisiner_purge_les_tickets_lus() returns integer
language plpgsql security definer set search_path = '' as $$
declare
  v_batch_size constant integer := 1000;
  v_erased integer := 0;
  v_batch integer;
begin
  loop
    delete from public.receipt_draft
     where id in (select d.id from public.receipt_draft d where d.expires_at <= now() limit v_batch_size)
       and expires_at <= now();
    get diagnostics v_batch = row_count;
    v_erased := v_erased + v_batch;
    exit when v_batch < v_batch_size;
  end loop;
  return v_erased;
end $$;
revoke all on function private.cuisiner_purge_les_tickets_lus()
  from public, anon, authenticated, service_role, popote_api, popote_internal;

/* Sans `pg_cron`, la migration passe et un avertissement le dit. 03 h 27 UTC. */
do $$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    begin
      execute $q$select cron.schedule('receipt-draft-purge', '27 3 * * *',
        'select private.cuisiner_purge_les_tickets_lus()')$q$;
    exception when others then
      raise warning 'LA PURGE DES TICKETS LUS N''EST PAS PLANIFIÉE : % (job « receipt-draft-purge »).', sqlerrm;
    end;
  else
    raise warning 'LA PURGE DES TICKETS LUS N''EST PAS PLANIFIÉE : pg_cron est absent. Active-le (Database > '
      'Extensions), puis : select cron.schedule(''receipt-draft-purge'', ''27 3 * * *'', '
      '''select private.cuisiner_purge_les_tickets_lus()'').';
  end if;
end $$;

-- ── L'export ────────────────────────────────────────────────────────────────
-- Joint comme `recipe_drafts` (0262) : les tickets lus de la personne, pas ceux du foyer.
do $migration$
declare
  v_body text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_end constant text := E'  )\n$function$';
  v_addition constant text :=
    E'  ) || jsonb_build_object(\n    \'receipt_drafts\', (select coalesce(jsonb_agg(to_jsonb(d)), \'[]\'::jsonb)\n'
    || E'                        from public.receipt_draft d, hh\n'
    || E'                       where d.household_id = hh.id and d.person_id = auth.uid())\n';
begin
  if v_body not like '%receipt_drafts%' then
    v_body := replace(v_body, v_end, v_addition || v_end);
    if v_body not like '%receipt_drafts%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_body;
  end if;
end $migration$;
