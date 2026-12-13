-- ═══════════════════════════════════════════════════════════════════════════
-- 0314 · LE CACHE DE RÉSULTATS DE L'ASSISTANT (plan socle 0.5 IA, I17c)
--
-- Une lecture déterministe (une recette par son lien ou son texte, une photo par son empreinte) déjà faite pour le
-- foyer se réutilise sans rappeler le modèle. La clé est l'empreinte SHA-256 que le routeur calcule (tâche, version
-- du prompt, empreinte du schéma, version de la table de correspondance, entrée normalisée) : ni image, ni page, ni
-- texte d'entrée n'entrent ici, seulement la clé et la lecture rendue.
--
-- Par foyer : la clé primaire le porte, chaque fonction vérifie que la personne en est, et aucun rôle n'a de droit
-- sur la table. Une lecture non validée vit 10 minutes (« Lire » pressé deux fois) ; validée par une personne
-- (`private.ia_cache_valide`), elle vit 30 jours et passe à son nom : l'effacement de cette personne
-- (`private.efface_ia_cache`, que le répartiteur `private.efface_l_ia_de` appellera, 0.4ter F3) ou la suppression de
-- son compte l'efface ; la suppression du foyer, au départ du dernier membre, efface les siennes (clés étrangères).
-- Une lecture validée ne garde pas le niveau du maillon qui l'a faite : un humain l'a vérifiée ; `mode` le dit au
-- journal. La validation porte l'empreinte de la lecture que la personne a vue (`empreinte`, calculée par l'API) :
-- une autre lecture gardée sous la même clé entre-temps (deux lectures simultanées, une relecture après
-- expiration) n'est pas validée à sa place.
--
-- Ordre des verrous, celui de `docs/securite.md` : le foyer, puis la personne (`for key share`), puis la ligne.
--
-- Aucun texte de personne ni de foyer hors de `resultat`, la lecture que le foyer a demandée.
--
-- COMPATIBLE avec l'appli en ligne : table et fonctions neuves, que rien n'appelle encore.
--
-- Retour arrière (les lectures gardées sont perdues : le modèle relit) :
--   select cron.unschedule('ia-cache-purge');   -- si pg_cron est là
--   drop function private.ia_cache_lit(uuid, uuid, text),
--     private.ia_cache_garde(uuid, uuid, text, text, text, text, jsonb, text, text),
--     private.ia_cache_valide(uuid, uuid, text, text),
--     private.efface_ia_cache(uuid), private.ia_cache_purge(), private.ia_cache_membre(uuid, uuid);
--   drop table public.ia_cache_resultat;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

create table public.ia_cache_resultat (
  household_id uuid not null references public.household (id) on delete cascade,
  cle          text not null check (cle ~ '^[0-9a-f]{64}$'),
  -- Qui a demandé la lecture, puis qui l'a validée.
  person_id    uuid not null references public.user_profile (id) on delete cascade,
  tache        text not null check (tache ~ '^[a-z][a-z0-9_]{0,62}$'),
  maillon      text not null check (maillon ~ '^[a-z_]{1,40}/@?[a-z0-9][a-z0-9./_-]{0,99}$'),
  mode         text not null check (mode in ('normal', 'reduced')),
  -- Une lecture structurée, bornée : une page ou une image n'y tient pas.
  resultat     jsonb not null check (pg_catalog.octet_length(resultat::text) <= 32768),
  -- L'empreinte SHA-256 du JSON canonique de `resultat` : ce que la validation désigne.
  empreinte    text not null check (empreinte ~ '^[0-9a-f]{64}$'),
  cree_le      timestamptz not null,
  valide_le    timestamptz,
  expire_le    timestamptz not null,
  primary key (household_id, cle)
);
create index ia_cache_resultat_personne on public.ia_cache_resultat (person_id);
create index ia_cache_resultat_expire_le on public.ia_cache_resultat (expire_le);

alter table public.ia_cache_resultat enable row level security;
alter table public.ia_cache_resultat force row level security;
revoke all on table public.ia_cache_resultat
  from public, anon, authenticated, service_role, popote_api, popote_internal;

-- Avant d'écrire : la personne est du foyer, et le foyer puis la personne sont tenus (`for key share`) jusqu'à la fin
-- de la transaction, comme `ia_reserve` (0310) : une suppression en cours est attendue.
create function private.ia_cache_membre(p_foyer uuid, p_personne uuid)
returns void language plpgsql volatile security definer set search_path = '' as $$
begin
  perform from public.household where id = p_foyer for key share;
  perform from public.user_profile where id = p_personne and household_id = p_foyer for key share;
  if not found then
    raise exception 'la personne n''est pas du foyer' using errcode = 'invalid_parameter_value';
  end if;
end $$;

create function private.ia_cache_lit(p_foyer uuid, p_personne uuid, p_cle text)
returns table (resultat jsonb, empreinte text, maillon text, mode text)
language plpgsql stable security definer set search_path = '' as $$
begin
  if not exists (select from public.user_profile where id = p_personne and household_id = p_foyer) then
    raise exception 'la personne n''est pas du foyer' using errcode = 'invalid_parameter_value';
  end if;
  return query
    select c.resultat, c.empreinte, c.maillon, c.mode from public.ia_cache_resultat c
     where c.household_id = p_foyer and c.cle = p_cle and c.expire_le > public.maintenant();
end $$;

-- Une lecture validée encore valable n'est pas remplacée : elle est celle qu'un humain a vérifiée. Sauf celle
-- d'empreinte `p_remplace`, que l'API a lue et trouvée hors de son schéma : elle ne servirait plus jamais.
create function private.ia_cache_garde(p_foyer uuid, p_personne uuid, p_cle text, p_tache text, p_maillon text,
                                       p_mode text, p_resultat jsonb, p_empreinte text, p_remplace text)
returns void language plpgsql volatile security definer set search_path = '' as $$
declare v_maintenant timestamptz := public.maintenant();
begin
  perform private.ia_cache_membre(p_foyer, p_personne);
  insert into public.ia_cache_resultat as c (household_id, cle, person_id, tache, maillon, mode, resultat,
                                             empreinte, cree_le, valide_le, expire_le)
  values (p_foyer, p_cle, p_personne, p_tache, p_maillon, p_mode, p_resultat, p_empreinte, v_maintenant, null,
          v_maintenant + interval '10 minutes')
  on conflict (household_id, cle) do update
    set person_id = excluded.person_id, tache = excluded.tache, maillon = excluded.maillon, mode = excluded.mode,
        resultat = excluded.resultat, empreinte = excluded.empreinte, cree_le = excluded.cree_le, valide_le = null,
        expire_le = excluded.expire_le
    where c.valide_le is null or c.expire_le <= v_maintenant or c.empreinte = p_remplace;
end $$;

-- Faux si la lecture a expiré, n'existe pas ou n'est plus celle d'empreinte `p_empreinte` : la personne a validé
-- une lecture que le cache n'a plus.
create function private.ia_cache_valide(p_foyer uuid, p_personne uuid, p_cle text, p_empreinte text)
returns boolean language plpgsql volatile security definer set search_path = '' as $$
declare v_maintenant timestamptz := public.maintenant();
begin
  perform private.ia_cache_membre(p_foyer, p_personne);
  update public.ia_cache_resultat
     set valide_le = v_maintenant, person_id = p_personne, expire_le = v_maintenant + interval '30 days'
   where household_id = p_foyer and cle = p_cle and empreinte = p_empreinte and expire_le > v_maintenant;
  return found;
end $$;

-- ── Le départ et la purge ───────────────────────────────────────────────────
create function private.efface_ia_cache(p_person uuid)
returns void language sql volatile security definer set search_path = '' as $$
  delete from public.ia_cache_resultat where person_id = p_person
$$;

create function private.ia_cache_purge()
returns void language sql volatile security definer set search_path = '' as $$
  delete from public.ia_cache_resultat where expire_le <= public.maintenant()
$$;

revoke all on function
  private.ia_cache_membre(uuid, uuid), private.ia_cache_lit(uuid, uuid, text),
  private.ia_cache_garde(uuid, uuid, text, text, text, text, jsonb, text, text),
  private.ia_cache_valide(uuid, uuid, text, text), private.efface_ia_cache(uuid), private.ia_cache_purge()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function
  private.ia_cache_lit(uuid, uuid, text),
  private.ia_cache_garde(uuid, uuid, text, text, text, text, jsonb, text, text),
  private.ia_cache_valide(uuid, uuid, text, text)
  to popote_api;

/* Planification gardée comme 0311 : sans `pg_cron`, la migration passe et un avertissement le dit. Une ligne expirée
   ne sert déjà plus ; la purge l'efface dans l'heure. */
do $$
begin
  if exists (select 1 from pg_extension where extname = 'pg_cron') then
    begin
      execute $q$select cron.schedule('ia-cache-purge', '23 * * * *', 'select private.ia_cache_purge()')$q$;
    exception when others then
      raise warning 'LA PURGE DU CACHE DE L''ASSISTANT N''EST PAS PLANIFIÉE : % (job « ia-cache-purge »).', sqlerrm;
    end;
  else
    raise warning 'LA PURGE DU CACHE DE L''ASSISTANT N''EST PAS PLANIFIÉE : pg_cron est absent. Active-le '
      '(Database > Extensions), puis : select cron.schedule(''ia-cache-purge'', ''23 * * * *'', '
      '''select private.ia_cache_purge()'').';
  end if;
end $$;
