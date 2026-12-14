-- ═══════════════════════════════════════════════════════════════════════════
-- 0563 · LES ALERTES DU RAPPORT DE LA SEMAINE (plan des évaluations de l'IA, § 5.2, I14c)
--
-- Le rapport du lundi (`ops/ia_rapport_hebdo.py`, compte administrateur de la base) lit la semaine finie et en
-- tire trois alertes, que l'API n'ouvre jamais :
--   - `cout_projete_hors_plafond` (sans objet) : le coût de la semaine, ramené à 30 jours, dépasse le plafond
--     global du mois, ou celui d'un foyer ;
--   - `fort_au_dela_de_sa_part` (sans objet) : le modèle fort a servi plus de 1,3 fois sa part visée des réponses ;
--   - `retours_eleves` (le nœud) : plus de 5 % des tours d'un nœud ont reçu un « Ce n'est pas ça ».
-- `ia_alerte` gagne donc un objet de plus, le nœud, et sa clé de déduplication avec lui. `private.ia_alerte_leve`
-- est récrite ici sur la nouvelle clé : la cible d'un `on conflict` se résout à l'exécution, et l'ancienne
-- n'aurait plus d'index unique à qui se rapporter.
-- `private.ia_alertes_de_la_semaine` ouvre celles qui tiennent, résout les autres, et rend celles qu'elle vient
-- d'ouvrir. Aucun rôle ne l'exécute.
--
-- Verrous : la table des alertes seule, ni foyer ni personne.
--
-- COMPATIBLE avec l'appli en ligne : la colonne est nulle pour tous les types qu'elle écrit ; `ia_alerte_leve`
-- garde sa signature, ses droits et son effet ; la fonction neuve, rien ne l'appelle encore.
--
-- Retour arrière (les alertes du rapport sont perdues ; l'API d'avant n'en lit aucune) :
--   drop function private.ia_alertes_de_la_semaine(boolean, boolean, text[]);
--   delete from public.ia_alerte
--    where type in ('cout_projete_hors_plafond', 'fort_au_dela_de_sa_part', 'retours_eleves');
--   drop index public.ia_alerte_ouverte;
--   create unique index ia_alerte_ouverte on public.ia_alerte (type, coalesce(maillon, ''), coalesce(tache, ''))
--     where resolue_le is null;
--   puis `private.ia_alerte_leve` de 0316 (create or replace), et :
--   alter table public.ia_alerte drop constraint ia_alerte_type_check, drop constraint ia_alerte_objet_check,
--     drop column noeud;
--   les deux contraintes de 0316 (le type, l'objet), rajoutées telles quelles.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

alter table public.ia_alerte
  add column noeud text check (noeud ~ '^[a-z][a-z0-9_]{0,62}$'),
  drop constraint ia_alerte_type_check,
  add constraint ia_alerte_type_check check (type in (
    'acces_refuse_gratuit', 'acces_refuse_payant', 'maillon_retire', 'solde_a_prevoir', 'solde_bas',
    'solde_nul', 'cout_hors_cible', 'cout_projete_hors_plafond', 'fort_au_dela_de_sa_part', 'retours_eleves')),
  -- L'objet que chaque type porte, et lui seul : la clé de la déduplication est complète.
  drop constraint ia_alerte_check1,
  add constraint ia_alerte_objet_check check (case
    when type in ('acces_refuse_gratuit', 'acces_refuse_payant')
      then maillon is not null and maillon !~ '/' and tache is null and noeud is null
    when type = 'maillon_retire' then maillon is not null and maillon ~ '/' and tache is null and noeud is null
    when type = 'cout_hors_cible' then maillon is null and tache is not null and noeud is null
    when type = 'retours_eleves' then maillon is null and tache is null and noeud is not null
    else maillon is null and tache is null and noeud is null
  end);

drop index public.ia_alerte_ouverte;
create unique index ia_alerte_ouverte
  on public.ia_alerte (type, coalesce(maillon, ''), coalesce(tache, ''), coalesce(noeud, ''))
  where resolue_le is null;

-- Vrai : l'alerte vient de s'ouvrir ; faux : elle l'était déjà.
create or replace function private.ia_alerte_leve(p_type text, p_maillon text, p_tache text)
returns boolean language plpgsql volatile security definer set search_path = '' as $$
begin
  insert into public.ia_alerte (type, maillon, tache, depuis)
  values (p_type, p_maillon, p_tache, public.maintenant())
  on conflict (type, coalesce(maillon, ''), coalesce(tache, ''), coalesce(noeud, '')) where resolue_le is null
  do nothing;
  return found;
end $$;

-- Les alertes que la semaine justifie : celles qui ne tiennent plus sont résolues, les autres ouvertes (une
-- alerte déjà ouverte le reste, avec son `depuis`). Rend celles qui viennent de s'ouvrir.
create function private.ia_alertes_de_la_semaine(p_cout boolean, p_fort boolean, p_noeuds text[])
returns table (ouverte text, objet text)
language plpgsql volatile security definer set search_path = '' as $$
begin
  if p_cout is null or p_fort is null or p_noeuds is null or pg_catalog.array_position(p_noeuds, null) is not null
  then
    raise exception 'alertes de la semaine invalides' using errcode = 'invalid_parameter_value';
  end if;
  update public.ia_alerte a set resolue_le = public.maintenant()
   where a.resolue_le is null
     and (a.type = 'cout_projete_hors_plafond' and not p_cout
          or a.type = 'fort_au_dela_de_sa_part' and not p_fort
          or a.type = 'retours_eleves' and a.noeud <> all (p_noeuds));
  return query
    insert into public.ia_alerte as a (type, noeud, depuis)
    select distinct j.type, j.noeud, public.maintenant()
      from (select 'cout_projete_hors_plafond', null::text where p_cout
            union all select 'fort_au_dela_de_sa_part', null where p_fort
            union all select 'retours_eleves', n.noeud from pg_catalog.unnest(p_noeuds) n(noeud)) j(type, noeud)
    on conflict (type, coalesce(maillon, ''), coalesce(tache, ''), coalesce(noeud, '')) where resolue_le is null
    do nothing
    returning a.type, a.noeud;
end $$;

revoke all on function private.ia_alertes_de_la_semaine(boolean, boolean, text[])
  from public, anon, authenticated, service_role, popote_api, popote_internal;
