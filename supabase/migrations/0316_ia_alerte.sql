-- ═══════════════════════════════════════════════════════════════════════════
-- 0316 · LES ALERTES DE L'ASSISTANT ET LES GESTES DU PROPRIÉTAIRE (plan socle 0.5 IA, I17g)
--
-- `ia_alerte` : une ligne par chose à régler, ouverte (`resolue_le` nul) tant qu'elle n'est pas réglée. Une seule
-- ligne ouverte par type et par objet (palier, maillon ou tâche) : un `403` répété à chaque appel n'en écrit qu'une,
-- et l'API ne journalise que celle qu'elle ouvre. Aucun contenu : un type, un palier ou un maillon, une tâche.
--   - `acces_refuse_gratuit`, `acces_refuse_payant` (le palier) : la clé est refusée, le palier est retiré ;
--   - `maillon_retire` (le maillon) : le modèle épinglé n'existe plus chez le fournisseur (`404`) ;
--   - `solde_a_prevoir` (3 $ ou moins), `solde_bas` (1 $ ou moins), `solde_nul` : le solde prépayé déclaré ; une
--     seule ouverte à la fois, celle du niveau atteint ;
--   - `cout_hors_cible` (la tâche) : les 20 derniers appels au modèle de la tâche coûtent en moyenne plus de 1,3 fois
--     leur coût visé ; résolue quand la moyenne revient sous le seuil.
-- `private.ia_surveille`, que l'API appelle après chaque appel au modèle, ouvre et résout celles du solde et du coût,
-- et rend celles qu'elle a ouvertes.
--
-- Les gestes du propriétaire (compte administrateur de la base, `ops/ia_recharge.py` et
-- `ops/ia_remet_le_maillon.py`) : `private.ia_recharge` déclare le solde et règle ses alertes,
-- `private.ia_remet_le_maillon` remet à `ok` un maillon retiré ou épuisé et résout ses alertes. Aucun rôle ne les
-- exécute.
--
-- Verrous : la ligne du solde (`for share`, puis `for update` à la recharge), puis les alertes. Aucune fonction qui
-- prend ces verrous ne touche au foyer ni à la personne.
--
-- COMPATIBLE avec l'appli en ligne : table, index et fonctions neufs, que rien n'appelle encore.
--
-- Retour arrière (les alertes ouvertes sont perdues ; l'API d'avant n'appelle rien d'ici) :
--   drop function private.ia_surveille(text), private.ia_alerte_leve(text, text, text),
--     private.ia_solde_evalue(), private.ia_cout_evalue(text), private.ia_recharge(bigint),
--     private.ia_remet_le_maillon(text);
--   drop index public.ia_appel_tache;
--   drop table public.ia_alerte;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

create table public.ia_alerte (
  id         uuid primary key default gen_random_uuid(),
  type       text not null check (type in ('acces_refuse_gratuit', 'acces_refuse_payant', 'maillon_retire',
                                           'solde_a_prevoir', 'solde_bas', 'solde_nul', 'cout_hors_cible')),
  -- Un palier (`groq`) ou un maillon (`groq/qwen/qwen3.8-27b`).
  maillon    text check (maillon ~ '^[a-z_]{1,40}(/@?[a-z0-9][a-z0-9./_-]{0,99})?$'),
  tache      text check (tache ~ '^[a-z][a-z0-9_]{0,62}$'),
  depuis     timestamptz not null,
  resolue_le timestamptz check (resolue_le >= depuis),
  -- L'objet que chaque type porte, et lui seul : la clé de la déduplication est complète.
  check (case
    when type in ('acces_refuse_gratuit', 'acces_refuse_payant')
      then maillon is not null and maillon !~ '/' and tache is null
    when type = 'maillon_retire' then maillon is not null and maillon ~ '/' and tache is null
    when type = 'cout_hors_cible' then maillon is null and tache is not null
    else maillon is null and tache is null
  end)
);
create unique index ia_alerte_ouverte on public.ia_alerte (type, coalesce(maillon, ''), coalesce(tache, ''))
  where resolue_le is null;

alter table public.ia_alerte enable row level security;
alter table public.ia_alerte force row level security;
revoke all on table public.ia_alerte from public, anon, authenticated, service_role, popote_api, popote_internal;

-- Les 20 derniers appels d'une tâche, à chaque appel au modèle.
create index ia_appel_tache on public.ia_appel (tache, cree_le desc) where tentatives > 0;

-- Vrai : l'alerte vient de s'ouvrir ; faux : elle l'était déjà.
create function private.ia_alerte_leve(p_type text, p_maillon text, p_tache text)
returns boolean language plpgsql volatile security definer set search_path = '' as $$
begin
  insert into public.ia_alerte (type, maillon, tache, depuis)
  values (p_type, p_maillon, p_tache, public.maintenant())
  on conflict (type, coalesce(maillon, ''), coalesce(tache, '')) where resolue_le is null do nothing;
  return found;
end $$;

-- Le niveau du solde déclaré : ouvre celle du niveau atteint, résout les autres. Le solde est lu `for share` : une
-- recharge attend que l'évaluation en cours soit écrite, puis évalue à son tour, et ne la trouve jamais rouverte.
create function private.ia_solde_evalue()
returns setof text language plpgsql volatile security definer set search_path = '' as $$
declare
  v_solde bigint;
  v_niveau text;
begin
  select (s.value ->> 'amount')::bigint into v_solde
    from public.instance_setting s where s.key = 'ia_solde_prepaye_microusd' for share;
  v_niveau := case when v_solde is null then null
                   when v_solde <= 0 then 'solde_nul'
                   when v_solde <= 1000000 then 'solde_bas'
                   when v_solde <= 3000000 then 'solde_a_prevoir' end;
  update public.ia_alerte set resolue_le = public.maintenant()
   where resolue_le is null and type in ('solde_a_prevoir', 'solde_bas', 'solde_nul')
     and type is distinct from v_niveau;
  if v_niveau is not null and private.ia_alerte_leve(v_niveau, null, null) then
    return next v_niveau;
  end if;
end $$;

-- Vrai : l'alerte de coût de la tâche vient de s'ouvrir. Moins de 20 appels au modèle : rien n'est jugé.
create function private.ia_cout_evalue(p_tache text)
returns boolean language plpgsql volatile security definer set search_path = '' as $$
declare
  v_appels integer;
  v_cout numeric;
  v_vise numeric;
begin
  select pg_catalog.count(*), pg_catalog.sum(d.cout_microusd), pg_catalog.sum(d.cout_vise_microusd)
    into v_appels, v_cout, v_vise
    from (select a.cout_microusd, a.cout_vise_microusd from public.ia_appel a
           where a.tache = p_tache and a.tentatives > 0
           order by a.cree_le desc limit 20) d;
  if v_appels < 20 then
    return false;
  end if;
  if v_cout * 10 > v_vise * 13 then
    return private.ia_alerte_leve('cout_hors_cible', null, p_tache);
  end if;
  update public.ia_alerte set resolue_le = public.maintenant()
   where resolue_le is null and type = 'cout_hors_cible' and tache = p_tache;
  return false;
end $$;

create function private.ia_surveille(p_tache text)
returns table (type text, maillon text, tache text)
language plpgsql volatile security definer set search_path = '' as $$
begin
  if p_tache is null or p_tache !~ '^[a-z][a-z0-9_]{0,62}$' then
    raise exception 'tâche invalide' using errcode = 'invalid_parameter_value';
  end if;
  return query select s.niveau, null::text, null::text from private.ia_solde_evalue() s(niveau);
  if private.ia_cout_evalue(p_tache) then
    return query select 'cout_hors_cible'::text, null::text, p_tache;
  end if;
end $$;

-- ── Les gestes du propriétaire ──────────────────────────────────────────────
-- Le solde déclaré remplace l'ancien (c'est ce que le fournisseur affiche après la recharge) ; le payant rouvre
-- avec lui, sans état de maillon à remettre : un `402` ne fait que mettre le solde à zéro.
create function private.ia_recharge(p_microusd bigint)
returns void language plpgsql volatile security definer set search_path = '' as $$
begin
  if p_microusd is null or p_microusd < 0 then
    raise exception 'solde invalide' using errcode = 'invalid_parameter_value';
  end if;
  update public.instance_setting set value = pg_catalog.jsonb_build_object('amount', p_microusd)
   where key = 'ia_solde_prepaye_microusd';
  if not found then
    raise exception 'ia_solde_prepaye_microusd absent' using errcode = 'no_data_found';
  end if;
  perform private.ia_solde_evalue();
end $$;

-- Vrai : le maillon était retiré ou épuisé, il est `ok`. Son alerte de retrait est résolue ; celle de la clé de son
-- palier aussi, quand plus aucun maillon du palier n'est retiré pour une clé refusée (un modèle disparu, retiré
-- pour lui-même, ne dit rien de la clé).
create function private.ia_remet_le_maillon(p_maillon text)
returns boolean language plpgsql volatile security definer set search_path = '' as $$
declare
  v_palier text := pg_catalog.split_part(p_maillon, '/', 1);
  v_remis boolean;
begin
  if p_maillon is null or p_maillon !~ '^[a-z_]{1,40}/@?[a-z0-9][a-z0-9./_-]{0,99}$' then
    raise exception 'maillon invalide' using errcode = 'invalid_parameter_value';
  end if;
  update public.ia_maillon_etat
     set etat = 'ok', jusqu_a = null, motif = null, depuis = public.maintenant()
   where maillon = p_maillon and etat in ('retire', 'epuise');
  v_remis := found;
  update public.ia_alerte set resolue_le = public.maintenant()
   where resolue_le is null and type = 'maillon_retire' and maillon = p_maillon;
  update public.ia_alerte set resolue_le = public.maintenant()
   where resolue_le is null and type in ('acces_refuse_gratuit', 'acces_refuse_payant') and maillon = v_palier
     and not exists (select from public.ia_maillon_etat e
                      where pg_catalog.split_part(e.maillon, '/', 1) = v_palier and e.etat = 'retire'
                        and e.motif = 'acces_refuse');
  return v_remis;
end $$;

revoke all on function private.ia_alerte_leve(text, text, text), private.ia_solde_evalue(),
  private.ia_cout_evalue(text), private.ia_surveille(text), private.ia_recharge(bigint),
  private.ia_remet_le_maillon(text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function private.ia_alerte_leve(text, text, text), private.ia_surveille(text) to popote_api;
