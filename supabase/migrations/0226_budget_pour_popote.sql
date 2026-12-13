-- ═══════════════════════════════════════════════════════════════════════════
-- 0226 · POPOTE DANS LE BUDGET : SES LECTURES, SES ÉCRITURES DE BLOC (voie Cœur C12, migration C-M9 ; spec Budget § 15 B12 ; plan IA X2, X3 ;
-- D40, B-C4)
--
-- Les outils de Popote n'appellent que ces fonctions. Aucune ne prend un identifiant de personne ni de foyer : `auth.uid()` et
-- `public.current_household()` bornent tout ; sans foyer, `aucun_foyer`. Tout le budget du foyer se lit (B-C4, décision du 13/11), rien d'un
-- autre foyer. Elles rendent des données, jamais une phrase : un montant est un `Montant`, la couche de Popote ne le dit pas à voix haute.
--
-- Les lectures (`stable`, elles n'écrivent rien : `budget_lit_etat` n'ouvre pas le mois comme le fait `budget_etat`) :
--   `budget_lit_etat()` : B1, qui ne rend aucun libellé d'opération ; `budget_lit_postes(mois)` : les postes de B1 pour le mois courant, ceux
--   du point (`budget_lit_le_point`) pour un mois passé ; `budget_lit_virements()`, `budget_lit_avances()` : leurs champs de B1 ;
--   `budget_lit_charges()` : toutes les charges du foyer, « à moi » comprises, et la place de chacune ; `budget_lit_operations(mois, poste,
--   limite)` : les opérations du joint ; `budget_lit_perso(place, mois, limite)` : celles du perso d'une place du foyer, lues seulement ici,
--   jamais dans un agrégat (D40). Une opération y dit sa date, son montant, son libellé nettoyé et son étiquette (plus `id` et `version`, que
--   le bloc d'étiquette renvoie) : le libellé perd adresses, numéros, IBAN, montants, civilités et les noms des membres du foyer, et arrive à
--   Popote comme une donnée, que le plan IA délimite. Un seul nettoyage, ici : le classement par l'IA (C6b) le réutilisera.
--
-- Les écritures de bloc : un bloc validé deux fois n'agit qu'une fois. Sa clé est l'identifiant du bloc, retenu sur la ligne écrite
-- (`last_block_id`, comme `budget_charge`) sous le verrou du foyer ; un refus ne le retient pas. Gagnent une surcharge à `p_bloc` :
-- `budget_etiquette_une_operation` (le joint), `budget_corrige_une_operation_perso` (le titulaire seul), `budget_propose_un_reste`.
-- Prennent déjà la clé du bloc : `budget_note_une_depense(p_id, …)`, `budget_note_une_avance(p_id, …)`, `budget_pose_une_charge(p_id, …)`,
-- `budget_modifie_une_charge(p_bloc, …)` ; `budget_valide_une_suggestion(p_id, …)` se rejoue par la suggestion, que le bloc porte.
-- Aucun outil ne paie, n'annonce un virement, ne branche ni ne débranche une banque, ne valide à la place du titulaire.
--
-- DROITS : les fonctions `public.*` à `authenticated` seul ; `private.*` à personne ; `last_block_id` du joint lisible comme ses voisines.
-- COMPATIBLE avec l'appli en ligne : deux colonnes nulles, des fonctions neuves ; les surcharges à cinq et à quatre paramètres restent.
-- RETOUR ARRIÈRE : `drop function` des fonctions créées ici (les sept `public.budget_lit_*` sauf `budget_lit_le_point`, les trois surcharges
-- à `p_bloc`, `private.budget_libelle_pour_popote(uuid, text)`, `private.budget_operations_pour_popote(uuid, uuid, date, uuid, int)`) ;
-- `delete from private.budget_lecteur_inscrit` des cinq signatures inscrites ; `alter table public.budget_operation drop column
-- last_block_id` et `alter table public.budget_leftover drop column last_block_id`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.budget_operation add column last_block_id uuid;
alter table public.budget_leftover add column last_block_id uuid;
grant select (last_block_id) on table public.budget_operation to authenticated;

-- ── Le libellé nettoyé ──────────────────────────────────────────────────────────────────────────────────
-- Ce qui reste d'un libellé de banque une fois retiré ce qui désigne quelqu'un : une adresse, un IBAN, un montant (avant la normalisation,
-- qui couperait leurs signes), puis les dates, les numéros, une civilité et les deux mots qui la suivent (« M DUPONT JEAN »), et tout mot
-- d'un nom du foyer. Soixante caractères au mot près, comme le motif d'une règle.
create function private.budget_libelle_pour_popote(p_foyer uuid, p_libelle text) returns text
language sql stable set search_path = '' as $$
  with civilites (mot) as (
    values ('m'), ('mme'), ('mlle'), ('mr'), ('monsieur'), ('madame')
  ), noms as (
    select n.mot
      from (select u.display_name as nom from public.user_profile u where u.household_id = p_foyer
            union all
            select s.display_name from public.budget_seat s where s.household_id = p_foyer) d
     cross join lateral unnest(string_to_array(private.budget_normalise(d.nom), ' ')) as n (mot)
  ), mots as (
    select m.mot, m.rang, lag(m.mot, 1) over (order by m.rang) as avant, lag(m.mot, 2) over (order by m.rang) as avant_avant
      from unnest(string_to_array(private.budget_normalise(
             regexp_replace(regexp_replace(regexp_replace(regexp_replace(coalesce(p_libelle, ''),
               '\S+@\S+', ' ', 'g'),
               '(https?://|www\.)\S+', ' ', 'gi'),
               '\m[a-z]{2}[0-9]{2}(\s?[a-z0-9]{4}){3,}(\s?[a-z0-9]{1,3})?\M', ' ', 'gi'),
               '[0-9]+[.,][0-9]{1,2}', ' ', 'g')), ' ')) with ordinality as m (mot, rang)
  ), gardes as (
    select g.mot, g.rang, sum(char_length(g.mot) + 1) over (order by g.rang) - 1 as longueur
      from mots g
     where not exists (select 1 from civilites c where c.mot in (g.mot, g.avant, g.avant_avant))
       and not exists (select 1 from noms n where n.mot = g.mot)
  )
  select coalesce(string_agg(g.mot, ' ' order by g.rang), '') from gardes g where g.longueur <= 60
$$;

-- Les opérations du joint (`p_titulaire` nul) ou du perso de `p_titulaire`, telles qu'un outil les lit : celles que la liste « Opérations »
-- montre (ni l'historique, ni un crédit qui attend son virement), les plus récentes d'abord.
create function private.budget_operations_pour_popote(p_foyer uuid, p_titulaire uuid, p_month date, p_post uuid, p_limite int)
returns jsonb language sql stable set search_path = '' as $$
  select coalesce(jsonb_agg(jsonb_build_object(
           'id', o.id, 'version', o.version, 'date', o.op_date, 'amount', private.budget_montant(o.amount_cents),
           'label', private.budget_libelle_pour_popote(p_foyer, o.label), 'label_kind', o.label_kind, 'charge_id', o.charge_id)
         order by o.op_date desc, o.id desc), '[]'::jsonb)
    from (select l.* from (select j.* from private.budget_ops_du_foyer(p_foyer) j where p_titulaire is null
                           union all
                           select p.* from private.budget_ops_perso_de(p_foyer, p_titulaire) p where p_titulaire is not null) l
           where l.state in ('proposed', 'to_tell', 'validated') and not public.budget_attend_le_credit(l.link_state, l.op_date)
             and (p_month is null or l.counted_month = p_month) and (p_post is null or l.charge_id = p_post)
           order by l.op_date desc, l.id desc
           limit p_limite) o
$$;

-- ── Les lectures ────────────────────────────────────────────────────────────────────────────────────────
create function public.budget_lit_etat() returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_moi constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
begin
  if v_moi is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  return jsonb_build_object('status', 'ok') || private.budget_etat_calcule(v_moi, v_foyer, public.maintenant());
end $$;

create function public.budget_lit_postes(p_month date) returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_moi constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_courant constant date := public.budget_mois_courant();
  v_mois constant date := date_trunc('month', coalesce(p_month, v_courant))::date;
  v_point jsonb;
begin
  if v_moi is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if v_mois > v_courant then
    return jsonb_build_object('status', 'mois_a_venir');
  end if;
  if v_mois = v_courant then
    return jsonb_build_object('status', 'ok', 'month', to_char(v_mois, 'YYYY-MM'),
                              'posts', private.budget_etat_calcule(v_moi, v_foyer, public.maintenant()) -> 'posts');
  end if;
  v_point := public.budget_lit_le_point(v_mois);
  if v_point ->> 'status' <> 'ok' then
    return v_point;
  end if;
  return jsonb_build_object('status', 'ok', 'month', to_char(v_mois, 'YYYY-MM'), 'posts', (
    select coalesce(jsonb_agg(jsonb_build_object(
             'charge_id', p -> 'charge_id', 'label', p -> 'label', 'planned', p -> 'planned', 'spent', p -> 'spent',
             'over_by', case when (p -> 'gap' ->> 'amount_cents')::bigint > 0 then p -> 'gap' end) order by rang), '[]'::jsonb)
      from jsonb_array_elements(v_point -> 'posts') with ordinality as t (p, rang)));
end $$;

create function public.budget_lit_operations(p_month date, p_post uuid, p_limite int) returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_foyer constant uuid := public.current_household();
begin
  if auth.uid() is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_limite < 1 then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  return jsonb_build_object('status', 'ok', 'operations', private.budget_operations_pour_popote(
    v_foyer, null, date_trunc('month', p_month)::date, p_post, least(coalesce(p_limite, 50), 50)));
end $$;

create function public.budget_lit_virements() returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_moi constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_etat jsonb;
begin
  if v_moi is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  v_etat := private.budget_etat_calcule(v_moi, v_foyer, public.maintenant());
  return jsonb_build_object('status', 'ok', 'month', v_etat -> 'month', 'transfers', v_etat -> 'transfers',
                            'next_transfers', v_etat -> 'next_transfers', 'transfers_focus', v_etat -> 'transfers_focus');
end $$;

create function public.budget_lit_avances() returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_moi constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_etat jsonb;
begin
  if v_moi is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  v_etat := private.budget_etat_calcule(v_moi, v_foyer, public.maintenant());
  return jsonb_build_object('status', 'ok', 'month', v_etat -> 'month', 'advances', v_etat -> 'advances',
                            'to_confirm', v_etat -> 'pending_for_me' -> 'advances_to_confirm',
                            'double_payments', v_etat -> 'double_payments');
end $$;

create function public.budget_lit_charges() returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_moi constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
begin
  if v_moi is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  return jsonb_build_object('status', 'ok', 'charges', (
    select coalesce(jsonb_agg(private.budget_charge_en_json(c) || jsonb_build_object('owner', case when s.id is not null then
             jsonb_build_object('first_name', private.budget_prenom_de_place(s.id), 'is_me', coalesce(s.person_id = v_moi, false)) end)
           order by c.scope, s.slot, lower(c.label), c.id), '[]'::jsonb)
      from public.budget_charge c left join public.budget_seat s on s.id = c.owner_seat_id
     where c.household_id = v_foyer));
end $$;

create function public.budget_lit_perso(p_owner_seat uuid, p_month date, p_limite int) returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_moi constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_place public.budget_seat;
begin
  if v_moi is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  select * into v_place from public.budget_seat where id = p_owner_seat and household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'place_inconnue');
  end if;
  if p_limite < 1 then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  return jsonb_build_object('status', 'ok',
    'owner', jsonb_build_object('first_name', private.budget_prenom_de_place(v_place.id), 'is_me', coalesce(v_place.person_id = v_moi, false)),
    'operations', case when v_place.person_id is null then '[]'::jsonb else private.budget_operations_pour_popote(
      v_foyer, v_place.person_id, date_trunc('month', p_month)::date, null, least(coalesce(p_limite, 50), 50)) end);
end $$;

-- ── Les écritures de bloc ───────────────────────────────────────────────────────────────────────────────
-- Le verrou du foyer d'abord : deux validations du même bloc se suivent, la seconde trouve la clé posée par la première.
create function public.budget_etiquette_une_operation(p_bloc uuid, p_operation uuid, p_kind text, p_ref uuid, p_remember boolean,
                                                      p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_foyer constant uuid := public.current_household();
  v_version int;
  v_resultat jsonb;
begin
  if auth.uid() is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_bloc is null then
    return jsonb_build_object('status', 'bloc_manquant');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select o.version into v_version from public.budget_operation o
   where o.id = p_operation and o.household_id = v_foyer and o.scope = 'household' and o.last_block_id = p_bloc;
  if found then
    return jsonb_build_object('status', 'ok', 'version', v_version, 'replayed', true);
  end if;
  v_resultat := public.budget_etiquette_une_operation(p_operation, p_kind, p_ref, p_remember, p_version);
  if v_resultat ->> 'status' = 'ok' then
    update public.budget_operation set last_block_id = p_bloc where id = p_operation;
  end if;
  return v_resultat;
end $$;

-- Le rejeu ne vaut que pour le titulaire : l'autre reçoit le refus de la fonction qui range (`compte_d_un_autre`).
create function public.budget_corrige_une_operation_perso(p_bloc uuid, p_operation uuid, p_kind text, p_ref uuid, p_remember boolean,
                                                          p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_moi constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_version int;
  v_resultat jsonb;
begin
  if v_moi is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_bloc is null then
    return jsonb_build_object('status', 'bloc_manquant');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select o.version into v_version from public.budget_operation o
   where o.id = p_operation and o.household_id = v_foyer and o.scope = 'personal' and o.owner_person_id = v_moi
     and o.last_block_id = p_bloc;
  if found then
    return jsonb_build_object('status', 'ok', 'version', v_version, 'replayed', true);
  end if;
  v_resultat := public.budget_corrige_une_operation_perso(p_operation, p_kind, p_ref, p_remember, p_version);
  if v_resultat ->> 'status' = 'ok' then
    update public.budget_operation set last_block_id = p_bloc where id = p_operation;
  end if;
  return v_resultat;
end $$;

-- Rejoué après la réponse de l'autre, le bloc rend la proposition qu'il a ouverte, sans en ouvrir une autre.
create function public.budget_propose_un_reste(p_bloc uuid, p_leftover uuid, p_choice text, p_always boolean, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_foyer constant uuid := public.current_household();
  v_reste public.budget_leftover;
  v_resultat jsonb;
begin
  if auth.uid() is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_bloc is null then
    return jsonb_build_object('status', 'bloc_manquant');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_reste from public.budget_leftover where id = p_leftover and household_id = v_foyer and last_block_id = p_bloc;
  if found then
    return jsonb_build_object('status', 'ok', 'version', v_reste.version, 'proposal_id', v_reste.proposal_id, 'replayed', true);
  end if;
  v_resultat := public.budget_propose_un_reste(p_leftover, p_choice, p_always, p_version);
  if v_resultat ->> 'status' = 'ok' then
    update public.budget_leftover set last_block_id = p_bloc where id = p_leftover;
  end if;
  return v_resultat;
end $$;

-- ── Le registre des lecteurs d'opérations (D40) ─────────────────────────────────────────────────────────
insert into private.budget_lecteur_inscrit (signature, perimetre, raison) values
  ('private.budget_operations_pour_popote(uuid, uuid, date, uuid, integer)', 'all',
   'ce qu''un outil de Popote lit : le joint, ou le perso d''un titulaire'),
  ('public.budget_lit_operations(date, uuid, integer)', 'household', 'les opérations du joint, pour Popote'),
  ('public.budget_lit_perso(uuid, date, integer)', 'personal', 'les opérations d''un perso, pour Popote, jamais dans un agrégat'),
  ('public.budget_etiquette_une_operation(uuid, uuid, text, uuid, boolean, integer)', 'household', 'une étiquette du joint, par un bloc'),
  ('public.budget_corrige_une_operation_perso(uuid, uuid, text, uuid, boolean, integer)', 'personal',
   'une étiquette du perso, par un bloc du titulaire');

-- ── Les droits ──────────────────────────────────────────────────────────────────────────────────────────
revoke all on function
  private.budget_libelle_pour_popote(uuid, text),
  private.budget_operations_pour_popote(uuid, uuid, date, uuid, int),
  public.budget_lit_etat(),
  public.budget_lit_postes(date),
  public.budget_lit_operations(date, uuid, int),
  public.budget_lit_virements(),
  public.budget_lit_avances(),
  public.budget_lit_charges(),
  public.budget_lit_perso(uuid, date, int),
  public.budget_etiquette_une_operation(uuid, uuid, text, uuid, boolean, int),
  public.budget_corrige_une_operation_perso(uuid, uuid, text, uuid, boolean, int),
  public.budget_propose_un_reste(uuid, uuid, text, boolean, int)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function
  public.budget_lit_etat(),
  public.budget_lit_postes(date),
  public.budget_lit_operations(date, uuid, int),
  public.budget_lit_virements(),
  public.budget_lit_avances(),
  public.budget_lit_charges(),
  public.budget_lit_perso(uuid, date, int),
  public.budget_etiquette_une_operation(uuid, uuid, text, uuid, boolean, int),
  public.budget_corrige_une_operation_perso(uuid, uuid, text, uuid, boolean, int),
  public.budget_propose_un_reste(uuid, uuid, text, boolean, int)
  to authenticated;
