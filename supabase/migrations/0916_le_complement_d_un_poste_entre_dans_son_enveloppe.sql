-- ═══════════════════════════════════════════════════════════════════════════
-- 0916 · LE COMPLÉMENT D'UN POSTE ENTRE DANS SON ENVELOPPE LE MOIS DE L'ÉCHÉANCE (spec Budget § 4 « Gardé pour plus
--        tard », § 10 ; vérification du monde Budget, tour 4 : les 1 100 € de « Vacances » ne sont nulle part)
--
-- Un poste qui ne tombe pas chaque mois, posé en cours de cycle, reçoit le mois de son échéance ce qui manquera
-- (`topup_cents`, 0862), ajouté aux virements de ce mois-là. Le point (`public.budget_lit_le_point`) et les postes de B1
-- (`private.budget_etat_calcule`) ne prévoyaient pourtant que la mensualité : Vacances, 1 200 € par an dus en novembre,
-- posés en octobre, 1 100 € versés en plus, se lisait « 66,21 / 100 € » ; les 1 100 € n'entraient ni dans le reste, ni au
-- coussin, ni dans un gardé, et 100 € de vacances de plus seraient sortis « de plus ».
--
-- L'enveloppe d'un poste, ce mois-là, est sa mensualité plus son complément. Une charge fixe ne change pas : son débit
-- n'entre jamais au point (§ 10), le complément le couvre sur le compte.
--
-- Les deux corps, longs, sont repris de leur définition en place, comme en 0704, 0707, 0910 et 0915.
--
-- NUMÉRO : tranche 0910-0919.
-- DROITS : `private.*` à personne ; `public.budget_lit_le_point` à `authenticated` seul (redits ci-dessous).
-- COMPATIBLE avec l'appli en ligne : mêmes clés ; seul le prévu d'un poste le mois de son complément change.
-- RETOUR ARRIÈRE : dans les deux corps, remplacer `l.monthly_cents + l.topup_cents` par `l.monthly_cents`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

do $migration$
declare
  v_fonction regprocedure;
  v_corps text;
  v_remplacement text[];
  -- Chaque prévu d'un poste : sa fonction, le texte en place, sa forme nouvelle.
  v_remplacements constant text[][] := array[
    array['public.budget_lit_le_point(date)',
          $a$select l.charge_id, l.label, l.monthly_cents as prevu from public.budget_month_line l$a$,
          $a$select l.charge_id, l.label, l.monthly_cents + l.topup_cents as prevu from public.budget_month_line l$a$],
    array['private.budget_etat_calcule(uuid, uuid, timestamptz)',
          $a$'planned', private.budget_montant(l.monthly_cents),
                    'over_by', case when coalesce((v_ops -> 'spent_by_post' ->> l.charge_id::text)::bigint, 0) > l.monthly_cents
                                    then private.budget_montant(coalesce((v_ops -> 'spent_by_post' ->> l.charge_id::text)::bigint, 0) - l.monthly_cents) end)$a$,
          $a$'planned', private.budget_montant(l.monthly_cents + l.topup_cents),
                    'over_by', case when coalesce((v_ops -> 'spent_by_post' ->> l.charge_id::text)::bigint, 0) > l.monthly_cents + l.topup_cents
                                    then private.budget_montant(coalesce((v_ops -> 'spent_by_post' ->> l.charge_id::text)::bigint, 0)
                                                                - l.monthly_cents - l.topup_cents) end)$a$]];
begin
  foreach v_remplacement slice 1 in array v_remplacements loop
    v_fonction := v_remplacement[1]::regprocedure;
    v_corps := pg_get_functiondef(v_fonction);
    if (length(v_corps) - length(replace(v_corps, v_remplacement[2], ''))) / length(v_remplacement[2]) <> 1 then
      raise exception '% : prévu d''un poste non reconnu', v_fonction;
    end if;
    execute replace(v_corps, v_remplacement[2], v_remplacement[3]);
  end loop;
end $migration$;

revoke all on function private.budget_etat_calcule(uuid, uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function public.budget_lit_le_point(date) from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.budget_lit_le_point(date) to authenticated;
