-- ═══════════════════════════════════════════════════════════════════════════
-- 0444 · LE CLASSEMENT ASSISTÉ PAR UN MODÈLE (Budget cœur C6b ; spec Budget § 8 ; D10 ; AIPD banque § 4.2, Q1)
--
-- Fermé par défaut : rien n'appelle ces fonctions tant que `POPOTE_BUDGET_CLASSEMENT_PAR_MODELE` est faux (`security/classement_modele.py`).
--   `public.budget_a_classer_par_le_modele`       les opérations « À toi de dire » du joint (débits) dont le motif n'a ni règle du foyer
--                                                  ni question déjà posée, un exemplaire par motif, `p_limite` motifs au plus pour tous
--                                                  les foyers ; avec, par foyer, la liste fermée (postes et charges fixes communs), les
--                                                  prénoms à retirer et la personne dont l'accord a branché le joint.
--   `public.budget_range_les_reponses_du_modele`  les réponses d'un foyer, motif par motif : chaque opération du motif est marquée
--                                                  « demandée » (`model_asked_at`), et une charge retenue devient une règle `model` qui
--                                                  range ces opérations en estimation (`estimated`), version comprise. Une règle du foyer
--                                                  sur le même motif, posée pendant l'appel, l'emporte : le modèle n'écrase rien.
--   `private.budget_classe_les_operations`        le corps de 0216, plus : une opération rangée par une règle `model` reste estimée,
--                                                  pour les lectures à venir aussi (la personne confirme, comme pour le dictionnaire).
-- `budget_operation.model_asked_at` : un motif n'est demandé qu'une fois, même sans réponse retenue ; la colonne part avec l'opération
-- (effacement, purge), aucune table de plus à garder.
--
-- DROITS : les deux fonctions publiques à `service_role` seul ; `model_asked_at` n'est lisible par aucun rôle client (aucun `grant`
-- de colonne : `authenticated` lit `budget_operation` colonne par colonne depuis 0210).
-- COMPATIBLE avec l'appli en ligne : une colonne nulle de plus, deux fonctions qu'elle n'appelle pas ; le classement ne change que pour
-- une règle `model`, qu'aucun code n'écrit encore.
--
-- RETOUR ARRIÈRE : `create or replace` de `private.budget_classe_les_operations` avec son corps de 0216 (les lignes 343 à 395), puis
--   delete from private.budget_lecteur_inscrit where signature in ('public.budget_a_classer_par_le_modele(integer)',
--     'public.budget_range_les_reponses_du_modele(uuid, jsonb, timestamptz)');
--   drop function public.budget_a_classer_par_le_modele(integer), public.budget_range_les_reponses_du_modele(uuid, jsonb, timestamptz);
--   alter table public.budget_operation drop column model_asked_at;
-- Les règles `model` déjà écrites restent : la personne les voit et les retire dans « Ce que j'ai retenu ».
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

alter table public.budget_operation add column model_asked_at timestamptz;

-- ── Ce qui part au modèle ───────────────────────────────────────────────────────────────────────────────
-- Rend `[{household_id, person_id, names: [texte], choices: [{id, label}], labels: [{pattern, label}]}]`. Le libellé brut sort de la base
-- pour être nettoyé en Python (`domain/budget/nettoyage.py`) ; le motif sert à ranger la réponse. Les plus récents d'abord.
create function public.budget_a_classer_par_le_modele(p_limite integer) returns jsonb
language sql stable security definer set search_path = '' as $$
  with joints as (
    select distinct on (c.household_id) c.household_id, c.granted_by
      from public.budget_bank_connection c
     where c.account_use = 'joint' and c.state <> 'revoked' and c.granted_by is not null
       and exists (select 1 from public.budget_charge ch
                    where ch.household_id = c.household_id and ch.scope = 'shared' and ch.nature in ('post', 'fixed'))
     order by c.household_id, c.created_at desc, c.id
  ), a_dire as (
    select o.id, o.household_id, o.op_date, o.label, private.budget_motif(o.label) as motif
      from public.budget_operation o join joints j on j.household_id = o.household_id
     where o.scope = 'household' and o.state = 'to_tell' and o.label_kind is null and o.household_question is null
       and o.amount_cents < 0 and o.model_asked_at is null
  ), motifs as (
    select distinct on (a.household_id, a.motif) a.household_id, a.motif, a.label, a.op_date, a.id
      from a_dire a
     where private.budget_motif_valide(a.motif)
       and not exists (select 1 from public.budget_label_rule r
                        where r.household_id = a.household_id and r.owner_person_id is null and r.pattern = a.motif)
       and not exists (select 1 from public.budget_operation d
                        where d.household_id = a.household_id and d.scope = 'household' and d.model_asked_at is not null
                          and private.budget_motif(d.label) = a.motif)
     order by a.household_id, a.motif, a.op_date desc, a.id
  ), retenus as (
    select m.* from motifs m order by m.op_date desc, m.id limit greatest(coalesce(p_limite, 0), 0)
  )
  select coalesce(jsonb_agg(jsonb_build_object(
           'household_id', j.household_id,
           'person_id', j.granted_by,
           'names', (select coalesce(jsonb_agg(n.nom), '[]'::jsonb)
                       from (select s.display_name from public.budget_seat s where s.household_id = j.household_id
                             union
                             select u.display_name from public.budget_seat s join public.user_profile u on u.id = s.person_id
                              where s.household_id = j.household_id) as n (nom)
                      where n.nom is not null),
           'choices', (select jsonb_agg(jsonb_build_object('id', ch.id, 'label', ch.label) order by ch.nature, ch.label, ch.id)
                         from public.budget_charge ch
                        where ch.household_id = j.household_id and ch.scope = 'shared' and ch.nature in ('post', 'fixed')),
           'labels', (select jsonb_agg(jsonb_build_object('pattern', r.motif, 'label', r.label) order by r.op_date desc, r.id)
                        from retenus r where r.household_id = j.household_id))
           order by j.household_id), '[]'::jsonb)
    from joints j
   where exists (select 1 from retenus r where r.household_id = j.household_id) $$;

-- ── Ce qui en revient ───────────────────────────────────────────────────────────────────────────────────
-- `p_reponses` : `[{pattern, charge_id}]`, `charge_id` nul quand rien n'est retenu (`none`, réponse rejetée, libellé vide une fois
-- nettoyé). Rend `{status, classified}` : `classified`, les opérations rangées par une règle du modèle.
create function public.budget_range_les_reponses_du_modele(p_foyer uuid, p_reponses jsonb, p_now timestamptz) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_reponse record;
  v_ops uuid[];
  v_nature text;
  v_regle uuid;
  v_rangees integer := 0;
  v_n integer;
begin
  if p_foyer is null or p_now is null or jsonb_typeof(p_reponses) is distinct from 'array' then
    return jsonb_build_object('status', 'parametre_invalide');
  end if;
  perform public.verrou_du_foyer(p_foyer);
  for v_reponse in
    select distinct on (r.pattern) r.pattern, r.charge_id
      from jsonb_to_recordset(p_reponses) as r (pattern text, charge_id uuid)
     where private.budget_motif_valide(r.pattern)
     order by r.pattern, r.charge_id nulls last
  loop
    v_ops := array(
      select o.id from public.budget_operation o
       where o.household_id = p_foyer and o.scope = 'household' and o.state = 'to_tell' and o.label_kind is null
         and o.household_question is null and o.amount_cents < 0 and private.budget_motif(o.label) = v_reponse.pattern
       order by o.id
         for update);
    continue when cardinality(v_ops) = 0;
    update public.budget_operation set model_asked_at = p_now where id = any (v_ops);
    continue when v_reponse.charge_id is null;

    select ch.nature into v_nature from public.budget_charge ch
     where ch.id = v_reponse.charge_id and ch.household_id = p_foyer and ch.scope = 'shared' and ch.nature in ('post', 'fixed');
    continue when not found;
    -- Une règle du foyer sur ce motif (une correction faite pendant l'appel) a le dernier mot ; 500 règles au plus, comme 0216.
    continue when exists (select 1 from public.budget_label_rule r
                           where r.household_id = p_foyer and r.owner_person_id is null and r.pattern = v_reponse.pattern);
    continue when (select count(*) from public.budget_label_rule r where r.household_id = p_foyer and r.owner_person_id is null) >= 500;

    insert into public.budget_label_rule (household_id, pattern, target_kind, charge_id, source)
    values (p_foyer, v_reponse.pattern, v_nature, v_reponse.charge_id, 'model')
    returning id into v_regle;
    perform private.budget_classe_les_operations(p_foyer, v_ops);
    -- Une liste déjà montrée devient périmée : la validation compare les versions.
    update public.budget_operation set version = version + 1 where id = any (v_ops) and rule_id = v_regle;
    get diagnostics v_n = row_count;
    v_rangees := v_rangees + v_n;
  end loop;
  return jsonb_build_object('status', 'ok', 'classified', v_rangees);
end $$;

-- ── Le classement du joint (0216), une règle `model` en estimation ─────────────────────────────────────
create or replace function private.budget_classe_les_operations(p_foyer uuid, p_operations uuid[]) returns void
language plpgsql set search_path = '' as $$
declare
  v_regles jsonb;
  v_charges jsonb;
  v_op record;
  v_mois date;
  v_c jsonb;
  v_titulaire uuid;
begin
  if p_foyer is null or coalesce(cardinality(p_operations), 0) = 0 then
    return;
  end if;
  select coalesce(jsonb_agg(jsonb_build_object('id', r.id, 'pattern', r.pattern, 'target_kind', r.target_kind, 'charge_id', r.charge_id,
                                               'seat_id', r.seat_id)), '[]'::jsonb)
    into v_regles from public.budget_label_rule r where r.household_id = p_foyer and r.owner_person_id is null;
  select coalesce(jsonb_agg(jsonb_build_object('id', c.id, 'label', c.label, 'code', c.code, 'nature', c.nature,
                                               'amount_cents', c.amount_cents)), '[]'::jsonb)
    into v_charges from public.budget_charge c where c.household_id = p_foyer and c.scope = 'shared';

  for v_op in
    select o.id, o.label, o.amount_cents, o.op_date from public.budget_operation o
     where o.id = any (p_operations) and o.household_id = p_foyer and o.scope = 'household' and o.state = 'to_tell' and o.label_kind is null
     order by o.op_date, o.id
       for update
  loop
    v_mois := private.budget_mois_compte(p_foyer, v_op.op_date);
    -- Chaque place, avec le reste attendu de son virement du mois compté (0 sans virement) : une règle vers une place reste connue.
    v_c := private.budget_classe(v_op.label, v_op.amount_cents, v_regles, v_charges, (
      select coalesce(jsonb_agg(jsonb_build_object('seat_id', s.id, 'seat_name', private.budget_prenom_de_place(s.id),
                                                   'remaining_cents', coalesce(t.amount_cents - t.received_cents, 0)) order by s.slot), '[]'::jsonb)
        from public.budget_seat s
        left join public.budget_transfer t on t.seat_id = s.id and t.household_id = p_foyer and t.month = v_mois
       where s.household_id = p_foyer));
    update public.budget_operation
       set counted_month = v_mois,
           state = case when v_c ->> 'kind' = 'to_tell' then 'to_tell' else 'proposed' end,
           label_kind = nullif(v_c ->> 'kind', 'to_tell'),
           charge_id = case when v_c ->> 'kind' in ('post', 'fixed') then (v_c ->> 'ref')::uuid end,
           transfer_seat_id = case when v_c ->> 'kind' = 'transfer' then (v_c ->> 'ref')::uuid end,
           estimated = (v_c ->> 'estimated')::boolean
                       or exists (select 1 from public.budget_label_rule r where r.id = (v_c ->> 'rule_id')::uuid and r.source = 'model'),
           rule_id = (v_c ->> 'rule_id')::uuid,
           household_question = v_c ->> 'question'
     where id = v_op.id;
  end loop;

  for v_titulaire in
    select distinct o.owner_person_id from public.budget_operation o
     where o.id = any (p_operations) and o.household_id = p_foyer and o.scope = 'personal'
  loop
    perform private.budget_classe_le_perso(p_foyer, v_titulaire, p_operations);
  end loop;
end $$;

insert into private.budget_lecteur_inscrit (signature, perimetre, raison) values
  ('public.budget_a_classer_par_le_modele(integer)', 'household',
   'les opérations « À toi de dire » du joint, nettoyées avant de partir au modèle (C6b)'),
  ('public.budget_range_les_reponses_du_modele(uuid, jsonb, timestamptz)', 'household',
   'les opérations du joint d''un motif, rangées par la règle que le modèle a proposée (C6b)');

revoke all on function public.budget_a_classer_par_le_modele(integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_a_classer_par_le_modele(integer) to service_role;
revoke all on function public.budget_range_les_reponses_du_modele(uuid, jsonb, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_range_les_reponses_du_modele(uuid, jsonb, timestamptz) to service_role;
