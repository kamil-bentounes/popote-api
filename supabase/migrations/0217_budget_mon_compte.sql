-- ═══════════════════════════════════════════════════════════════════════════
-- 0217 · « MON COMPTE » : LE PERSO D'UNE PLACE, PAR THÈME (voie Cœur C15b, migration C-M11b ; spec Budget § 8.1 ; décision D42)
--
-- `public.budget_mon_compte(p_owner_seat, p_month)` rend, pour la place d'un membre du foyer de l'appelant et le mois dit (le mois courant
-- sinon), ce que son perso dit : par thème, le **prévu** (la somme par mois, `budget_mensualise`, des charges de cette place, y compris celles
-- que l'autre a dites pour elle), le **dépensé** (les opérations validées rangées sur une charge, nettes des avoirs ; jamais une estimée),
-- le **reste** et le **dépassé de** ; les **charges fixes attendues** ce mois-là sans opération vue (proposée ou validée) ; « **Pas
-- prévu** » (les validées sans charge, nettes des avoirs) ; chaque compte perso choisi et encore branché, avec **sa** date de lecture et
-- l'état de son accord. Une place d'un autre foyer, ou inconnue, rend `place_inconnue` (la route rend 404). Les deux membres la lisent ;
-- `can_manage` ne vaut que pour le titulaire.
--
-- Les opérations se lisent par `private.budget_ops_perso_de` (0216), le seul lecteur inscrit du perso d'une personne : jamais le joint,
-- jamais l'historique. Un mois se calcule par la date des opérations et les charges d'aujourd'hui : rien n'est figé ni gardé (D42, il n'y a
-- pas de point perso).
--
-- DROITS : `public.budget_mon_compte` à `authenticated` seul.
-- COMPATIBLE avec l'appli en ligne : une fonction neuve, que rien n'appelle encore.
-- RETOUR ARRIÈRE : `drop function public.budget_mon_compte(uuid, date)`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function public.budget_mon_compte(p_owner_seat uuid, p_month date) returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_mois constant date := date_trunc('month', coalesce(p_month, public.budget_mois_courant()))::date;
  v_titulaire uuid;
begin
  if v_personne is null or v_foyer is null then
    return jsonb_build_object('status', 'aucun_foyer');
  end if;
  select s.person_id into v_titulaire from public.budget_seat s where s.id = p_owner_seat and s.household_id = v_foyer;
  if not found then
    return jsonb_build_object('status', 'place_inconnue');
  end if;
  return (
    with charges as (
      select c.* from public.budget_charge c
       where c.household_id = v_foyer and c.scope = 'seat' and c.owner_seat_id = p_owner_seat),
    ops as (
      select o.* from private.budget_ops_perso_de(v_foyer, v_titulaire) o
       where v_titulaire is not null and o.op_date >= v_mois and o.op_date < (v_mois + interval '1 month')::date),
    prevu as (
      select c.theme, sum(public.budget_mensualise(c.amount_cents, c.period))::bigint as cents from charges c group by c.theme),
    depense as (
      select c.theme, -sum(o.amount_cents)::bigint as cents from ops o join charges c on c.id = o.charge_id
       where o.state = 'validated' group by c.theme),
    themes as (
      select t.theme, coalesce(p.cents, 0) as prevu, coalesce(d.cents, 0) as depense
        from (select theme from prevu union select theme from depense) t
        left join prevu p on p.theme = t.theme left join depense d on d.theme = t.theme)
    select jsonb_build_object(
      'status', 'ok',
      'month', to_char(v_mois, 'YYYY-MM'),
      'owner', jsonb_build_object('first_name', private.budget_prenom_de_place(p_owner_seat),
                                  'is_me', v_titulaire is not distinct from v_personne),
      'can_manage', v_titulaire is not distinct from v_personne,
      'themes', coalesce((
        select jsonb_agg(jsonb_build_object(
                 'theme', t.theme, 'planned', private.budget_montant(t.prevu), 'spent', private.budget_montant(t.depense),
                 'remaining', private.budget_montant(greatest(t.prevu - t.depense, 0)),
                 'over_by', private.budget_montant(greatest(t.depense - t.prevu, 0))) order by t.theme)
          from themes t), '[]'::jsonb),
      'expected_fixed', coalesce((
        select jsonb_agg(jsonb_build_object('charge_id', c.id, 'name', c.label, 'amount', private.budget_montant(c.amount_cents),
                                            'period', c.period) order by c.label, c.id)
          from charges c
         where c.nature = 'fixed'
           and (c.period = 'month'
                or (((extract(month from v_mois)::int - c.due_month) % (case c.period when 'quarter' then 3 else 12 end))
                    + (case c.period when 'quarter' then 3 else 12 end)) % (case c.period when 'quarter' then 3 else 12 end) = 0)
           and not exists (select 1 from ops o where o.charge_id = c.id and o.state in ('proposed', 'validated'))), '[]'::jsonb),
      'unplanned', (
        select jsonb_build_object('total', private.budget_montant(coalesce(-sum(o.amount_cents), 0)::bigint), 'count', count(*))
          from ops o where o.state = 'validated' and o.label_kind = 'unplanned'),
      'accounts', coalesce((
        select jsonb_agg(jsonb_build_object(
                 'id', a.id, 'bank_name', c.aspsp_name, 'last4', a.last4, 'consent_state', c.state,
                 'last_ok_read_at', c.last_ok_read_at,
                 'read_state', case when c.last_ok_read_at is null then 'none'
                                    when public.maintenant() - c.last_ok_read_at > interval '24 hours' then 'stale'
                                    else 'fresh' end) order by c.created_at, a.ordinal)
          from public.budget_bank_account a
          join public.budget_bank_connection c on c.id = a.connection_id
         where c.household_id = v_foyer and c.account_use = 'personal' and c.state <> 'revoked'
           and a.chosen and a.owner_person_id = v_titulaire), '[]'::jsonb)));
end $$;

revoke all on function public.budget_mon_compte(uuid, date)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_mon_compte(uuid, date) to authenticated;
