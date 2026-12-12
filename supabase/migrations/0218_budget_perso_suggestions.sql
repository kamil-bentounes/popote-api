-- ═══════════════════════════════════════════════════════════════════════════
-- 0218 · « JE L'AJOUTE À TES CHARGES ? » ET « C'ÉTAIT POUR LE FOYER ? » (voie Cœur C15b, migration C-M11b ; spec Budget § 8.1, § 9 ;
-- décision D43)
--
-- Deux questions du perso sont des objets, pas des phrases (D43).
--
-- (1) Une opération perso « Pas prévu » (un débit) peut devenir une charge « à moi ». `public.budget_propose_une_charge_perso` écrit une
-- **suggestion** (`budget_personal_charge_suggestion`) : le code de l'enseigne reconnue et le thème de sa pastille, sinon rien (« À nommer »).
-- Le nom n'est jamais le libellé de la banque : la table ne le garde pas, l'API nomme par le catalogue. `public.budget_valide_une_suggestion`
-- écrit la charge par `public.budget_pose_une_charge` (une charge de la place du titulaire, un poste), retient la règle perso du libellé
-- (l'opération suivante du même libellé se range dessus) et valide l'opération sur elle, d'un bloc : une règle de trop annule tout.
-- `public.budget_ecarte_une_suggestion` (« Non, juste cette fois ») clôt la suggestion de cette opération seulement.
--
-- (2) « C'était pour le foyer ? » : `public.budget_repond_pour_le_foyer` répond pour un débit de son perso, qu'il porte la question ou non.
-- « Oui » n'écrit rien : il rend le brouillon du bloc d'avance (la charge du foyer que le libellé évoque, le montant, la date, la place du
-- titulaire). « Non » range l'opération sur une charge « à moi » que son classeur reconnaît, sinon « Pas prévu ». La validation du bloc passe
-- par `public.budget_note_une_avance(…, p_depuis_operation)`, qui note l'avance et range l'opération « pour le foyer » dans la même
-- transaction, sous le verrou du foyer : deux blocs sur une opération ne font qu'une avance (`already_for_household`). L'avance ne garde
-- aucune clé vers l'opération ni son libellé (D43, D44) : `origin = 'personal_account'` est une valeur. Son total ne dépasse pas l'opération.
-- « Pour le foyer » ne s'écrit que par ce chemin : l'étiquette reste hors de la liste fermée du perso (`private.budget_etiquettes_perso`).
--
-- Une suggestion suit son opération (clé étrangère `on delete cascade`) : débrancher ou partir l'efface, la charge posée reste (D44). Seul
-- son titulaire la lit (un code dit déjà « pharmacie »), la pose, la valide ou l'écarte (`compte_d_un_autre`).
--
-- Redéfinis : `public.budget_note_une_avance(uuid, uuid, date, jsonb, text)` (0212) délègue à la nouvelle signature, à réponse égale ;
-- `public.export_my_data()` gagne la clé `budget_personal_charge_suggestions` (les siennes seules).
--
-- DROITS : les quatre fonctions publiques neuves et les deux `budget_note_une_avance` à `authenticated` seul ; `private.*` à personne ; la
-- table en `select` à `authenticated`, sous une RLS au titulaire.
-- COMPATIBLE avec l'appli en ligne : une table et des fonctions neuves ; `budget_note_une_avance` à cinq arguments garde sa réponse.
-- RETOUR ARRIÈRE : `delete from private.budget_lecteur_inscrit` des quatre signatures ajoutées ; `drop function` des fonctions créées
-- ci-dessous, puis `create or replace` de `public.budget_note_une_avance(uuid, uuid, date, jsonb, text)` avec son corps de 0212 ; `drop table
-- public.budget_personal_charge_suggestion` ; `create or replace` de `public.export_my_data()` sans la clé ajoutée.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── La table ─────────────────────────────────────────────────────────────────────────────────────────────
create table public.budget_personal_charge_suggestion (
  -- L'identifiant du client : un rejeu retrouve la suggestion.
  id              uuid primary key,
  household_id    uuid not null references public.household (id) on delete cascade,
  owner_person_id uuid not null references public.user_profile (id) on delete cascade,
  -- Une suggestion par opération ; elle part avec elle (D44).
  operation_id    uuid not null unique references public.budget_operation (id) on delete cascade,
  theme           smallint check (theme between 1 and 7),
  suggested_code  text check (suggested_code ~ '^[a-z][a-z0-9_]{0,39}$'),
  state           text not null default 'open' check (state in ('open', 'validated', 'dismissed')),
  charge_id       uuid references public.budget_charge (id) on delete set null,
  created_at      timestamptz not null default now(),
  constraint budget_personal_charge_suggestion_code check ((theme is null) = (suggested_code is null)),
  constraint budget_personal_charge_suggestion_charge check (state = 'validated' or charge_id is null)
);
create index budget_personal_charge_suggestion_titulaire_idx
  on public.budget_personal_charge_suggestion (household_id, owner_person_id);
create index budget_personal_charge_suggestion_personne_idx on public.budget_personal_charge_suggestion (owner_person_id);
create index budget_personal_charge_suggestion_charge_idx on public.budget_personal_charge_suggestion (charge_id);

alter table public.budget_personal_charge_suggestion enable row level security;
alter table public.budget_personal_charge_suggestion force row level security;
create policy budget_personal_charge_suggestion_lecture on public.budget_personal_charge_suggestion for select to authenticated
  using (household_id = (select public.current_household()) and owner_person_id = (select auth.uid()));

revoke all on table public.budget_personal_charge_suggestion
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant select on table public.budget_personal_charge_suggestion to authenticated;

-- ── Le catalogue, côté base ──────────────────────────────────────────────────────────────────────────────
-- Le thème de la pastille d'une enseigne du dictionnaire (`catalogue.themes_de`) ; un test les rapproche.
create function private.budget_theme_de_pastille(p_code text) returns smallint
language sql immutable parallel safe set search_path = '' as $$
  select case
    when p_code in ('fuel', 'tolls_parking') then 3
    when p_code in ('groceries', 'restaurants', 'fast_food', 'bakery_coffee') then 4
    when p_code in ('pharmacy', 'doctor', 'hairdresser_beauty', 'shopping', 'outings') then 6
    when p_code in ('vet', 'pet_food') then 7
  end::smallint $$;

-- Le code de l'enseigne la plus précise du libellé (le plus de mots), seule à ce rang ; deux à égalité : on ne devine pas (0210).
create function private.budget_code_d_enseigne(p_label text) returns text
language sql stable parallel safe set search_path = '' as $$
  with trouves as (
    select e.code, max(cardinality(string_to_array(e.enseigne, ' '))) as n
      from private.budget_enseignes() e
     where private.budget_contient(private.budget_normalise(p_label), e.enseigne)
     group by e.code)
  select min(code) from trouves where n = (select max(n) from trouves) having count(*) = 1 $$;

-- ── Les classeurs d'une réponse ──────────────────────────────────────────────────────────────────────────
-- Ce que le foyer reconnaît dans le libellé : un poste ou une charge fixe à deux, par ses règles et ses charges (lus seulement).
create function private.budget_classe_pour_le_foyer(p_foyer uuid, p_label text, p_amount bigint) returns jsonb
language sql stable set search_path = '' as $$
  select private.budget_classe(p_label, p_amount,
    (select coalesce(jsonb_agg(jsonb_build_object('id', r.id, 'pattern', r.pattern, 'target_kind', r.target_kind, 'charge_id', r.charge_id,
                                                  'seat_id', r.seat_id)), '[]'::jsonb)
       from public.budget_label_rule r
      where r.household_id = p_foyer and r.owner_person_id is null and r.target_kind in ('post', 'fixed')),
    (select coalesce(jsonb_agg(jsonb_build_object('id', c.id, 'label', c.label, 'code', c.code, 'nature', c.nature,
                                                  'amount_cents', c.amount_cents)), '[]'::jsonb)
       from public.budget_charge c where c.household_id = p_foyer and c.scope = 'shared'),
    '[]'::jsonb) $$;

-- Ce que le classeur du titulaire reconnaît : ses règles et les charges de sa place.
create function private.budget_classe_pour_soi(p_foyer uuid, p_titulaire uuid, p_label text, p_amount bigint) returns jsonb
language sql stable set search_path = '' as $$
  select private.budget_classe(p_label, p_amount,
    (select coalesce(jsonb_agg(jsonb_build_object('id', r.id, 'pattern', r.pattern, 'target_kind', r.target_kind, 'charge_id', r.charge_id,
                                                  'seat_id', r.seat_id)), '[]'::jsonb)
       from public.budget_label_rule r where r.household_id = p_foyer and r.owner_person_id = p_titulaire),
    (select coalesce(jsonb_agg(jsonb_build_object('id', c.id, 'label', c.label, 'code', c.code, 'nature', c.nature,
                                                  'amount_cents', c.amount_cents)), '[]'::jsonb)
       from public.budget_charge c join public.budget_seat s on s.id = c.owner_seat_id
      where c.household_id = p_foyer and c.scope = 'seat' and s.person_id = p_titulaire),
    '[]'::jsonb) $$;

-- ── « Je l'ajoute à tes charges ? » ──────────────────────────────────────────────────────────────────────
-- Suggère une charge pour un débit « Pas prévu » de son perso. Rejouée (même clé, même opération) ou déjà suggérée pour cette opération :
-- la suggestion qui existe, `created` faux. Refus : `parametre_invalide`, `conflit_de_cle`, `introuvable`, `compte_d_un_autre`, `mois_clos`,
-- `hors_pas_prevu`.
create function public.budget_propose_une_charge_perso(p_id uuid, p_operation uuid) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_moi constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_suggestion public.budget_personal_charge_suggestion;
  v_op public.budget_operation;
  v_code text;
begin
  if v_moi is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_id is null or p_operation is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_suggestion from public.budget_personal_charge_suggestion where id = p_id;
  if found then
    if v_suggestion.household_id = v_foyer and v_suggestion.owner_person_id = v_moi and v_suggestion.operation_id = p_operation then
      return jsonb_build_object('status', 'ok', 'id', v_suggestion.id, 'created', false);
    end if;
    return jsonb_build_object('status', 'conflit_de_cle');
  end if;
  select * into v_op from public.budget_operation o
   where o.id = p_operation and o.household_id = v_foyer and o.scope = 'personal' and o.state <> 'history';
  if not found then
    return jsonb_build_object('status', 'introuvable');
  end if;
  if v_op.owner_person_id <> v_moi then
    return jsonb_build_object('status', 'compte_d_un_autre');
  end if;
  if v_op.state = 'validated' and v_op.counted_month <> public.budget_mois_courant() then
    return jsonb_build_object('status', 'mois_clos');
  end if;
  if v_op.amount_cents >= 0 or v_op.label_kind is distinct from 'unplanned' then
    return jsonb_build_object('status', 'hors_pas_prevu');
  end if;
  select * into v_suggestion from public.budget_personal_charge_suggestion where operation_id = p_operation;
  if found then
    return jsonb_build_object('status', 'ok', 'id', v_suggestion.id, 'created', false);
  end if;
  v_code := private.budget_code_d_enseigne(v_op.label);
  insert into public.budget_personal_charge_suggestion (id, household_id, owner_person_id, operation_id, theme, suggested_code)
  values (p_id, v_foyer, v_moi, p_operation, private.budget_theme_de_pastille(v_code), v_code);
  return jsonb_build_object('status', 'ok', 'id', p_id, 'created', true);
end $$;

-- Valide une suggestion : la charge « à moi » (un poste de sa place ; le code de l'enseigne s'il garde le thème de sa pastille), la règle
-- perso du libellé, l'opération validée sur la charge (sauf validée d'un mois passé, qui ne se corrige plus). Une charge du même nom est
-- reprise (`budget_pose_une_charge`) ; ses refus passent tels quels (`charge_existe` avec la charge). Rejouée : la même charge. Refus :
-- `parametre_invalide`, `suggestion_introuvable`, `compte_d_un_autre`, `suggestion_close`, `already_for_household`, `sans_place`,
-- `trop_de_regles`.
create function public.budget_valide_une_suggestion(p_id uuid, p_name text, p_amount_cents bigint, p_period text, p_theme smallint,
                                                    p_due_month smallint) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_moi constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_suggestion public.budget_personal_charge_suggestion;
  v_op public.budget_operation;
  v_place uuid;
  v_pose jsonb;
  v_charge uuid;
  v_nature text;
  v_motif text;
begin
  if v_moi is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_id is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_suggestion from public.budget_personal_charge_suggestion where id = p_id and household_id = v_foyer for update;
  if not found then
    return jsonb_build_object('status', 'suggestion_introuvable');
  end if;
  if v_suggestion.owner_person_id <> v_moi then
    return jsonb_build_object('status', 'compte_d_un_autre');
  end if;
  if v_suggestion.state = 'validated' then
    return coalesce((select jsonb_build_object('status', 'ok', 'charge', private.budget_charge_en_json(c))
                       from public.budget_charge c where c.id = v_suggestion.charge_id),
                    jsonb_build_object('status', 'suggestion_close'));
  end if;
  if v_suggestion.state = 'dismissed' then
    return jsonb_build_object('status', 'suggestion_close');
  end if;
  select * into v_op from public.budget_operation where id = v_suggestion.operation_id for update;
  if v_op.label_kind = 'for_household' then
    return jsonb_build_object('status', 'already_for_household');
  end if;
  v_place := private.budget_ma_place(v_foyer, v_moi);
  if v_place is null then
    return jsonb_build_object('status', 'sans_place');
  end if;

  begin
    v_pose := public.budget_pose_une_charge(gen_random_uuid(), 'seat', v_place, p_name,
                                            case when p_theme = v_suggestion.theme then v_suggestion.suggested_code end,
                                            p_theme, p_amount_cents, p_period, p_due_month, 'post');
    if v_pose ->> 'status' <> 'ok' then
      return v_pose - 'outcome';
    end if;
    v_charge := (v_pose -> 'charge' ->> 'id')::uuid;
    v_nature := v_pose -> 'charge' ->> 'nature';
    v_motif := private.budget_motif(v_op.label);
    if private.budget_motif_valide(v_motif) then
      perform private.budget_retient_une_regle_perso(v_foyer, v_moi, v_motif, v_nature, v_charge, 'correction');
    end if;
    if v_op.state <> 'validated' or v_op.counted_month = public.budget_mois_courant() then
      update public.budget_operation
         set label_kind = v_nature, charge_id = v_charge, estimated = false, rule_id = null, household_question = null,
             counted_month = date_trunc('month', op_date)::date, state = 'validated', validated_at = public.maintenant(),
             validated_by = v_moi, version = version + 1
       where id = v_op.id;
    end if;
    update public.budget_personal_charge_suggestion set state = 'validated', charge_id = v_charge where id = p_id;
  exception when check_violation then
    if sqlerrm <> 'trop_de_regles' then
      raise;
    end if;
    return jsonb_build_object('status', 'trop_de_regles');
  end;
  return jsonb_build_object('status', 'ok', 'charge', v_pose -> 'charge');
end $$;

-- « Non, juste cette fois » : la suggestion se clôt, l'opération reste « Pas prévu ». Rejouée : `ok`. Refus : `parametre_invalide`,
-- `suggestion_introuvable`, `compte_d_un_autre`, `suggestion_close` (déjà validée).
create function public.budget_ecarte_une_suggestion(p_id uuid) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_moi constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_suggestion public.budget_personal_charge_suggestion;
begin
  if v_moi is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_id is null then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_suggestion from public.budget_personal_charge_suggestion where id = p_id and household_id = v_foyer for update;
  if not found then
    return jsonb_build_object('status', 'suggestion_introuvable');
  end if;
  if v_suggestion.owner_person_id <> v_moi then
    return jsonb_build_object('status', 'compte_d_un_autre');
  end if;
  if v_suggestion.state = 'validated' then
    return jsonb_build_object('status', 'suggestion_close');
  end if;
  update public.budget_personal_charge_suggestion set state = 'dismissed' where id = p_id;
  return jsonb_build_object('status', 'ok');
end $$;

-- ── « C'était pour le foyer ? » ──────────────────────────────────────────────────────────────────────────
-- Répond pour un débit de son perso. `yes` n'écrit rien et rend `advance_draft` ; `no` range l'opération sur une charge « à moi » que son
-- classeur reconnaît, sinon « Pas prévu » (une validée le reste) et rend sa version. Refus : `parametre_invalide`, `introuvable`,
-- `compte_d_un_autre`, `etiquette_hors_liste` (un crédit), `already_for_household`, `mois_clos`, `sans_place`.
create function public.budget_repond_pour_le_foyer(p_operation uuid, p_answer text) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_moi constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_op public.budget_operation;
  v_place uuid;
  v_c jsonb;
  v_reconnue boolean;
begin
  if v_moi is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_operation is null or p_answer is null or p_answer not in ('yes', 'no') then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_op from public.budget_operation o
   where o.id = p_operation and o.household_id = v_foyer and o.scope = 'personal' and o.state <> 'history'
     for update;
  if not found then
    return jsonb_build_object('status', 'introuvable');
  end if;
  if v_op.owner_person_id <> v_moi then
    return jsonb_build_object('status', 'compte_d_un_autre');
  end if;
  if v_op.amount_cents >= 0 then
    return jsonb_build_object('status', 'etiquette_hors_liste');
  end if;
  if v_op.label_kind = 'for_household' then
    return jsonb_build_object('status', 'already_for_household');
  end if;
  if v_op.state = 'validated' and v_op.counted_month <> public.budget_mois_courant() then
    return jsonb_build_object('status', 'mois_clos');
  end if;

  if p_answer = 'yes' then
    v_place := private.budget_ma_place(v_foyer, v_moi);
    if v_place is null then
      return jsonb_build_object('status', 'sans_place');
    end if;
    v_c := private.budget_classe_pour_le_foyer(v_foyer, v_op.label, v_op.amount_cents);
    v_reconnue := v_c ->> 'kind' in ('post', 'fixed');
    return jsonb_build_object('status', 'ok', 'advance_draft', jsonb_build_object(
      'charge_id', case when v_reconnue then v_c ->> 'ref' end, 'kind', case when v_reconnue then v_c ->> 'kind' end,
      'amount_cents', -v_op.amount_cents, 'incurred_on', v_op.op_date, 'payer_seat_id', v_place));
  end if;

  v_c := private.budget_classe_pour_soi(v_foyer, v_moi, v_op.label, v_op.amount_cents);
  v_reconnue := v_c ->> 'kind' in ('post', 'fixed');
  update public.budget_operation
     set label_kind = case when v_reconnue then v_c ->> 'kind' else 'unplanned' end,
         charge_id = case when v_reconnue then (v_c ->> 'ref')::uuid end,
         estimated = false, rule_id = null, household_question = null,
         counted_month = date_trunc('month', op_date)::date,
         state = case when state = 'validated' then 'validated' else 'proposed' end,
         validated_at = case when state = 'validated' then public.maintenant() end,
         validated_by = case when state = 'validated' then v_moi end,
         version = version + 1
   where id = v_op.id
  returning * into v_op;
  return jsonb_build_object('status', 'ok', 'version', v_op.version);
end $$;

-- ── Noter une avance, depuis une opération ───────────────────────────────────────────────────────────────
-- Le corps de 0212, plus `p_depuis_operation` : un débit de son propre perso, pas encore « pour le foyer », payé par sa place, que le
-- total ne dépasse pas ; l'avance notée, l'opération est validée « pour le foyer » dans la même transaction. Refus de plus :
-- `operation_introuvable`, `compte_d_un_autre`, `etiquette_hors_liste` (un crédit), `already_for_household`, `mois_clos`, `payeur_invalide`,
-- `montant_au_dela`.
create function public.budget_note_une_avance(p_id uuid, p_seat uuid, p_incurred_on date, p_lines jsonb, p_mode text,
                                              p_depuis_operation uuid) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_moi constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_aujourdhui constant date := (v_now at time zone 'Europe/Paris')::date;
  v_avance public.budget_advance;
  v_place public.budget_seat;
  v_plan public.budget_plan;
  v_op public.budget_operation;
  v_mois date;
  v_rang smallint;
  v_le date;
begin
  if v_moi is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_id is null or p_seat is null or p_incurred_on is null or p_mode is null or p_mode not in ('deduct', 'reimburse')
     or not private.budget_lignes_valides(p_lines) then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_avance from public.budget_advance where id = p_id;
  if found then
    return case when v_avance.household_id = v_foyer then private.budget_avance_en_json(v_avance)
                else jsonb_build_object('status', 'introuvable') end;
  end if;
  select * into v_place from public.budget_seat where id = p_seat and household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'introuvable');
  end if;
  select * into v_plan from public.budget_plan where household_id = v_foyer;
  if not found or v_plan.state <> 'posed' or v_plan.transfers_from is null then
    return jsonb_build_object('status', 'budget_non_pose');
  end if;
  if v_place.person_id is null then
    return jsonb_build_object('status', 'place_sans_personne');
  end if;
  if p_depuis_operation is not null then
    select * into v_op from public.budget_operation o
     where o.id = p_depuis_operation and o.household_id = v_foyer and o.scope = 'personal' and o.state <> 'history'
       for update;
    if not found then
      return jsonb_build_object('status', 'operation_introuvable');
    end if;
    if v_op.owner_person_id <> v_moi then
      return jsonb_build_object('status', 'compte_d_un_autre');
    end if;
    if v_op.amount_cents >= 0 then
      return jsonb_build_object('status', 'etiquette_hors_liste');
    end if;
    if v_op.label_kind = 'for_household' then
      return jsonb_build_object('status', 'already_for_household');
    end if;
    if v_op.state = 'validated' and v_op.counted_month <> public.budget_mois_courant() then
      return jsonb_build_object('status', 'mois_clos');
    end if;
    if v_place.person_id <> v_moi then
      return jsonb_build_object('status', 'payeur_invalide');
    end if;
    if (select sum(x.amount_cents) from private.budget_lignes_d_avance(p_lines) as x) > -v_op.amount_cents then
      return jsonb_build_object('status', 'montant_au_dela');
    end if;
  end if;
  if p_incurred_on > v_aujourdhui or p_incurred_on < v_plan.tracking_from then
    return jsonb_build_object('status', 'date_invalide');
  end if;
  if exists (select 1 from private.budget_lignes_d_avance(p_lines) as x
              where not exists (select 1 from public.budget_charge c
                                 where c.id = x.charge_id and c.household_id = v_foyer and c.scope = 'shared' and c.nature = x.kind)) then
    return jsonb_build_object('status', 'charge_invalide');
  end if;
  v_mois := private.budget_mois_compte(v_foyer, p_incurred_on);
  select x.rang, o.op_date into v_rang, v_le
    from private.budget_lignes_d_avance(p_lines) as x join private.budget_ops_du_foyer(v_foyer) as o on o.charge_id = x.charge_id
   where x.kind = 'fixed' and o.label_kind = 'fixed' and o.state in ('validated', 'proposed') and o.counted_month = v_mois
   order by x.rang, o.op_date limit 1;
  if found then
    return jsonb_build_object('status', 'deja_passee', 'line', v_rang, 'op_date', v_le);
  end if;
  select x.rang into v_rang
    from private.budget_lignes_d_avance(p_lines) as x
   where x.kind = 'fixed' and exists (
           select 1 from public.budget_advance_line l join public.budget_advance a on a.id = l.advance_id
            where a.household_id = v_foyer and a.state <> 'cancelled' and a.counted_month = v_mois and l.kind = 'fixed'
              and l.charge_id = x.charge_id)
   order by x.rang limit 1;
  if found then
    return jsonb_build_object('status', 'deja_avancee', 'line', v_rang);
  end if;
  insert into public.budget_advance (id, household_id, payer_seat_id, incurred_on, counted_month, mode, deduct_month, state, origin,
                                     created_by, total_cents)
  select p_id, v_foyer, p_seat, p_incurred_on, v_mois, p_mode,
         case when p_mode = 'deduct' then (select v.month from private.budget_prochain_virement_de(
                                                                v_foyer, p_seat, greatest(v_mois, date_trunc('month', v_aujourdhui)::date)) as v) end,
         case when v_place.person_id = v_moi then 'confirmed' else 'pending_confirmation' end,
         case when p_depuis_operation is null then 'said' else 'personal_account' end, v_moi,
         (select sum(x.amount_cents) from private.budget_lignes_d_avance(p_lines) as x);
  insert into public.budget_advance_line (advance_id, position, kind, charge_id, label, amount_cents)
  select p_id, x.rang, x.kind, x.charge_id, c.label, x.amount_cents
    from private.budget_lignes_d_avance(p_lines) as x join public.budget_charge c on c.id = x.charge_id;
  if v_place.person_id = v_moi and p_mode = 'deduct' then
    perform private.budget_rattache_l_avance(p_id, v_now);
  end if;
  if p_depuis_operation is not null then
    update public.budget_operation
       set label_kind = 'for_household', charge_id = null, estimated = false, rule_id = null, household_question = null,
           counted_month = date_trunc('month', op_date)::date, state = 'validated', validated_at = v_now, validated_by = v_moi,
           version = version + 1
     where id = v_op.id;
  end if;
  select * into v_avance from public.budget_advance where id = p_id;
  return private.budget_avance_en_json(v_avance);
end $$;

-- La signature de 0212 : une avance dite, sans opération.
create or replace function public.budget_note_une_avance(p_id uuid, p_seat uuid, p_incurred_on date, p_lines jsonb, p_mode text)
returns jsonb
language sql security definer set search_path = '' as $$
  select public.budget_note_une_avance(p_id, p_seat, p_incurred_on, p_lines, p_mode, null::uuid) $$;

-- ── Le registre des lecteurs (0210) ─────────────────────────────────────────────────────────────────────
insert into private.budget_lecteur_inscrit (signature, perimetre, raison) values
  ('public.budget_propose_une_charge_perso(uuid, uuid)', 'personal', 'une suggestion pour une opération de son perso'),
  ('public.budget_valide_une_suggestion(uuid, text, bigint, text, smallint, smallint)', 'personal',
   'l''opération de la suggestion, validée sur la charge posée'),
  ('public.budget_repond_pour_le_foyer(uuid, text)', 'personal', '« C''était pour le foyer ? », sur une opération de son perso'),
  ('public.budget_note_une_avance(uuid, uuid, date, jsonb, text, uuid)', 'personal',
   'l''opération de son perso dont naît l''avance, rangée « pour le foyer »');

-- ── L'export de la personne : ses suggestions, jamais celles de l'autre ─────────────────────────────────
do $migration$
declare
  v_corps text := pg_get_functiondef('public.export_my_data()'::regprocedure);
  v_fin constant text := E'  )\n$function$';
  v_ajout constant text :=
    E'    ,\n    \'budget_personal_charge_suggestions\', (select coalesce(jsonb_agg(to_jsonb(s)), \'[]\'::jsonb)\n'
    || E'                            from public.budget_personal_charge_suggestion s, hh\n'
    || E'                            where s.household_id = hh.id and s.owner_person_id = auth.uid())\n';
begin
  if v_corps not like '%budget_personal_charge_suggestions%' then
    v_corps := replace(v_corps, v_fin, v_ajout || v_fin);
    if v_corps not like '%budget_personal_charge_suggestions%' then
      raise exception 'export_my_data : la fin de la définition n''a pas été reconnue';
    end if;
    execute v_corps;
  end if;
end $migration$;

-- ── Les droits ──────────────────────────────────────────────────────────────────────────────────────────
revoke all on function
  private.budget_theme_de_pastille(text),
  private.budget_code_d_enseigne(text),
  private.budget_classe_pour_le_foyer(uuid, text, bigint),
  private.budget_classe_pour_soi(uuid, uuid, text, bigint),
  public.budget_propose_une_charge_perso(uuid, uuid),
  public.budget_valide_une_suggestion(uuid, text, bigint, text, smallint, smallint),
  public.budget_ecarte_une_suggestion(uuid),
  public.budget_repond_pour_le_foyer(uuid, text),
  public.budget_note_une_avance(uuid, uuid, date, jsonb, text, uuid),
  public.budget_note_une_avance(uuid, uuid, date, jsonb, text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function
  public.budget_propose_une_charge_perso(uuid, uuid),
  public.budget_valide_une_suggestion(uuid, text, bigint, text, smallint, smallint),
  public.budget_ecarte_une_suggestion(uuid),
  public.budget_repond_pour_le_foyer(uuid, text),
  public.budget_note_une_avance(uuid, uuid, date, jsonb, text, uuid),
  public.budget_note_une_avance(uuid, uuid, date, jsonb, text)
  to authenticated;
