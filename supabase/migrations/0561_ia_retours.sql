-- ═══════════════════════════════════════════════════════════════════════════
-- 0561 · « CE N'EST PAS ÇA » (plan des évaluations de l'IA, § 5.2, I14c)
--
-- Sous chaque réponse de Popote, la personne peut dire « Ce n'est pas ça » : une cause parmi quatre, et une question,
-- « Je garde cette phrase pour apprendre ? », non par défaut.
--
-- 1. `ia_retour` : un retour par tour, sans texte. Sa cause, son accord, et ce que la base retrouve du chemin du
--    tour (0560) : le nœud racine qui a rendu la réponse, et le dernier maillon servi. Le noter de nouveau change la
--    cause et l'accord ; la ligne reste la même. Il survit au fil (le rapport de la semaine compte les causes par
--    nœud) et part à 90 jours, au départ du foyer et avec le compte.
-- 2. `ia_retour_phrase` : la phrase et la réponse, déjà masquées par l'API (les prénoms du foyer sous un marqueur,
--    les adresses et les identifiants retirés), seulement si la personne a dit oui. Elle part quand l'accord est
--    retiré, quand le tour s'efface avec son fil, et à 30 jours : `ops/ia_exporte_les_retours.py` la sortira d'ici
--    vers le jeu privé, hors de tout dépôt.
-- 3. `mon_export_assistant_retours` : ses retours dans l'export de ses droits, sans la phrase.
--
-- Une seule écriture, `private.ia_note_un_retour`, réservée à `popote_api` : elle tient le foyer et la personne
-- (`ia_tient_le_membre`, 0324), puis le tour, qui doit être à la personne et fini.
--
-- COMPATIBLE avec l'appli en ligne : des tables et des fonctions neuves ; `efface_l_ia_de` efface en plus des tables
-- que rien n'écrit encore ; l'index de l'export gagne une colonne, que le code d'avant ignore.
--
-- RETOUR ARRIÈRE (les retours et les phrases gardées sont perdus) :
--   select cron.unschedule('ia-retours-purge');   -- si pg_cron est là
--   rejouer `private.efface_l_ia_de` de 0324 ;
--   drop function public.mon_export_assistant_index(), public.mon_export_assistant_retours(timestamptz, uuid, integer);
--   rejouer `public.mon_export_assistant_index` de 0325, son commentaire et ses droits ;
--   drop function private.ia_note_un_retour(uuid, uuid, uuid, uuid, text, boolean, text, text),
--     private.ia_purge_les_retours();
--   drop table public.ia_retour_phrase, public.ia_retour;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- Les motifs de `ia_appel` (0311) pour le nœud et le maillon.
create table public.ia_retour (
  id         uuid primary key default gen_random_uuid(),
  fil_id     uuid not null,
  tour_id    uuid not null,
  person_id  uuid not null references public.user_profile (id) on delete cascade,
  noeud      text check (noeud ~ '^[a-z][a-z0-9_]{0,62}$'),
  maillon    text check (maillon ~ '^[a-z_]{1,40}/@?[a-z0-9][a-z0-9./_-]{0,99}$'),
  cause      text not null check (cause in ('mauvais_chiffre', 'mauvais_ecran', 'pas_ce_que_j_ai_dit', 'autre')),
  accord     boolean not null,
  cree_le    timestamptz not null,
  modifie_le timestamptz not null,
  unique (fil_id, tour_id)
);
create index ia_retour_personne on public.ia_retour (person_id);
create index ia_retour_cree_le on public.ia_retour (cree_le);

-- Les bornes de `ia_tour` (0317), masquées : un marqueur ou « [contact masqué] » fait au plus quatre fois ce qu'il
-- remplace.
create table public.ia_retour_phrase (
  fil_id  uuid not null,
  tour_id uuid not null,
  phrase  text not null check (pg_catalog.char_length(phrase) between 1 and 8000),
  reponse text not null check (pg_catalog.char_length(reponse) <= 262144),
  cree_le timestamptz not null,
  primary key (fil_id, tour_id),
  foreign key (fil_id, tour_id) references public.ia_retour (fil_id, tour_id) on delete cascade,
  foreign key (fil_id, tour_id) references public.ia_tour (fil_id, id) on delete cascade
);
create index ia_retour_phrase_cree_le on public.ia_retour_phrase (cree_le);

alter table public.ia_retour enable row level security;
alter table public.ia_retour force row level security;
alter table public.ia_retour_phrase enable row level security;
alter table public.ia_retour_phrase force row level security;
revoke all on table public.ia_retour, public.ia_retour_phrase
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── L'écriture ──────────────────────────────────────────────────────────────
-- `reponse_introuvable` : le tour n'est pas à la personne, pas dans ce fil, ou pas fini ; rien ne dit lequel. Sans
-- accord, la phrase reçue est ignorée, et celle déjà gardée part. Avec accord et sans phrase (le message du tour,
-- gardé deux jours, n'est plus là), celle déjà gardée reste.
create function private.ia_note_un_retour(
  p_foyer uuid, p_personne uuid, p_fil uuid, p_tour uuid, p_cause text, p_accord boolean, p_phrase text,
  p_reponse text, out issue text, out phrase_gardee boolean)
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_maintenant constant timestamptz := public.maintenant();
begin
  if p_accord is null or (p_phrase is null) <> (p_reponse is null) then
    raise exception 'un retour dit son accord, et une phrase vient avec sa réponse'
      using errcode = 'invalid_parameter_value';
  end if;
  perform private.ia_tient_le_membre(p_foyer, p_personne);
  perform from public.ia_tour t
   where t.fil_id = p_fil and t.id = p_tour and t.person_id = p_personne and t.etat = 'fini'
     for key share;
  if not found then
    issue := 'reponse_introuvable';
    phrase_gardee := false;
    return;
  end if;

  insert into public.ia_retour (fil_id, tour_id, person_id, noeud, maillon, cause, accord, cree_le, modifie_le)
  values (p_fil, p_tour, p_personne,
          (select s.noeud from public.ia_trace s
            where s.tour_id = p_tour and s.graphe = 'fil' and s.premier_mot_ms is not null
            order by s.rang desc limit 1),
          (select a.maillon_servi from public.ia_appel a
            where a.tour_id = p_tour and a.maillon_servi is not null
            order by a.cree_le desc, a.id desc limit 1),
          p_cause, p_accord, v_maintenant, v_maintenant)
  on conflict (fil_id, tour_id) do update
    set cause = excluded.cause, accord = excluded.accord, modifie_le = excluded.modifie_le;

  if not p_accord then
    delete from public.ia_retour_phrase r where r.fil_id = p_fil and r.tour_id = p_tour;
  elsif p_phrase is not null then
    insert into public.ia_retour_phrase (fil_id, tour_id, phrase, reponse, cree_le)
    values (p_fil, p_tour, p_phrase, p_reponse, v_maintenant)
    on conflict (fil_id, tour_id) do nothing;
  end if;
  issue := 'note';
  phrase_gardee := exists (select from public.ia_retour_phrase r where r.fil_id = p_fil and r.tour_id = p_tour);
end $$;

-- ── La purge ────────────────────────────────────────────────────────────────
create function private.ia_purge_les_retours()
returns void language sql volatile security definer set search_path = '' as $$
  delete from public.ia_retour_phrase where cree_le <= public.maintenant() - interval '30 days';
  delete from public.ia_retour where cree_le <= public.maintenant() - interval '90 days';
$$;

-- ── Le départ ───────────────────────────────────────────────────────────────
-- 0324, plus ses retours (leurs phrases avec eux).
create or replace function private.efface_l_ia_de(p_person uuid)
returns void language plpgsql volatile security definer set search_path = '' as $$
declare
  v_fils uuid[];
begin
  perform private.efface_ia_quota(p_person);
  perform private.efface_ia_appel(p_person);
  perform private.efface_ia_cache(p_person);
  delete from public.ia_fait where person_id = p_person;
  delete from public.ia_retour where person_id = p_person;

  select coalesce(pg_catalog.array_agg(f.id), '{}') into v_fils
    from (select id from public.ia_fil where person_id = p_person order by id for update) f;
  insert into public.ia_effacement (fil_id, efface_le)
  select fil, public.maintenant() from pg_catalog.unnest(v_fils) fil
  on conflict (fil_id) do update set efface_le = excluded.efface_le;
  perform private.ia_efface_les_fils(v_fils);
end $$;

-- ── L'export de ses droits ──────────────────────────────────────────────────
-- Comme 0325 : la personne prise avant toute lecture, clé `(cree_le, id)`. Ni la phrase ni la réponse : elles sont
-- déjà dans ses fils tant qu'ils vivent, et ce que le jeu privé en garde est compté ici (`phrase_kept`).
create function public.mon_export_assistant_retours(p_apres_cree timestamptz, p_apres_id uuid, p_limite integer)
returns table (cree_le timestamptz, id uuid, item jsonb)
language plpgsql
stable
security definer
set search_path = ''
as $$
#variable_conflict use_column
declare
  v_moi constant uuid := private.qui_exporte();
begin
  return query
  select r.cree_le, r.id,
         pg_catalog.jsonb_build_object('at', r.cree_le, 'updated_at', r.modifie_le, 'cause', r.cause,
                                       'node', r.noeud, 'model', r.maillon, 'keep_phrase', r.accord,
                                       'phrase_kept', exists (select from public.ia_retour_phrase p
                                                               where p.fil_id = r.fil_id and p.tour_id = r.tour_id))
    from public.ia_retour r
   where r.person_id = v_moi
     and (p_apres_cree is null or (r.cree_le, r.id) > (p_apres_cree, p_apres_id))
   order by r.cree_le, r.id
   limit private.limite_d_export(p_limite);
end;
$$;

drop function public.mon_export_assistant_index();
create function public.mon_export_assistant_index()
returns table (assistant_fils bigint, assistant_faits bigint, assistant_usage bigint, assistant_retours bigint)
language plpgsql
stable
security definer
set search_path = ''
as $$
declare
  v_moi constant uuid := private.qui_exporte();
begin
  return query
  select (select count(*) from public.ia_fil f where f.person_id = v_moi),
         (select count(*) from public.ia_fait f where f.person_id = v_moi),
         (select count(*) from public.ia_appel a where a.person_id = v_moi),
         (select count(*) from public.ia_retour r where r.person_id = v_moi);
end;
$$;

comment on function public.mon_export_assistant_retours(timestamptz, uuid, integer) is
  'Une page de ses retours « Ce n''est pas ça », après (cree_le, id), sans la phrase. authenticated seul.';
comment on function public.mon_export_assistant_index() is
  'Le nombre d''éléments de chaque section de l''assistant de son export. authenticated seul.';

-- ── Les droits ──────────────────────────────────────────────────────────────
revoke all on function
  private.ia_note_un_retour(uuid, uuid, uuid, uuid, text, boolean, text, text), private.ia_purge_les_retours(),
  public.mon_export_assistant_retours(timestamptz, uuid, integer), public.mon_export_assistant_index()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function private.ia_note_un_retour(uuid, uuid, uuid, uuid, text, boolean, text, text)
  to popote_api;
grant execute on function public.mon_export_assistant_retours(timestamptz, uuid, integer),
  public.mon_export_assistant_index() to authenticated;

/* Planification gardée comme 0311 : sans `pg_cron`, la migration passe et un avertissement le dit. */
do $$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    begin
      execute $q$select cron.schedule('ia-retours-purge', '27 4 * * *', 'select private.ia_purge_les_retours()')$q$;
    exception when others then
      raise warning 'LA PURGE DES RETOURS DE L''ASSISTANT N''EST PAS PLANIFIÉE : % (job « ia-retours-purge »).',
        sqlerrm;
    end;
  else
    raise warning 'LA PURGE DES RETOURS DE L''ASSISTANT N''EST PAS PLANIFIÉE : pg_cron est absent. Active-le '
      '(Database > Extensions), puis : select cron.schedule(''ia-retours-purge'', ''27 4 * * *'', '
      '''select private.ia_purge_les_retours()'').';
  end if;
end $$;
