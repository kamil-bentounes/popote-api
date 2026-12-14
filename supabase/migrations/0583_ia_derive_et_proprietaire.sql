-- ═══════════════════════════════════════════════════════════════════════════
-- 0583 · LA DÉRIVE D'UN MODÈLE ET LE PROPRIÉTAIRE PRÉVENU (plan socle 0.5 IA, I17g)
--
-- `modele_derive` (le maillon) : sur les 20 derniers appels où le maillon demandé a rendu un verdict sur sa
-- sortie, 3 au moins (plus de 10 %) ont été écartés pour une sortie invalide, reprise comprise. Résolue quand il
-- n'en reste qu'une au plus (5 %) : l'écart entre les deux seuils garde une alerte d'osciller d'un appel à l'autre,
-- et de prévenir le propriétaire à chaque fois. Moins de 20 verdicts dans les 100 derniers appels du maillon : rien
-- n'est jugé (la lecture reste bornée quand il est en panne depuis longtemps, et un verdict ancien ne compte plus).
-- Le verdict se lit sur `ia_appel` : `motif` est le premier code qui a fait passer l'appel au maillon suivant, et
-- le maillon demandé est le premier essayé (`routeur.py`, `_skip`). `motif = 'sortie_invalide'` désigne donc la
-- sortie du maillon demandé ; servi par lui sans motif, il a répondu juste. Une panne, une limite ou une escalade
-- ne disent rien de sa sortie : hors de la fenêtre.
-- `private.ia_surveille(tâche, maillon)` remplace à terme `private.ia_surveille(tâche)` : la même surveillance,
-- plus la dérive du maillon demandé.
--
-- Le propriétaire est prévenu sur ses appareils quand s'ouvre une alerte qui lui demande d'agir, celles que le
-- journal écrit au niveau erreur ou critique (`ia/alertes.py`, `LEVELS`) : `ai_balance_low` pour le solde bas ou
-- nul, `ai_link_alert` pour une clé refusée, un modèle retiré ou qui dérive. Un déclencheur, pour que tous les
-- chemins qui ouvrent une alerte (l'API, la recharge) préviennent ; une notification par alerte ouverte (clé
-- `ia-alerte:<id>`), aucune quand elle se retrouve déjà ouverte. Aucun contenu : le type de push, sans prénom ni
-- maillon. Sans propriétaire désigné, rien.
--
-- Verrous : ceux de l'appelant (la ligne du solde, puis les alertes), puis les abonnements du propriétaire
-- (`for key share`, `private.met_en_file_push`). Ni foyer ni personne.
--
-- COMPATIBLE avec l'appli en ligne : elle appelle toujours `ia_surveille(text)`, inchangée, et n'ouvre aucune
-- alerte `modele_derive` ; les deux types de push lui sont inconnus, sa passe d'envoi les abandonne
-- (`push/passe.py`) : une alerte ouverte avant le code qui les connaît ne prévient personne. La contraction
-- (retirer `ia_surveille(text)`) attend une version où plus rien ne l'appelle.
--
-- Retour arrière (les alertes de dérive sont perdues ; l'API d'avant n'en lit aucune) :
--   drop trigger ia_alerte_previent_le_proprietaire on public.ia_alerte;
--   drop function private.tg_ia_alerte_previent_le_proprietaire(), private.ia_surveille(text, text),
--     private.ia_derive_evalue(text);
--   drop index public.ia_appel_maillon_demande;
--   delete from public.ia_alerte where type = 'modele_derive';
--   alter table public.ia_alerte drop constraint ia_alerte_type_check, drop constraint ia_alerte_objet_check;
--   les deux contraintes de 0563 (le type, l'objet), rajoutées telles quelles.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

alter table public.ia_alerte
  drop constraint ia_alerte_type_check,
  add constraint ia_alerte_type_check check (type in (
    'acces_refuse_gratuit', 'acces_refuse_payant', 'maillon_retire', 'modele_derive', 'solde_a_prevoir',
    'solde_bas', 'solde_nul', 'cout_hors_cible', 'cout_projete_hors_plafond', 'fort_au_dela_de_sa_part',
    'retours_eleves')),
  -- L'objet que chaque type porte, et lui seul : la clé de la déduplication est complète.
  drop constraint ia_alerte_objet_check,
  add constraint ia_alerte_objet_check check (case
    when type in ('acces_refuse_gratuit', 'acces_refuse_payant')
      then maillon is not null and maillon !~ '/' and tache is null and noeud is null
    when type in ('maillon_retire', 'modele_derive')
      then maillon is not null and maillon ~ '/' and tache is null and noeud is null
    when type = 'cout_hors_cible' then maillon is null and tache is not null and noeud is null
    when type = 'retours_eleves' then maillon is null and tache is null and noeud is not null
    else maillon is null and tache is null and noeud is null
  end);

-- Les 100 derniers appels d'un maillon demandé, à chaque appel au modèle.
create index ia_appel_maillon_demande on public.ia_appel (maillon_demande, cree_le desc) where tentatives > 0;

-- Vrai : l'alerte de dérive du maillon vient de s'ouvrir.
create function private.ia_derive_evalue(p_maillon text)
returns boolean language plpgsql volatile security definer set search_path = '' as $$
declare
  v_verdicts integer;
  v_invalides integer;
begin
  select pg_catalog.count(*), pg_catalog.count(*) filter (where d.motif = 'sortie_invalide')
    into v_verdicts, v_invalides
    from (select r.motif
            from (select a.motif, a.maillon_servi, a.cree_le from public.ia_appel a
                   where a.maillon_demande = p_maillon and a.tentatives > 0
                   order by a.cree_le desc limit 100) r
           where r.motif = 'sortie_invalide' or (r.motif is null and r.maillon_servi = p_maillon)
           order by r.cree_le desc limit 20) d;
  if v_verdicts < 20 then
    return false;
  end if;
  if v_invalides >= 3 then
    return private.ia_alerte_leve('modele_derive', p_maillon, null);
  end if;
  if v_invalides <= 1 then
    update public.ia_alerte set resolue_le = public.maintenant()
     where resolue_le is null and type = 'modele_derive' and maillon = p_maillon;
  end if;
  return false;
end $$;

create function private.ia_surveille(p_tache text, p_maillon text)
returns table (type text, maillon text, tache text)
language plpgsql volatile security definer set search_path = '' as $$
begin
  if p_maillon is null or p_maillon !~ '^[a-z_]{1,40}/@?[a-z0-9][a-z0-9./_-]{0,99}$' then
    raise exception 'maillon invalide' using errcode = 'invalid_parameter_value';
  end if;
  return query select * from private.ia_surveille(p_tache);
  if private.ia_derive_evalue(p_maillon) then
    return query select 'modele_derive'::text, p_maillon, null::text;
  end if;
end $$;

create function private.tg_ia_alerte_previent_le_proprietaire()
returns trigger language plpgsql security definer set search_path = '' as $$
begin
  perform private.met_en_file_push(
    case when new.type in ('solde_bas', 'solde_nul') then 'ai_balance_low' else 'ai_link_alert' end,
    p.person_id, 'ia-alerte:' || new.id::text, pg_catalog.now(), 86400)
    from private.proprietaire p;
  return null;
end $$;

create trigger ia_alerte_previent_le_proprietaire
  after insert on public.ia_alerte
  for each row
  when (new.type in ('solde_bas', 'solde_nul', 'acces_refuse_gratuit', 'acces_refuse_payant', 'maillon_retire',
                     'modele_derive'))
  execute function private.tg_ia_alerte_previent_le_proprietaire();

revoke all on function private.ia_derive_evalue(text), private.ia_surveille(text, text),
  private.tg_ia_alerte_previent_le_proprietaire()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function private.ia_surveille(text, text) to popote_api;
