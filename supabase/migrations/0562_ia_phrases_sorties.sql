-- ═══════════════════════════════════════════════════════════════════════════
-- 0562 · LES PHRASES GARDÉES SORTENT DE LA BASE (plan des évaluations de l'IA, § 5.2, I14c)
--
-- Une phrase gardée avec l'accord (0561) ne reste pas en base : `ops/ia_exporte_les_retours.py` la copie dans le
-- dossier du jeu privé, hors de tout dépôt, et l'efface d'ici dans la même transaction. Le dossier ne se lit pas
-- d'ici : la base tient le registre, sans texte, de ce qui y est, pour que la personne garde la main.
--
-- 1. `ia_phrase_sortie` : une ligne par phrase sortie (le fil, le tour, la personne, quand), et `a_retirer_le`
--    quand l'accord est retiré ou que la personne part ; la personne passe à nul si son profil part sans
--    `efface_l_ia_de`. `ops/ia_efface_les_retours.py` retire alors la ligne du dossier, puis du registre.
-- 2. `private.ia_sort_les_phrases(limite)` : prend les phrases gardées, les inscrit au registre et les efface,
--    et les rend au script, qui les écrit avant de valider. Une écriture ratée annule tout : rien n'est perdu.
-- 3. `private.ia_retire_les_phrases()` : efface du registre ce qui doit quitter le dossier, et rend ce qui
--    y reste ; le script garde du dossier ce qu'elle rend, et rien d'autre.
-- 4. `private.ia_retire_mon_accord` : tout retirer d'un geste (`DELETE /assistant/retours/phrases`), même
--    quand le tour ou le retour n'existe plus.
-- 5. `ia_note_un_retour` : retirer l'accord d'un tour inscrit sa ligne à retirer ; une phrase déjà sortie
--    n'est pas reprise, et compte comme gardée. `efface_l_ia_de` inscrit toutes ses lignes à retirer.
-- 6. L'export de ses droits : la section `assistant_phrases` compte ce qui est dans le dossier, sans texte ;
--    `phrase_kept` de `assistant_retours` le compte aussi.
--
-- Les deux scripts se suivent sous un même verrou consultatif, pris par les deux fonctions : le ménage ne retire
-- jamais une ligne qu'une sortie est en train d'écrire.
--
-- Verrous : `ia_retire_mon_accord` tient le foyer et la personne (`ia_tient_le_membre`), puis les lignes.
-- `ia_sort_les_phrases` ne prend que des phrases libres (`skip locked`) ; un retrait d'accord concurrent attend sa
-- fin pour effacer la phrase, puis inscrit au registre, qu'il voit alors, la ligne à retirer.
--
-- COMPATIBLE avec l'appli en ligne : des objets neufs ; `ia_note_un_retour` garde sa signature et ses issues ;
-- l'index de l'export gagne une colonne, que le code d'avant ignore.
--
-- RETOUR ARRIÈRE (le registre est perdu : vider d'abord le dossier privé, ses lignes n'auraient plus de maître) :
--   rejouer `private.ia_note_un_retour`, `private.efface_l_ia_de` et `public.mon_export_assistant_retours` de 0561 ;
--   drop function public.mon_export_assistant_index(), public.mon_export_assistant_phrases(timestamptz, uuid, integer);
--   rejouer `public.mon_export_assistant_index` de 0561, son commentaire et ses droits ;
--   drop function private.ia_sort_les_phrases(integer), private.ia_retire_les_phrases(),
--     private.ia_retire_mon_accord(uuid, uuid);
--   drop table public.ia_phrase_sortie;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- Sans clé vers le tour ni le retour : la ligne du dossier leur survit, jusqu'au retrait de l'accord.
create table public.ia_phrase_sortie (
  fil_id       uuid not null,
  tour_id      uuid not null,
  person_id    uuid references public.user_profile (id) on delete set null,
  sortie_le    timestamptz not null,
  a_retirer_le timestamptz,
  primary key (fil_id, tour_id)
);
create index ia_phrase_sortie_personne on public.ia_phrase_sortie (person_id);

alter table public.ia_phrase_sortie enable row level security;
alter table public.ia_phrase_sortie force row level security;
revoke all on table public.ia_phrase_sortie
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- ── La sortie et le ménage du dossier ───────────────────────────────────────
create function private.ia_verrouille_le_jeu_prive()
returns void language sql volatile security definer set search_path = '' as $$
  select pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtext('popote.ia_jeu_prive'));
$$;

create function private.ia_sort_les_phrases(p_limite integer)
returns table (fil_id uuid, tour_id uuid, person_id uuid, cause text, noeud text, maillon text, phrase text,
               reponse text, cree_le timestamptz)
language plpgsql volatile security definer set search_path = '' as $$
#variable_conflict use_column
begin
  perform private.ia_verrouille_le_jeu_prive();
  return query
  with prises as (
    select p.fil_id, p.tour_id, r.person_id, r.cause, r.noeud, r.maillon, p.phrase, p.reponse, p.cree_le
      from public.ia_retour_phrase p
      join public.ia_retour r on r.fil_id = p.fil_id and r.tour_id = p.tour_id
     order by p.cree_le, p.tour_id
     limit p_limite
       for update of p skip locked
  ), inscrites as (
    insert into public.ia_phrase_sortie (fil_id, tour_id, person_id, sortie_le)
    select s.fil_id, s.tour_id, s.person_id, public.maintenant() from prises s
    on conflict (fil_id, tour_id) do update
      set person_id = excluded.person_id, sortie_le = excluded.sortie_le, a_retirer_le = null
  ), effacees as (
    delete from public.ia_retour_phrase p using prises s where p.fil_id = s.fil_id and p.tour_id = s.tour_id
  )
  select s.fil_id, s.tour_id, s.person_id, s.cause, s.noeud, s.maillon, s.phrase, s.reponse, s.cree_le
    from prises s;
end $$;

create function private.ia_retire_les_phrases()
returns table (tour_id uuid)
language plpgsql volatile security definer set search_path = '' as $$
#variable_conflict use_column
begin
  perform private.ia_verrouille_le_jeu_prive();
  delete from public.ia_phrase_sortie s where s.a_retirer_le is not null or s.person_id is null;
  return query select s.tour_id from public.ia_phrase_sortie s;
end $$;

-- ── Le retrait de l'accord ──────────────────────────────────────────────────
create function private.ia_retire_mon_accord(p_foyer uuid, p_personne uuid)
returns void language plpgsql volatile security definer set search_path = '' as $$
declare
  v_maintenant constant timestamptz := public.maintenant();
begin
  perform private.ia_tient_le_membre(p_foyer, p_personne);
  update public.ia_retour r set accord = false, modifie_le = v_maintenant
   where r.person_id = p_personne and r.accord;
  delete from public.ia_retour_phrase p
   using public.ia_retour r
   where r.person_id = p_personne and p.fil_id = r.fil_id and p.tour_id = r.tour_id;
  update public.ia_phrase_sortie s set a_retirer_le = v_maintenant
   where s.person_id = p_personne and s.a_retirer_le is null;
end $$;

-- Dans la base, ou sortie et pas encore à retirer.
create function private.ia_phrase_gardee(p_fil uuid, p_tour uuid)
returns boolean language sql stable security definer set search_path = '' as $$
  select exists (select from public.ia_retour_phrase p where p.fil_id = p_fil and p.tour_id = p_tour)
      or exists (select from public.ia_phrase_sortie s
                  where s.fil_id = p_fil and s.tour_id = p_tour and s.a_retirer_le is null);
$$;

create or replace function private.ia_note_un_retour(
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
    -- Après l'effacement, qui attend une sortie en cours : sa ligne est alors au registre.
    delete from public.ia_retour_phrase r where r.fil_id = p_fil and r.tour_id = p_tour;
    update public.ia_phrase_sortie s set a_retirer_le = v_maintenant
     where s.fil_id = p_fil and s.tour_id = p_tour and s.a_retirer_le is null;
  elsif p_phrase is not null
        and not exists (select from public.ia_phrase_sortie s
                         where s.fil_id = p_fil and s.tour_id = p_tour and s.a_retirer_le is null) then
    insert into public.ia_retour_phrase (fil_id, tour_id, phrase, reponse, cree_le)
    values (p_fil, p_tour, p_phrase, p_reponse, v_maintenant)
    on conflict (fil_id, tour_id) do nothing;
  end if;
  issue := 'note';
  phrase_gardee := private.ia_phrase_gardee(p_fil, p_tour);
end $$;

-- ── Le départ ───────────────────────────────────────────────────────────────
-- 0561, plus ses lignes du dossier, à retirer.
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
  update public.ia_phrase_sortie set a_retirer_le = public.maintenant()
   where person_id = p_person and a_retirer_le is null;

  select coalesce(pg_catalog.array_agg(f.id), '{}') into v_fils
    from (select id from public.ia_fil where person_id = p_person order by id for update) f;
  insert into public.ia_effacement (fil_id, efface_le)
  select fil, public.maintenant() from pg_catalog.unnest(v_fils) fil
  on conflict (fil_id) do update set efface_le = excluded.efface_le;
  perform private.ia_efface_les_fils(v_fils);
end $$;

-- ── L'export de ses droits ──────────────────────────────────────────────────
create or replace function public.mon_export_assistant_retours(p_apres_cree timestamptz, p_apres_id uuid,
                                                               p_limite integer)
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
                                       'phrase_kept', private.ia_phrase_gardee(r.fil_id, r.tour_id))
    from public.ia_retour r
   where r.person_id = v_moi
     and (p_apres_cree is null or (r.cree_le, r.id) > (p_apres_cree, p_apres_id))
   order by r.cree_le, r.id
   limit private.limite_d_export(p_limite);
end;
$$;

-- Ce qui est dans le dossier : quand, et si son retrait est demandé. Ni texte ni tour.
create function public.mon_export_assistant_phrases(p_apres_sortie timestamptz, p_apres_tour uuid,
                                                    p_limite integer)
returns table (sortie_le timestamptz, tour_id uuid, item jsonb)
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
  select s.sortie_le, s.tour_id,
         pg_catalog.jsonb_build_object('at', s.sortie_le, 'removal_requested_at', s.a_retirer_le)
    from public.ia_phrase_sortie s
   where s.person_id = v_moi
     and (p_apres_sortie is null or (s.sortie_le, s.tour_id) > (p_apres_sortie, p_apres_tour))
   order by s.sortie_le, s.tour_id
   limit private.limite_d_export(p_limite);
end;
$$;

drop function public.mon_export_assistant_index();
create function public.mon_export_assistant_index()
returns table (assistant_fils bigint, assistant_faits bigint, assistant_usage bigint, assistant_retours bigint,
               assistant_phrases bigint)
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
         (select count(*) from public.ia_retour r where r.person_id = v_moi),
         (select count(*) from public.ia_phrase_sortie s where s.person_id = v_moi);
end;
$$;

comment on function public.mon_export_assistant_phrases(timestamptz, uuid, integer) is
  'Une page de ses phrases sorties vers le jeu privé, après (sortie_le, tour_id), sans texte. authenticated seul.';
comment on function public.mon_export_assistant_index() is
  'Le nombre d''éléments de chaque section de l''assistant de son export. authenticated seul.';

-- ── Les droits ──────────────────────────────────────────────────────────────
revoke all on function
  private.ia_verrouille_le_jeu_prive(), private.ia_sort_les_phrases(integer), private.ia_retire_les_phrases(),
  private.ia_retire_mon_accord(uuid, uuid), private.ia_phrase_gardee(uuid, uuid),
  public.mon_export_assistant_phrases(timestamptz, uuid, integer), public.mon_export_assistant_index()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function private.ia_retire_mon_accord(uuid, uuid) to popote_api;
grant execute on function public.mon_export_assistant_phrases(timestamptz, uuid, integer),
  public.mon_export_assistant_index() to authenticated;
