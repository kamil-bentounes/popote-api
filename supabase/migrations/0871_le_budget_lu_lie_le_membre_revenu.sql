-- ═══════════════════════════════════════════════════════════════════════════
-- 0871 · LA LECTURE DU BUDGET LIE LE MEMBRE ARRIVÉ SANS PLACE
--        (vérification finale, verif-parcours : budget en pause au retour d'un membre)
--
-- Au retour d'un membre, le budget en pause doit se reposer à deux (budget § 11.5). Seule la mise en place liait les
-- places (`public.budget_lie_mon_siege`, 0158) : tant que personne ne l'ouvrait, `public.budget_etat()` rendait
-- `paused` aux deux, et l'écran disait « Il reprend quand vous serez deux » à deux personnes, sans bouton.
-- `public.budget_etat()` lie désormais d'abord un membre sans place, s'il y a un plan et une place pour lui :
-- `private.budget_lie_les_membres` (0158) fait alors passer le plan en pause à `drafting`. Dans la même requête que la
-- lecture : une lecture ne paie que quatre allers-retours (#1241).
--
-- NUMÉRO : tranche 0870-0879 ; après 0169 (le corps repris, inchangé hormis la liaison).
-- DROITS : inchangés (`create or replace` garde ceux de 0169 : `authenticated` seul).
-- VERROUS : le verrou du foyer, comme `budget_lie_mon_siege`, et seulement quand un membre est à lier : un troisième
--   membre, un foyer sans plan ou des places déjà prises n'en prennent aucun. Deux lectures simultanées se suivent
--   sur ce verrou ; la seconde ne trouve plus personne à lier.
-- COMPATIBLE avec l'appli en ligne : même signature, même réponse ; la lecture d'un foyer où un membre attend sa place
--   l'y met, ce que faisait déjà la première route de mise en place ouverte.
-- RETOUR ARRIÈRE : rejouer `public.budget_etat()` de 0169 (`create or replace`).
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function public.budget_etat() returns jsonb
language plpgsql volatile security definer set search_path = '' as $$
declare
  v_personne constant uuid := auth.uid();
  v_foyer constant uuid := public.current_household();
  v_now constant timestamptz := public.maintenant();
  v_aujourdhui constant date := (v_now at time zone 'Europe/Paris')::date;
  v_mois constant date := date_trunc('month', v_aujourdhui)::date;
  v_suivant constant date := (v_mois + interval '1 month')::date;
begin
  if v_personne is null or v_foyer is null then
    return null;
  end if;
  if exists (select 1 from public.budget_plan where household_id = v_foyer)
     and exists (select 1 from public.user_profile p
                  where p.household_id = v_foyer and not exists (select 1 from public.budget_seat s where s.person_id = p.id))
     and (select count(*) < 2 or bool_or(person_id is null) from public.budget_seat where household_id = v_foyer) then
    perform public.verrou_du_foyer(v_foyer);
    perform private.budget_lie_les_membres(v_foyer, v_personne);
  end if;
  -- Le verrou du foyer ne se prend que si l'ouverture ou la préparation peut aboutir : une lecture ne ralentit pas les écritures pour rien.
  if exists (select 1 from public.budget_plan where household_id = v_foyer and state = 'posed') then
    begin
      if not exists (select 1 from public.budget_month where household_id = v_foyer and month = v_mois and opened_at is not null)
         and v_mois >= (select tracking_from from public.budget_plan where household_id = v_foyer) then
        perform private.budget_ouvre_le_mois(v_foyer, v_mois, v_now);
      end if;
      if v_aujourdhui >= public.budget_jour_de_preparation(v_mois) and private.budget_peut_virer(v_foyer, v_suivant)
         and not exists (select 1 from public.budget_month where household_id = v_foyer and month = v_suivant and prepared_at is not null) then
        perform private.budget_prepare_les_virements(v_foyer, v_suivant, v_now);
      end if;
    exception when others then
      raise warning 'budget : l''ouverture du mois a échoué pour le foyer % (% : %).', v_foyer, sqlstate, sqlerrm;
    end;
  end if;
  return private.budget_etat_calcule(v_personne, v_foyer, v_now);
end $$;
