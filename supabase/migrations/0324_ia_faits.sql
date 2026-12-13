-- ═══════════════════════════════════════════════════════════════════════════
-- 0324 · LA MÉMOIRE LONGUE DE L'ASSISTANT : LES FAITS (plan socle 0.5 IA, I11a ; « 0172 » du plan)
--
-- Un fait est ce que la personne a validé d'une proposition de l'assistant (« N'aime pas : champignons »). Il n'est
-- jamais une phrase : une catégorie fermée et un objet tiré d'un référentiel (un aliment du catalogue, ou une valeur
-- d'une liste fermée). Le texte affiché est fabriqué par le serveur. Aucune catégorie ne
-- porte la santé, la religion ou un régime : une allergie ne se représente pas.
--
-- 1. `ia_fait` : deux portées, `moi` (la personne, `person_id`) et `foyer` (commun, sans auteur : il reste quand
--    l'un des deux part). Aucun sujet : un fait est sur soi ou commun, jamais sur l'autre membre. 60 faits au plus
--    par personne et 60 pour le foyer (déclencheur, une file par portée). `authenticated` lit ses faits `moi` et
--    ceux de son foyer ; personne n'écrit hors des fonctions ci-dessous.
-- 2. `private.ia_enregistre_le_fait(personne, foyer, bloc)` écrit le fait que porte la charge d'un bloc `fait`
--    (`{categorie, portee, objet: {food_id | valeur}, garde_sante}`, rien d'autre : aucune clé ne nomme un sujet).
--    Aucun rôle d'API ne l'exécute : seule la validation d'un bloc (`public.ia_valide_le_bloc`, I13b) l'appellera.
--    `n_aime_pas` et `evite_par_gout` exigent `garde_sante = false` dans la charge : le serveur l'y écrit après sa
--    garde de santé (I11d) ; absent ou vrai, rien n'est écrit.
-- 3. `private.ia_corrige_un_fait` (version attendue : `If-Match`) et `private.ia_supprime_un_fait`, pour les routes
--    de I11d (`popote_api`). Une correction change l'objet ou la portée, jamais la catégorie, et vaut « toujours
--    vrai » : elle repousse la revue.
-- 4. La revue à 12 mois : `revoir_le` est l'instant où l'écran demande « Toujours vrai ? » ; sans réponse 30 jours
--    plus tard, `private.ia_purge_les_faits()` (cron `ia-faits-revue`, 03:47 UTC) efface le fait.
-- 5. `public.ia_lit_contexte()` gagne les 10 faits les plus récents que la personne voit (`facts`, `facts_total`),
--    sans identifiant ni prénom. `private.efface_l_ia_de` efface les faits `moi` de la personne.
--
-- Ordre des verrous : le foyer et la personne (`for key share`), puis le bloc ou le fait, puis la file de la
-- portée (verrou consultatif de transaction, pris par le déclencheur du plafond).
--
-- COMPATIBLE avec l'appli en ligne : table et fonctions neuves ; `ia_lit_contexte` ne fait qu'ajouter deux clés,
-- que le code d'avant ignore ; `efface_l_ia_de` efface en plus une table que rien n'écrit encore.
--
-- RETOUR ARRIÈRE (exporter d'abord les faits : ce sont des données de la personne) :
--   select cron.unschedule('ia-faits-revue');   -- si pg_cron est là
--   rejouer `public.ia_lit_contexte` de 0320 et `private.efface_l_ia_de` de 0318 ;
--   drop function private.ia_purge_les_faits(), private.ia_supprime_un_fait(uuid, uuid, uuid),
--     private.ia_corrige_un_fait(uuid, uuid, uuid, integer, jsonb, text),
--     private.ia_enregistre_le_fait(uuid, uuid, uuid),
--     private.ia_tient_le_membre(uuid, uuid), private.ia_objet_du_fait(text, jsonb);
--   drop table public.ia_fait;
--   drop function private.ia_fait_plafond(), private.ia_fait_admis(text, uuid, text);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- Le référentiel des faits. Les listes de valeurs sont fermées ; en ajouter une est une migration.
create function private.ia_fait_admis(p_categorie text, p_food uuid, p_valeur text)
returns boolean language sql immutable parallel safe set search_path = '' as $$
  select case
    when p_categorie in ('aime', 'n_aime_pas', 'evite_par_gout') then p_food is not null and p_valeur is null
    else p_food is null and coalesce(case p_categorie
      when 'habitude_de_repas' then p_valeur in ('saute_le_petit_dejeuner', 'petit_dejeuner_sucre',
        'petit_dejeuner_sale', 'dejeuner_hors_de_la_maison', 'diner_leger', 'gouter')
      when 'materiel' then p_valeur in ('four', 'micro_ondes', 'plaques', 'robot_cuiseur', 'friteuse_sans_huile',
        'mixeur', 'cuiseur_vapeur', 'autocuiseur', 'barbecue')
      when 'rythme' then p_valeur in ('cuisine_chaque_soir', 'cuisine_le_week_end', 'cuisine_en_avance',
        'repas_rapides_en_semaine')
    end, false)
  end
$$;

create table public.ia_fait (
  id           uuid primary key default gen_random_uuid(),
  household_id uuid not null references public.household (id) on delete cascade,
  person_id    uuid references public.user_profile (id) on delete cascade,
  portee       text not null check (portee in ('moi', 'foyer')),
  categorie    text not null check (categorie in ('aime', 'n_aime_pas', 'evite_par_gout', 'habitude_de_repas',
                                                  'materiel', 'rythme')),
  food_id      uuid references public.food (id) on delete cascade,
  valeur       text,
  version      integer not null default 1 check (version >= 1),
  revoir_le    timestamptz not null,
  cree_le      timestamptz not null,
  modifie_le   timestamptz not null,
  constraint ia_fait_portee check ((portee = 'moi') = (person_id is not null)),
  constraint ia_fait_objet check (private.ia_fait_admis(categorie, food_id, valeur))
);
-- Un même fait n'existe qu'une fois par portée : le valider de nouveau rend celui qui existe.
create unique index ia_fait_unique on public.ia_fait (household_id, person_id, categorie, food_id, valeur)
  nulls not distinct;
create index ia_fait_personne on public.ia_fait (person_id) where person_id is not null;
create index ia_fait_revue on public.ia_fait (revoir_le);

alter table public.ia_fait enable row level security;
alter table public.ia_fait force row level security;
revoke all on table public.ia_fait from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select (id, household_id, person_id, portee, categorie, food_id, valeur, version, revoir_le, cree_le,
  modifie_le) on table public.ia_fait to authenticated;
create policy ia_fait_visible on public.ia_fait for select to authenticated
  using (household_id = (select public.current_household())
         and (person_id is null or person_id = (select auth.uid())));

-- Le plafond : 60 faits par portée. Le verrou consultatif fait une file par portée, sans quoi deux validations
-- simultanées compteraient chacune 59. Un fait qui existe déjà passe : l'écriture bute ensuite sur l'index unique
-- (`on conflict` rend l'existant), et revalider un fait n'est pas en ajouter un.
create function private.ia_fait_plafond()
returns trigger language plpgsql security definer set search_path = '' as $$
begin
  if tg_op = 'UPDATE' and new.person_id is not distinct from old.person_id then
    return new;
  end if;
  perform pg_catalog.pg_advisory_xact_lock(
    pg_catalog.hashtextextended('ia_fait:' || coalesce(new.person_id, new.household_id)::text, 0));
  if exists (select from public.ia_fait f
              where f.household_id = new.household_id and f.person_id is not distinct from new.person_id
                and f.categorie = new.categorie and f.food_id is not distinct from new.food_id
                and f.valeur is not distinct from new.valeur) then
    return new;
  end if;
  if (select count(*) from public.ia_fait f
       where f.household_id = new.household_id and f.person_id is not distinct from new.person_id) >= 60 then
    raise exception using errcode = '22023', message = 'ia_fait_plafond';
  end if;
  return new;
end $$;

create trigger ia_fait_plafond before insert or update of person_id on public.ia_fait
  for each row execute function private.ia_fait_plafond();

-- Le foyer, puis la personne qui en est membre (`for key share`), comme `private.ia_fil_du_membre`.
create function private.ia_tient_le_membre(p_foyer uuid, p_personne uuid)
returns void language plpgsql volatile security definer set search_path = '' as $$
begin
  perform from public.household where id = p_foyer for key share;
  perform from public.user_profile where id = p_personne and household_id = p_foyer for key share;
  if not found then
    raise exception 'la personne n''est pas du foyer' using errcode = 'invalid_parameter_value';
  end if;
end $$;

-- L'objet d'un fait lu d'un JSON (`food_id` ou `valeur`, rien d'autre), refusé hors du référentiel.
create function private.ia_objet_du_fait(p_categorie text, p_objet jsonb, out food_id uuid, out valeur text)
language plpgsql stable security definer set search_path = '' as $$
declare
  v_uuid constant text := '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$';
begin
  if pg_catalog.jsonb_typeof(p_objet) is distinct from 'object'
     or exists (select from pg_catalog.jsonb_object_keys(p_objet) k where k not in ('food_id', 'valeur'))
     or coalesce(pg_catalog.jsonb_typeof(p_objet -> 'food_id'), 'string') <> 'string'
     or coalesce(pg_catalog.jsonb_typeof(p_objet -> 'valeur'), 'string') <> 'string'
     or coalesce((p_objet ->> 'food_id') !~ v_uuid, false) then
    raise exception using errcode = '22023', message = 'ia_fait_hors_referentiel';
  end if;
  food_id := (p_objet ->> 'food_id')::uuid;
  valeur := p_objet ->> 'valeur';
  if not coalesce(private.ia_fait_admis(p_categorie, food_id, valeur), false)
     or (food_id is not null and not exists (select from public.food f where f.id = food_id)) then
    raise exception using errcode = '22023', message = 'ia_fait_hors_referentiel';
  end if;
end $$;

create function private.ia_enregistre_le_fait(p_personne uuid, p_foyer uuid, p_bloc uuid)
returns jsonb language plpgsql volatile security definer set search_path = '' as $$
declare
  v_maintenant timestamptz := public.maintenant();
  v_charge jsonb;
  v_categorie text;
  v_portee text;
  v_objet record;
  fait public.ia_fait;
begin
  perform private.ia_tient_le_membre(p_foyer, p_personne);
  select b.charge into v_charge
    from public.ia_bloc b join public.ia_fil f on f.id = b.fil_id
   where b.id = p_bloc and b.person_id = p_personne and b.genre = 'fait' and f.household_id = p_foyer
     for share of b;
  if v_charge is null then
    raise exception 'aucun bloc de fait de la personne' using errcode = 'invalid_parameter_value';
  end if;
  if pg_catalog.jsonb_typeof(v_charge) is distinct from 'object'
     or exists (select from pg_catalog.jsonb_object_keys(v_charge) k
                 where k not in ('categorie', 'portee', 'objet', 'garde_sante')) then
    raise exception using errcode = '22023', message = 'ia_fait_hors_referentiel';
  end if;
  v_categorie := v_charge ->> 'categorie';
  v_portee := v_charge ->> 'portee';
  if v_categorie is null or v_portee is null or v_portee not in ('moi', 'foyer') then
    raise exception using errcode = '22023', message = 'ia_fait_hors_referentiel';
  end if;
  if v_categorie in ('n_aime_pas', 'evite_par_gout') and v_charge -> 'garde_sante' is distinct from 'false'::jsonb then
    raise exception using errcode = '22023', message = 'ia_fait_sans_garde_sante';
  end if;
  select * into v_objet from private.ia_objet_du_fait(v_categorie, v_charge -> 'objet');

  insert into public.ia_fait (household_id, person_id, portee, categorie, food_id, valeur, revoir_le, cree_le,
                              modifie_le)
  values (p_foyer, case v_portee when 'moi' then p_personne end, v_portee, v_categorie, v_objet.food_id,
          v_objet.valeur, v_maintenant + interval '12 months', v_maintenant, v_maintenant)
  on conflict (household_id, person_id, categorie, food_id, valeur) do nothing
  returning * into fait;
  if fait.id is null then
    select * into fait from public.ia_fait f
     where f.household_id = p_foyer and f.person_id is not distinct from case v_portee when 'moi' then p_personne end
       and f.categorie = v_categorie and f.food_id is not distinct from v_objet.food_id
       and f.valeur is not distinct from v_objet.valeur;
  end if;
  return pg_catalog.to_jsonb(fait);
end $$;

-- Le fait que la personne voit : le sien, ou celui du foyer ; tenu (`for update`) après le foyer et la personne.
-- Issues : `corrige`, `fait_introuvable`, `version_requise` (428), `version_perimee` (412, avec le fait courant).
create function private.ia_corrige_un_fait(p_foyer uuid, p_personne uuid, p_fait uuid, p_version integer,
  p_objet jsonb, p_portee text)
returns table (issue text, fait jsonb) language plpgsql volatile security definer set search_path = '' as $$
declare
  v_maintenant timestamptz := public.maintenant();
  v_objet record;
  courant public.ia_fait;
begin
  perform private.ia_tient_le_membre(p_foyer, p_personne);
  select * into courant from public.ia_fait f
   where f.id = p_fait and f.household_id = p_foyer and (f.person_id is null or f.person_id = p_personne)
     for update;
  if courant.id is null then
    return query select 'fait_introuvable', null::jsonb;
    return;
  end if;
  if p_version is null then
    return query select 'version_requise', null::jsonb;
    return;
  end if;
  if courant.version <> p_version then
    return query select 'version_perimee', pg_catalog.to_jsonb(courant);
    return;
  end if;
  if p_portee is null or p_portee not in ('moi', 'foyer') then
    raise exception using errcode = '22023', message = 'ia_fait_hors_referentiel';
  end if;
  select * into v_objet from private.ia_objet_du_fait(courant.categorie, p_objet);
  update public.ia_fait f
     set person_id = case p_portee when 'moi' then p_personne end, portee = p_portee, food_id = v_objet.food_id,
         valeur = v_objet.valeur, version = f.version + 1,
         revoir_le = v_maintenant + interval '12 months', modifie_le = v_maintenant
   where f.id = p_fait
  returning * into courant;
  return query select 'corrige', pg_catalog.to_jsonb(courant);
end $$;

-- Rend vrai si le fait était visible de la personne et n'est plus.
create function private.ia_supprime_un_fait(p_foyer uuid, p_personne uuid, p_fait uuid)
returns boolean language plpgsql volatile security definer set search_path = '' as $$
begin
  perform private.ia_tient_le_membre(p_foyer, p_personne);
  delete from public.ia_fait f
   where f.id = p_fait and f.household_id = p_foyer and (f.person_id is null or f.person_id = p_personne);
  return found;
end $$;

-- Les faits restés sans réponse 30 jours après leur revue ; 200 au plus par passage, ce qui est libre seulement.
create function private.ia_purge_les_faits()
returns integer language plpgsql volatile security definer set search_path = '' as $$
declare
  v_nombre integer;
begin
  delete from public.ia_fait f
   where f.id in (select e.id from public.ia_fait e
                   where e.revoir_le + interval '30 days' <= public.maintenant()
                   order by e.revoir_le limit 200 for update skip locked);
  get diagnostics v_nombre = row_count;
  return v_nombre;
end $$;

create or replace function private.efface_l_ia_de(p_person uuid)
returns void language plpgsql volatile security definer set search_path = '' as $$
declare
  v_fils uuid[];
begin
  perform private.efface_ia_quota(p_person);
  perform private.efface_ia_appel(p_person);
  perform private.efface_ia_cache(p_person);
  delete from public.ia_fait where person_id = p_person;

  select coalesce(pg_catalog.array_agg(f.id), '{}') into v_fils
    from (select id from public.ia_fil where person_id = p_person order by id for update) f;
  insert into public.ia_effacement (fil_id, efface_le)
  select fil, public.maintenant() from pg_catalog.unnest(v_fils) fil
  on conflict (fil_id) do update set efface_le = excluded.efface_le;
  perform private.ia_efface_les_fils(v_fils);
end $$;

-- Les plats du frigo qui se mangent encore aujourd'hui ou demain (0320), et les 10 faits les plus récents que la
-- personne voit : un fait est une donnée, jamais une consigne ; il ne nomme personne (`scope` : `mine` ou
-- `household`).
create or replace function public.ia_lit_contexte()
returns jsonb
language sql stable security invoker set search_path = public, pg_temp as $$
  with plats as (
    select min(p.label) as label, count(*)::int as portions, p.state = 'decongelee' as taken_out,
           p.due_on - public.aujourdhui() as days_left
      from public.portion p
     where p.household_id = public.current_household() and p.location = 'frigo'
       and p.state in ('au_frais', 'decongelee')
       and p.due_on - public.aujourdhui() between 1 and 2
     group by p.dish_id, p.due_on, p.state
  ),
  faits as (
    select f.categorie, left(d.name, 80) as food, f.valeur,
           case when f.person_id is null then 'household' else 'mine' end as scope, f.modifie_le, f.id
      from public.ia_fait f
      left join public.food d on d.id = f.food_id
     where f.household_id = public.current_household() and (f.person_id is null or f.person_id = auth.uid())
  )
  select jsonb_build_object(
           'today', public.ia_lit_ma_journee(),
           'expiring', coalesce((select jsonb_agg(jsonb_build_object('dish', left(b.label, 80), 'portions', b.portions,
                                                                     'taken_out', b.taken_out, 'days_left', b.days_left)
                                                  order by b.days_left, b.portions desc, b.label)
                                   from (select * from plats order by days_left, portions desc, label limit 5) b),
                                '[]'::jsonb),
           'expiring_total', (select count(*)::int from plats),
           'facts', coalesce((select jsonb_agg(jsonb_build_object('category', r.categorie, 'food', r.food,
                                                                  'value', r.valeur, 'scope', r.scope)
                                               order by r.modifie_le desc, r.id)
                                from (select * from faits order by modifie_le desc, id limit 10) r),
                             '[]'::jsonb),
           'facts_total', (select count(*)::int from faits))
$$;

revoke all on function private.ia_fait_admis(text, uuid, text), private.ia_fait_plafond(),
  private.ia_tient_le_membre(uuid, uuid), private.ia_objet_du_fait(text, jsonb),
  private.ia_enregistre_le_fait(uuid, uuid, uuid), private.ia_corrige_un_fait(uuid, uuid, uuid, integer, jsonb, text),
  private.ia_supprime_un_fait(uuid, uuid, uuid), private.ia_purge_les_faits()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function private.ia_corrige_un_fait(uuid, uuid, uuid, integer, jsonb, text),
  private.ia_supprime_un_fait(uuid, uuid, uuid) to popote_api;

do $$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    begin
      execute $q$select cron.schedule('ia-faits-revue', '47 3 * * *', 'select private.ia_purge_les_faits()')$q$;
    exception when others then
      raise warning 'LA REVUE DES FAITS N''EST PAS PLANIFIÉE : % (job « ia-faits-revue »).', sqlerrm;
    end;
  else
    raise warning 'LA REVUE DES FAITS N''EST PAS PLANIFIÉE : pg_cron est absent. Active-le '
      '(Database > Extensions), puis : select cron.schedule(''ia-faits-revue'', ''47 3 * * *'', '
      '''select private.ia_purge_les_faits()'').';
  end if;
end $$;
