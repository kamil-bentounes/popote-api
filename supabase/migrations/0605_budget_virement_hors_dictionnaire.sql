-- ═══════════════════════════════════════════════════════════════════════════
-- 0605 · LE DICTIONNAIRE DES ENSEIGNES NE LIT PAS UN VIREMENT (Budget C6, D10, D31 ; finitions API, point 7)
--
-- Le dictionnaire public de commerçants lisait tout le libellé : « VIR SEPA EMIS VERS M SAM COURSES CARREFOUR », un
-- virement à un membre dont le motif nomme une enseigne, était rangé en Courses (estimé). Le motif d'un virement est écrit
-- par une personne, ce n'est pas un passage en caisse : un libellé qui porte le mot `vir`, `virt` ou `virement`
-- (`classement.MOTS_DE_VIREMENT`, ceux de `nettoyage._TRANSFER`) ne passe plus par le dictionnaire. Un virement suit les
-- règles des virements : une règle retenue, une charge fixe au centime (le loyer payé par virement), un virement attendu
-- (un crédit), sinon « À toi de dire ». Au perso, il n'est plus « Pas prévu » par une enseigne, ni « C'était pour le
-- foyer ? » par le dictionnaire ; la suggestion de charge (`budget_code_d_enseigne`) n'en tire plus de pastille.
-- `domain/budget/classement.py` dit la même chose (`tests/integration/test_budget_classement_sql.py`).
--
-- Redéfinies à signature égale : `private.budget_classe` (0210), `private.budget_classe_perso` (0216),
-- `private.budget_code_d_enseigne` (0218), chacune d'une condition de plus. Nouvelle : `private.budget_est_un_virement`.
--
-- DROITS : `private.*` à personne, rappelés ci-dessous pour chacune.
-- COMPATIBLE avec l'appli en ligne : mêmes signatures et mêmes réponses ; seules les opérations lues après coup changent
-- (une étiquette déjà posée n'est pas reprise).
-- RETOUR ARRIÈRE : `create or replace` des trois fonctions avec leur définition de 0210, 0216 et 0218, puis
-- `drop function private.budget_est_un_virement(text);`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Des mots normalisés (`budget_normalise`) sont-ils ceux d'un virement ? Un mot entier : « virgin » n'en est pas un.
create function private.budget_est_un_virement(p_mots text) returns boolean
language sql immutable parallel safe set search_path = '' as $$
  select string_to_array(p_mots, ' ') && array['vir', 'virt', 'virement'] $$;

create or replace function private.budget_classe(p_label text, p_amount bigint, p_regles jsonb, p_charges jsonb, p_virements jsonb) returns jsonb
language plpgsql immutable set search_path = '' as $$
declare
  v_mots constant text := private.budget_normalise(p_label);
  v_liste constant text[] := string_to_array(v_mots, ' ');
  v_debit constant boolean := p_amount < 0;
  v_places uuid[];
  v_regle record;
  v_ids uuid[];
begin
  if p_amount = 0 then
    return jsonb_build_object('kind', 'to_tell', 'ref', null, 'estimated', false, 'rule_id', null, 'question', null);
  end if;

  -- (1) Une règle retenue, dans le bon sens, vers une charge de sa nature ou une place connue : la plus longue, puis le plus grand identifiant.
  v_places := array(select (v ->> 'seat_id')::uuid from jsonb_array_elements(p_virements) v);
  select r.id, r.target_kind, coalesce(r.charge_id, r.seat_id) as ref into v_regle
    from jsonb_to_recordset(p_regles) as r (id uuid, pattern text, target_kind text, charge_id uuid, seat_id uuid)
   where private.budget_contient(v_mots, array_to_string(array_remove(regexp_split_to_array(r.pattern, '\s+'), ''), ' '))
     and case when r.target_kind = 'transfer' then not v_debit
              when r.target_kind in ('post', 'fixed', 'advance_refund') then v_debit
              else true end
     and case when r.target_kind in ('post', 'fixed') then exists (
                select 1 from jsonb_to_recordset(p_charges) as c (id uuid, nature text) where c.id = r.charge_id and c.nature = r.target_kind)
              when r.target_kind = 'transfer' then coalesce(r.seat_id = any (v_places), false)
              else true end
   order by char_length(r.pattern) desc, r.id::text collate "C" desc
   limit 1;
  if found then
    return jsonb_build_object('kind', v_regle.target_kind, 'ref', v_regle.ref, 'estimated', false, 'rule_id', v_regle.id, 'question', null);
  end if;

  if v_debit then
    -- (2) Une charge fixe au centime : celle qui partage le plus de mots utiles avec le libellé, seule à ce rang.
    v_ids := array(
      with communs as (
        select c.id, (select count(*) from unnest(private.budget_mots_utiles(c.label)) m where m = any (v_liste)) as n
          from jsonb_to_recordset(p_charges) as c (id uuid, label text, nature text, amount_cents bigint)
         where c.nature = 'fixed' and c.amount_cents = -p_amount)
      select id from communs where n > 0 and n = (select max(n) from communs));
    if cardinality(v_ids) = 1 then
      return jsonb_build_object('kind', 'fixed', 'ref', v_ids[1], 'estimated', false, 'rule_id', null, 'question', null);
    end if;
  else
    -- (3) Un virement attendu du même montant ; deux : le prénom de la place les départage, sinon la question.
    v_ids := array(select v.seat_id from jsonb_to_recordset(p_virements) as v (seat_id uuid, seat_name text, remaining_cents bigint)
                    where v.remaining_cents = p_amount);
    if cardinality(v_ids) = 1 then
      return jsonb_build_object('kind', 'transfer', 'ref', v_ids[1], 'estimated', false, 'rule_id', null, 'question', null);
    elsif cardinality(v_ids) >= 2 then
      v_ids := array(select v.seat_id from jsonb_to_recordset(p_virements) as v (seat_id uuid, seat_name text, remaining_cents bigint)
                      where v.remaining_cents = p_amount and private.budget_contient(v_mots, private.budget_normalise(v.seat_name)));
      if cardinality(v_ids) = 1 then
        return jsonb_build_object('kind', 'transfer', 'ref', v_ids[1], 'estimated', false, 'rule_id', null, 'question', null);
      end if;
      return jsonb_build_object('kind', 'to_tell', 'ref', null, 'estimated', false, 'rule_id', null, 'question', 'whose_transfer');
    end if;
  end if;

  if v_debit and not private.budget_est_un_virement(v_mots) then
    -- (4) Le dictionnaire, jamais pour un virement : le poste du foyer dont une enseigne du libellé a le plus de mots, seul à ce rang.
    -- Estimé.
    v_ids := array(
      with postes as (
        select distinct on (c.code) c.code, c.id
          from jsonb_to_recordset(p_charges) as c (id uuid, code text, nature text)
         where c.nature = 'post' and c.code <> ''
         order by c.code, c.id::text collate "C" desc
      ), trouves as (
        select p.id, max(cardinality(string_to_array(e.enseigne, ' '))) as n
          from postes p join private.budget_enseignes() e on e.code = p.code
         where private.budget_contient(v_mots, e.enseigne)
         group by p.id)
      select id from trouves where n = (select max(n) from trouves));
    if cardinality(v_ids) = 1 then
      return jsonb_build_object('kind', 'post', 'ref', v_ids[1], 'estimated', true, 'rule_id', null, 'question', null);
    end if;
  end if;

  return jsonb_build_object('kind', 'to_tell', 'ref', null, 'estimated', false, 'rule_id', null, 'question', null);
end $$;

create or replace function private.budget_classe_perso(p_label text, p_amount bigint, p_regles jsonb, p_charges jsonb, p_regles_foyer jsonb,
                                            p_charges_foyer jsonb) returns jsonb
language plpgsql immutable set search_path = '' as $$
declare
  v_propre constant jsonb := private.budget_classe(p_label, p_amount, p_regles, p_charges, '[]'::jsonb);
  v_mots text;
begin
  if v_propre ->> 'kind' <> 'to_tell' or p_amount >= 0 then
    return v_propre;
  end if;
  if private.budget_classe(p_label, p_amount,
       coalesce((select jsonb_agg(r) from jsonb_array_elements(p_regles_foyer) r where r ->> 'target_kind' in ('post', 'fixed')), '[]'::jsonb),
       p_charges_foyer, '[]'::jsonb) ->> 'kind' in ('post', 'fixed') then
    return jsonb_build_object('kind', 'to_tell', 'ref', null, 'estimated', false, 'rule_id', null, 'question', 'for_household');
  end if;
  v_mots := private.budget_normalise(p_label);
  if not private.budget_est_un_virement(v_mots)
     and exists (select 1 from private.budget_enseignes() e where private.budget_contient(v_mots, e.enseigne)) then
    return jsonb_build_object('kind', 'unplanned', 'ref', null, 'estimated', true, 'rule_id', null, 'question', null);
  end if;
  return v_propre;
end $$;

create or replace function private.budget_code_d_enseigne(p_label text) returns text
language sql stable parallel safe set search_path = '' as $$
  with trouves as (
    select e.code, max(cardinality(string_to_array(e.enseigne, ' '))) as n
      from private.budget_enseignes() e
     where private.budget_contient(private.budget_normalise(p_label), e.enseigne)
       and not private.budget_est_un_virement(private.budget_normalise(p_label))
     group by e.code)
  select min(code) from trouves where n = (select max(n) from trouves) having count(*) = 1 $$;

revoke all on function
  private.budget_est_un_virement(text),
  private.budget_classe(text, bigint, jsonb, jsonb, jsonb),
  private.budget_classe_perso(text, bigint, jsonb, jsonb, jsonb, jsonb),
  private.budget_code_d_enseigne(text)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
