-- ═══════════════════════════════════════════════════════════════════════════
-- 0215 · LE POINT DU MOIS : DÉCIDER DU MANQUE, VALIDER (voie Cœur C9b, migration C-M7 ; spec Budget § 10 ; B10 ; D25, D26, D36, D46)
--
-- Un manque se décide (`public.budget_decide_le_manque`) : « Prendre sur le coussin » se décide seul, seulement si le coussin le couvre, et
-- ne change aucun virement ; « Verser plus » ouvre une proposition de genre `review` (une seule de genre `plan` ou `review` ouverte : 0166)
-- qui porte le manque et la part de chacun, à l'euro supérieur. L'autre l'accepte ou la refuse (`private.budget_reponse_du_point`) ;
-- acceptée, elle vise le premier virement pas encore préparé, et la préparation l'ajoute à ce virement (`private.budget_decision_du_point`) ;
-- tant qu'elle n'est pas acceptée, rien ne bouge. Refusée ou retirée avant la validation, la question revient. Changer de décision ferme la
-- proposition ouverte (retirée par son auteur, refusée par l'autre) ; une hausse acceptée ne change plus une fois son virement préparé.
--
-- Valider (`public.budget_valide_le_point`) se fait par l'un des deux, sans attendre l'accord sur la hausse : la décision se fige, jamais
-- les montants ; une décision prise sur d'autres chiffres se redemande (`decision_perimee`), sauf une hausse déjà préparée (l'argent est
-- demandé) ou un manque qui a disparu (la décision tombe) ; « Prendre sur le coussin » tire le coussin à ce moment-là, une fois. La date
-- des chiffres se fige avec. Décider ou valider ouvre le point que le calendrier n'a pas encore ouvert. Tout se fait sous le verrou du
-- foyer.
--
-- Crochets remplis : `private.budget_decision_du_point` (0163), `private.budget_reponse_du_point` (0166, le genre `review` ; les genres
-- du reste restent à C16). Redéfini à signature égale : `public.budget_retire_une_proposition` (0166), qui apprend le genre `review`.
--
-- DROITS : `public.budget_decide_le_manque` et `public.budget_valide_le_point` à `authenticated` seul ; `private.*` à personne ;
-- `public.budget_retire_une_proposition` garde les siens (0166), redits ici.
-- COMPATIBLE avec l'appli en ligne : des fonctions neuves ; les crochets et le retrait gardent leur signature.
-- RETOUR ARRIÈRE : `drop function public.budget_decide_le_manque(date, text, int), public.budget_valide_le_point(date, int),
-- private.budget_hausse_engagee(uuid), private.budget_leve_la_decision(uuid, uuid, timestamptz)` ; `create or replace` de
-- `private.budget_decision_du_point` (0163, `select 0::bigint`), de `private.budget_reponse_du_point` (0166, `genre_non_pris_en_charge`) et
-- de `public.budget_retire_une_proposition` (0166). Les tirages du coussin écrits ici restent : irréversibles, ils se corrigent en avant.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- ── La hausse dans le virement ──────────────────────────────────────────────────────────────────────────
-- Ce que les hausses acceptées ajoutent au virement de la place pour ce mois : seulement celle que le point retient encore.
create or replace function private.budget_decision_du_point(p_foyer uuid, p_place uuid, p_mois date) returns bigint
language sql stable set search_path = '' as $$
  select coalesce(sum((s ->> 'amount_cents')::bigint), 0)::bigint
    from public.budget_review r
    join public.budget_proposal p on p.id = r.proposal_id
   cross join jsonb_array_elements(p.changes) as c
   cross join jsonb_array_elements(c -> 'shares') as s
   where r.household_id = p_foyer and r.decision = 'pay_more' and p.state = 'accepted' and p.effective_month = p_mois
     and c ->> 'type' = 'shortfall' and (s ->> 'seat_id')::uuid = p_place $$;

-- Une hausse acceptée dont le virement visé est préparé : l'argent est demandé, elle ne change plus (D46).
create function private.budget_hausse_engagee(p_proposition uuid) returns boolean
language sql stable set search_path = '' as $$
  select exists (select 1 from public.budget_proposal p
                   join public.budget_month m on m.household_id = p.household_id and m.month = p.effective_month
                  where p.id = p_proposition and p.state = 'accepted' and m.prepared_at is not null) $$;

-- ── Aides ───────────────────────────────────────────────────────────────────────────────────────────────
-- La décision du point tombe : une hausse encore ouverte se ferme (retirée par son auteur, refusée par l'autre), la question revient.
create function private.budget_leve_la_decision(p_revue uuid, p_place uuid, p_now timestamptz) returns void
language plpgsql set search_path = '' as $$
declare
  v_revue public.budget_review;
begin
  select * into v_revue from public.budget_review where id = p_revue;
  update public.budget_proposal
     set state = case when author_seat_id = p_place then 'withdrawn' else 'refused' end, answered_at = p_now,
         answered_by_seat_id = p_place, effective_month = private.budget_mois_d_effet(household_id)
   where id = v_revue.proposal_id and state = 'open';
  update public.budget_review
     set decision = null, decision_cents = null, decided_by_seat_id = null, proposal_id = null, version = version + 1
   where id = p_revue;
end $$;

-- ── Décider du manque ───────────────────────────────────────────────────────────────────────────────────
-- `cover_from_cushion` ou `pay_more`, sur le point lu à `p_version`. Le même choix sur les mêmes chiffres ne change rien (un rejeu).
create function public.budget_decide_le_manque(p_month date, p_choice text, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_foyer constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_point jsonb;
  v_place uuid;
  v_revue public.budget_review;
  v_manque bigint;
  v_id uuid;
begin
  if auth.uid() is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  if p_choice is null or p_choice not in ('cover_from_cushion', 'pay_more') then
    return jsonb_build_object('status', 'choix_invalide');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  v_point := public.budget_lit_le_point(p_month);
  if v_point ->> 'status' <> 'ok' then
    return jsonb_build_object('status', v_point ->> 'status');
  end if;
  if not exists (select 1 from public.budget_review where household_id = v_foyer and month = p_month) then
    perform private.budget_ouvre_le_point(v_foyer, p_month, v_now);
    -- La clôture du mois vient de remplir le coussin : les choix se relisent.
    v_point := public.budget_lit_le_point(p_month);
  end if;
  v_place := private.budget_ma_place(v_foyer, auth.uid());
  select * into v_revue from public.budget_review where household_id = v_foyer and month = p_month;
  v_manque := (v_point -> 'shortfall' ->> 'amount_cents')::bigint;
  if v_revue.decision = p_choice and v_revue.decision_cents = v_manque then
    return jsonb_build_object('status', 'ok', 'version', v_revue.version, 'proposal_id', v_revue.proposal_id);
  end if;
  if v_revue.validated_at is not null then
    return jsonb_build_object('status', 'point_valide');
  end if;
  if p_version is null or p_version <> v_revue.version then
    return jsonb_build_object('status', 'point_perime', 'version', v_revue.version);
  end if;
  if v_manque = 0 then
    return jsonb_build_object('status', 'pas_de_manque');
  end if;
  if private.budget_hausse_engagee(v_revue.proposal_id) then
    return jsonb_build_object('status', 'decision_engagee');
  end if;
  if p_choice = 'cover_from_cushion' and not (v_point -> 'choices' ->> 'cover_from_cushion')::boolean then
    return jsonb_build_object('status', 'coussin_insuffisant');
  end if;
  if p_choice = 'pay_more' then
    if (select state from public.budget_plan where household_id = v_foyer) <> 'posed' then
      return jsonb_build_object('status', 'plan_non_pose');
    end if;
    if exists (select 1 from public.budget_proposal where household_id = v_foyer and state = 'open' and kind in ('plan', 'review')
                  and id is distinct from v_revue.proposal_id) then
      return jsonb_build_object('status', 'proposition_en_cours');
    end if;
    if jsonb_typeof(v_point -> 'choices' -> 'pay_more') is distinct from 'object' then
      return jsonb_build_object('status', 'manque_hors_bornes');
    end if;
  end if;

  if v_revue.decision is not null then
    perform private.budget_leve_la_decision(v_revue.id, v_place, v_now);
  end if;
  if p_choice = 'pay_more' then
    insert into public.budget_proposal (household_id, kind, author_seat_id, base_version, changes)
    values (v_foyer, 'review', v_place, (select version from public.budget_plan_baseline where household_id = v_foyer),
            jsonb_build_array(jsonb_build_object(
              'type', 'shortfall', 'month', to_char(p_month, 'YYYY-MM'), 'amount_cents', v_manque,
              'shares', (select jsonb_agg(jsonb_build_object('seat_id', s ->> 'seat_id',
                                                             'amount_cents', (s -> 'amount' ->> 'amount_cents')::bigint) order by rang)
                           from jsonb_array_elements(v_point -> 'choices' -> 'pay_more' -> 'shares') with ordinality as t (s, rang)))))
    returning id into v_id;
  end if;
  update public.budget_review
     set decision = p_choice, decision_cents = v_manque, decided_by_seat_id = v_place, proposal_id = v_id,
         version = v_revue.version + 1
   where id = v_revue.id
  returning * into v_revue;
  return jsonb_build_object('status', 'ok', 'version', v_revue.version, 'proposal_id', v_revue.proposal_id);
end $$;

-- ── Valider ─────────────────────────────────────────────────────────────────────────────────────────────
-- Le point lu à `p_version` est validé ; rejouée sur un point validé, elle ne change rien.
create function public.budget_valide_le_point(p_month date, p_version int) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_foyer constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_point jsonb;
  v_place uuid;
  v_revue public.budget_review;
  v_manque bigint;
  v_joint record;
begin
  if auth.uid() is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  v_point := public.budget_lit_le_point(p_month);
  if v_point ->> 'status' <> 'ok' then
    return jsonb_build_object('status', v_point ->> 'status');
  end if;
  if not exists (select 1 from public.budget_review where household_id = v_foyer and month = p_month) then
    perform private.budget_ouvre_le_point(v_foyer, p_month, v_now);
    v_point := public.budget_lit_le_point(p_month);
  end if;
  v_place := private.budget_ma_place(v_foyer, auth.uid());
  select * into v_revue from public.budget_review where household_id = v_foyer and month = p_month;
  if v_revue.validated_at is not null then
    return jsonb_build_object('status', 'ok', 'replayed', true);
  end if;
  if p_version is null or p_version <> v_revue.version then
    return jsonb_build_object('status', 'point_perime', 'version', v_revue.version);
  end if;
  v_manque := (v_point -> 'shortfall' ->> 'amount_cents')::bigint;
  if v_revue.decision is not null and v_revue.decision_cents <> v_manque and not private.budget_hausse_engagee(v_revue.proposal_id) then
    if v_manque > 0 then
      return jsonb_build_object('status', 'decision_perimee');
    end if;
    perform private.budget_leve_la_decision(v_revue.id, v_place, v_now);
    select * into v_revue from public.budget_review where id = v_revue.id;
  end if;
  if v_revue.decision = 'cover_from_cushion' then
    if (v_point -> 'cushion' ->> 'amount_cents')::bigint < v_manque then
      return jsonb_build_object('status', 'coussin_insuffisant');
    end if;
    insert into public.budget_cushion (household_id, month, kind, delta_cents, ref) values (v_foyer, p_month, 'drawn', -v_manque, v_revue.id);
  end if;
  select * into v_joint from private.budget_le_joint(v_foyer, v_now);
  update public.budget_review
     set validated_at = v_now, validated_by_seat_id = v_place, figures_read_at = case when v_joint.branche then v_joint.lu_le end,
         version = v_revue.version + 1
   where id = v_revue.id;
  return jsonb_build_object('status', 'ok', 'replayed', false);
end $$;

-- ── Répondre à une hausse, la retirer ───────────────────────────────────────────────────────────────────
-- La réponse de l'autre à « Verser plus » (0166 a vérifié la proposition, ouverte, et que l'autre répond) : acceptée, elle vise le premier
-- virement pas encore préparé ; refusée avant la validation, la question revient ; après, la décision reste, sans effet. Les genres du
-- reste viennent avec C16.
create or replace function private.budget_reponse_du_point(p_id uuid, p_reponse text, p_place uuid) returns jsonb
language plpgsql set search_path = '' as $$
declare
  v_proposition public.budget_proposal;
  v_revue public.budget_review;
  v_now constant timestamptz := public.maintenant();
begin
  select * into v_proposition from public.budget_proposal where id = p_id;
  if v_proposition.kind <> 'review' then
    return jsonb_build_object('status', 'genre_non_pris_en_charge');
  end if;
  if (select state from public.budget_plan where household_id = v_proposition.household_id) <> 'posed' then
    return jsonb_build_object('status', 'plan_non_pose');
  end if;
  update public.budget_proposal
     set state = case p_reponse when 'accept' then 'accepted' else 'refused' end, answered_at = v_now, answered_by_seat_id = p_place,
         effective_month = private.budget_mois_d_effet(household_id)
   where id = p_id;
  select * into v_revue from public.budget_review where proposal_id = p_id;
  if p_reponse = 'refuse' and v_revue.validated_at is null then
    perform private.budget_leve_la_decision(v_revue.id, p_place, v_now);
  end if;
  return jsonb_build_object('status', 'ok', 'state', case p_reponse when 'accept' then 'accepted' else 'refused' end);
end $$;

-- Comme 0166 ; une hausse du point ne se retire plus une fois le point validé (la décision y est figée), et son retrait rend la question.
create or replace function public.budget_retire_une_proposition(p_id uuid) returns jsonb
language plpgsql security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_proposition public.budget_proposal;
  v_revue public.budget_review;
  v_moi uuid;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  perform public.verrou_du_foyer(v_foyer);
  select * into v_proposition from public.budget_proposal where id = p_id and household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'proposition_inconnue');
  end if;
  v_moi := private.budget_ma_place(v_foyer, v_personne);
  if v_moi is distinct from v_proposition.author_seat_id then
    return jsonb_build_object('status', 'seul_l_auteur_retire');
  end if;
  if v_proposition.state = 'withdrawn' then
    return jsonb_build_object('status', 'ok', 'state', 'withdrawn', 'replayed', true);
  end if;
  if v_proposition.state <> 'open' then
    return jsonb_build_object('status', 'proposition_close', 'state', v_proposition.state);
  end if;
  if v_proposition.kind = 'plan' then
    if (select state from public.budget_plan where household_id = v_foyer) <> 'posed' then
      return jsonb_build_object('status', 'plan_non_pose');
    end if;
    perform private.budget_restaure_la_baseline(v_foyer);
  end if;
  if v_proposition.kind = 'review' then
    select * into v_revue from public.budget_review where proposal_id = p_id;
    if v_revue.validated_at is not null then
      return jsonb_build_object('status', 'point_valide');
    end if;
    perform private.budget_leve_la_decision(v_revue.id, v_moi, public.maintenant());
    return jsonb_build_object('status', 'ok', 'state', 'withdrawn');
  end if;
  update public.budget_proposal set state = 'withdrawn', answered_at = public.maintenant(), answered_by_seat_id = v_moi,
         effective_month = private.budget_mois_d_effet(v_foyer) where id = p_id;
  return jsonb_build_object('status', 'ok', 'state', 'withdrawn');
end $$;

-- ── Les droits ──────────────────────────────────────────────────────────────────────────────────────────
revoke all on function
  private.budget_decision_du_point(uuid, uuid, date),
  private.budget_hausse_engagee(uuid),
  private.budget_leve_la_decision(uuid, uuid, timestamptz),
  private.budget_reponse_du_point(uuid, text, uuid),
  public.budget_decide_le_manque(date, text, int),
  public.budget_valide_le_point(date, int),
  public.budget_retire_une_proposition(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_decide_le_manque(date, text, int), public.budget_valide_le_point(date, int),
  public.budget_retire_une_proposition(uuid) to authenticated;
