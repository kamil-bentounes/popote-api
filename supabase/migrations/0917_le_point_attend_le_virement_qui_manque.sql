-- ═══════════════════════════════════════════════════════════════════════════
-- 0917 · UN VIREMENT QUI N'EST PAS ARRIVÉ RESTE DÛ, ET LE POINT DE SON MOIS L'ATTEND (spec Budget § 4 et § 10 ;
--        vérification du monde Budget, tour 4)
--
-- Le 1er février, les virements de janvier, ni versés ni annoncés, disparaissaient de /budget (B1 ne rendait que
-- ceux du mois et du suivant) et le point de janvier n'en parlait pas. Le point de décembre, lui, comptait un
-- reste de 1 253 € alors que le virement de Léa n'était jamais arrivé : validé, la règle mettait au coussin de
-- l'argent qui n'existait pas.
--
-- Désormais (décisions du 17/12) :
--   * B1 rend `late_transfers` : les virements des mois passés pas arrivés (« En retard », en partie reçus, et,
--     avec la banque, annoncés : « C'est fait » ne vaut reçu que sans banque, et « Pas encore fait » doit rester
--     possible), avec de quoi dire « C'est fait » ; ils ne s'ajoutent pas au virement suivant ;
--   * le point d'un mois rend `missing_transfers` : ce qui manque de chaque virement du mois pas arrivé (sans
--     banque, l'annonce tient lieu de reçu, comme en 0915) ; tant qu'il n'est pas vide, le point ne se décide
--     ni ne se valide (`virement_manquant`) : son reste ne compte jamais d'argent qui n'est pas là ;
--   * la bulle ne propose pas de faire un point qui attend un virement : le retard passe d'abord.
--
-- Les fonctions longues sont reprises de leur définition en place, comme en 0704, 0910 et 0915.
--
-- NUMÉRO : tranche 0910-0919.
-- DROITS : `private.*` à personne ; les trois fonctions publiques gardent les leurs (redits ci-dessous).
-- COMPATIBLE avec l'appli en ligne : deux clés de plus ; un point dont un virement manque refuse désormais
--   « C'est noté » et la validation (409).
-- RETOUR ARRIÈRE : retirer des corps de `private.budget_etat_calcule`, `public.budget_lit_le_point`,
--   `public.budget_valide_le_point` et `public.budget_decide_le_manque` ce que les remplacements ci-dessous
--   ajoutent, puis `drop function private.budget_virements_en_retard(uuid, uuid, date, date, boolean);` et
--   `drop function private.budget_virements_qui_manquent(uuid, date, uuid, timestamptz);`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Ce qui manque de chaque virement du mois qui n'est pas arrivé, moi d'abord. Sans compte joint branché, rien
-- n'est jamais « reçu » : l'annonce en tient lieu (§ 4).
create function private.budget_virements_qui_manquent(p_foyer uuid, p_mois date, p_place uuid, p_now timestamptz)
returns jsonb
language sql stable set search_path = '' as $$
  select coalesce(jsonb_agg(jsonb_build_object(
           'person', jsonb_build_object('first_name', private.budget_prenom_de_place(t.seat_id),
                                        'is_me', t.seat_id is not distinct from p_place),
           'amount', private.budget_montant(t.amount_cents - t.received_cents))
         order by (t.seat_id is not distinct from p_place) desc, s.slot), '[]'::jsonb)
    from public.budget_transfer t
    join public.budget_seat s on s.id = t.seat_id
   where t.household_id = p_foyer and t.month = p_mois
     and t.received_on is null and t.amount_cents > t.received_cents
     and (t.announced_at is null or (select j.branche from private.budget_le_joint(p_foyer, p_now) as j))
$$;

-- Les lignes des virements des mois passés encore dus : pas arrivés, en retard, reçus en partie ou, avec la
-- banque, annoncés (sans banque, l'annonce tient lieu de reçu, § 4).
create function private.budget_virements_en_retard(p_foyer uuid, p_place uuid, p_aujourdhui date, p_courant date,
                                                    p_connecte boolean)
returns jsonb
language sql stable set search_path = '' as $$
  select coalesce(jsonb_agg(l.ligne order by m.month, l.rang), '[]'::jsonb)
    from (select distinct t.month from public.budget_transfer t
           where t.household_id = p_foyer and t.month < p_courant
             and t.received_on is null and t.amount_cents > t.received_cents
             and (t.announced_at is null or p_connecte)) as m
   cross join lateral jsonb_array_elements(private.budget_virements_lus(p_foyer, m.month, p_place, p_aujourdhui, p_courant))
         with ordinality as l (ligne, rang)
   where l.ligne ->> 'state' in ('late', 'partly_received', 'announced')
     and (l.ligne ->> 'announced_at' is null or p_connecte)
     and (l.ligne -> 'amount' ->> 'amount_cents')::bigint > (l.ligne -> 'received' ->> 'amount_cents')::bigint
$$;

do $migration$
declare
  -- Chaque fonction, et chaque remplacement : le texte en place, sa forme nouvelle.
  v_fonctions constant text[] := array[
    'private.budget_etat_calcule(uuid, uuid, timestamptz)',
    'private.budget_etat_calcule(uuid, uuid, timestamptz)',
    'public.budget_lit_le_point(date)',
    'public.budget_valide_le_point(date, integer)',
    'public.budget_decide_le_manque(date, text, integer)'];
  v_remplacements constant text[][] := array[
    array[$a$'transfers', v_courants, 'next_transfers', v_suivants,$a$,
          $a$'transfers', v_courants, 'late_transfers', private.budget_virements_en_retard(p_foyer, v_moi.id, v_aujourdhui, v_mois, v_connecte),
    'next_transfers', v_suivants,$a$],
    array[$a$'point', case when v_point ->> 'state' = 'due' then$a$,
          $a$'point', case when v_point ->> 'state' = 'due'
                               and (v_point ->> 'reason' <> 'review'
                                    or private.budget_virements_qui_manquent(p_foyer, (v_point ->> 'month')::date, v_moi.id, p_now)
                                       = '[]'::jsonb) then$a$],
    array[$a$'status', 'ok',$a$,
          $a$'status', 'ok',
    'missing_transfers', private.budget_virements_qui_manquent(v_foyer, p_month, v_place, v_now),$a$],
    array[$a$  v_manque := (v_point -> 'shortfall' ->> 'amount_cents')::bigint;
  if v_revue.decision is not null$a$,
          $a$  if v_point -> 'missing_transfers' <> '[]'::jsonb then
    return jsonb_build_object('status', 'virement_manquant');
  end if;
  v_manque := (v_point -> 'shortfall' ->> 'amount_cents')::bigint;
  if v_revue.decision is not null$a$],
    array[$a$  if v_manque = 0 then
    return jsonb_build_object('status', 'pas_de_manque');$a$,
          $a$  if v_point -> 'missing_transfers' <> '[]'::jsonb then
    return jsonb_build_object('status', 'virement_manquant');
  end if;
  if v_manque = 0 then
    return jsonb_build_object('status', 'pas_de_manque');$a$]];
  v_corps text;
begin
  for v_rang in 1 .. array_length(v_fonctions, 1) loop
    v_corps := pg_get_functiondef(v_fonctions[v_rang]::regprocedure);
    if (length(v_corps) - length(replace(v_corps, v_remplacements[v_rang][1], ''))) / length(v_remplacements[v_rang][1]) <> 1 then
      raise exception '% : texte non reconnu : %', v_fonctions[v_rang], left(v_remplacements[v_rang][1], 60);
    end if;
    execute replace(v_corps, v_remplacements[v_rang][1], v_remplacements[v_rang][2]);
  end loop;
end $migration$;

revoke all on function private.budget_virements_qui_manquent(uuid, date, uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function private.budget_virements_en_retard(uuid, uuid, date, date, boolean)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function private.budget_etat_calcule(uuid, uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.budget_lit_le_point(date) from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_lit_le_point(date) to authenticated;
revoke all on function public.budget_valide_le_point(date, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_valide_le_point(date, integer) to authenticated;
revoke all on function public.budget_decide_le_manque(date, text, integer)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_decide_le_manque(date, text, integer) to authenticated;
