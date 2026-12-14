-- ═══════════════════════════════════════════════════════════════════════════
-- 0581 · CE QUE L'ASSISTANT LIT DU BUDGET (plan socle 0.5 IA, I5b ; décisions B-C4 et D40)
--
-- `public.ia_lit_le_budget()` : la lecture de l'outil `lire_le_budget`, une projection des lectures du Budget pour
-- Popote (0226), qui gardent leurs gardes (session, foyer courant) puisqu'elle s'exécute avec les droits de l'appelant :
--   - le mois, les jours qui restent, l'état de la mise en place ;
--   - le reste du mois (`to_finish`) : son mode, son état, le montant et le montant par jour ;
--   - ma part (`my_share`), quand le plan est posé ou en pause : son état (`to_confirm`, `accepted`) et son montant ;
--   - les postes : prévu, dépensé, dépassement ;
--   - toutes les charges du foyer, celles « à moi » des deux membres comprises (B-C4) : chacune dite commune
--     (`household`), à moi (`me`) ou à l'autre (`other`), jamais par son prénom, qui ne quitte pas le serveur.
-- Aucune opération, ni du joint ni d'un perso : celles d'un perso ne se lisent que par `budget_lit_perso`, jamais dans
-- un agrégat (D40). Ni identifiant, ni revenu, ni prénom. Les montants sont en centimes ; chaque liste s'arrête à 50
-- lignes et son total dit ce qui reste de côté. Sans session ou sans foyer : `{status: aucun_foyer}`.
--
-- DROITS : `authenticated` seul, comme les lectures qu'elle enveloppe.
-- COMPATIBLE avec l'appli en ligne : une fonction neuve, que l'appli en ligne n'appelle pas.
-- RETOUR ARRIÈRE :
--   drop function public.ia_lit_le_budget();
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function public.ia_lit_le_budget()
returns jsonb
language sql stable security invoker set search_path = '' as $$
  with lu as (
    select public.budget_lit_etat() as etat, public.budget_lit_charges() -> 'charges' as charges
  )
  select case when etat ->> 'status' <> 'ok' then jsonb_build_object('status', etat ->> 'status') else jsonb_build_object(
    'status', 'ok',
    'month', etat -> 'month',
    'days_left', etat -> 'days_left',
    'setup', etat -> 'setup' -> 'state',
    'to_finish', case when jsonb_typeof(etat -> 'to_finish') = 'object' then jsonb_build_object(
        'mode', etat -> 'to_finish' -> 'mode',
        'state', etat -> 'to_finish' -> 'state',
        'amount_cents', etat -> 'to_finish' -> 'amount' -> 'amount_cents',
        'per_day_cents', etat -> 'to_finish' -> 'per_day' -> 'amount_cents') end,
    'my_share', case when jsonb_typeof(etat -> 'my_share') = 'object' then jsonb_build_object(
        'state', etat -> 'my_share' -> 'state',
        'amount_cents', etat -> 'my_share' -> 'amount' -> 'amount_cents') end,
    'posts', (select coalesce(jsonb_agg(jsonb_build_object(
                       'label', p -> 'label',
                       'planned_cents', p -> 'planned' -> 'amount_cents',
                       'spent_cents', p -> 'spent' -> 'amount_cents',
                       'over_by_cents', p -> 'over_by' -> 'amount_cents') order by rang), '[]'::jsonb)
                from jsonb_array_elements(etat -> 'posts') with ordinality as t (p, rang)
               where rang <= 50),
    'posts_total', jsonb_array_length(etat -> 'posts'),
    'charges', (select coalesce(jsonb_agg(jsonb_build_object(
                         'label', c -> 'label',
                         'owner', case when jsonb_typeof(c -> 'owner') <> 'object' then 'household'
                                       when (c -> 'owner' ->> 'is_me')::boolean then 'me'
                                       else 'other' end,
                         'amount_cents', c -> 'amount_cents',
                         'period', c -> 'period',
                         'due_month', c -> 'due_month',
                         'nature', c -> 'nature') order by rang), '[]'::jsonb)
                  from jsonb_array_elements(charges) with ordinality as t (c, rang)
                 where rang <= 50),
    'charges_total', jsonb_array_length(charges)) end
    from lu
$$;

revoke all on function public.ia_lit_le_budget()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.ia_lit_le_budget() to authenticated;
