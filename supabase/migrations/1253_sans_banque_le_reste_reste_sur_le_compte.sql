-- ═══════════════════════════════════════════════════════════════════════════
-- 1253 · SANS BANQUE, LE RESTE D'UN MOIS FINI EST ENCORE SUR LE COMPTE (défaut verif-banc, tour 4, T4-24 : le point
--        ouvert avec 500 € non dépensés, « Pour finir » perdait 500 € sans qu'aucun argent n'ait bougé)
--
-- « Pour finir le mois » retranche ce qui est mis de côté : le reste à décider, les parts à reprendre, ce qui sera
-- déduit d'un virement à venir (`set_aside`, 0221). Avec une banque, le solde lu contient cet argent ; sans banque, le
-- solde estimé (annonces du mois, gardé et coussin reportés) ne le comptait pas : il était retiré sans avoir été
-- compté. Le solde estimé porte désormais le reste encore sur le joint :
--   * à décider (ou proposé) ;
--   * décidé « Le reprendre » : chaque part tant qu'elle n'est pas reprise ;
--   * décidé « Le déduire » : jusqu'à la fin du mois dont le virement a baissé d'autant, où il se dépense à sa place.
-- Le reste mis au coussin y était déjà, par le coussin reporté.
--
-- `private.budget_etat_calcule`, longue, est reprise de sa définition en place, comme en 0915, 0917 et 1172.
--
-- NUMÉRO : tranche 1250-1259, au-dessus de 1172, qui écrit la ligne où celle-ci s'insère.
-- DROITS : `private.*` à personne (redits ci-dessous).
-- COMPATIBLE avec l'appli en ligne : mêmes clés ; seuls « Sur le compte » et « Pour finir » sans banque changent.
-- RETOUR ARRIÈRE : dans le corps de `private.budget_etat_calcule`, retirer l'ajout de `budget_reste_sur_le_joint`,
--   puis supprimer cette fonction.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function private.budget_reste_sur_le_joint(p_foyer uuid, p_mois date) returns bigint
language sql stable set search_path = '' as $$
  select coalesce((select sum(l.amount_cents) from public.budget_leftover l
                    where l.household_id = p_foyer and l.status in ('to_decide', 'proposed')), 0)
       + coalesce((select sum(p.share_cents - p.taken_cents) from public.budget_leftover_share p
                     join public.budget_leftover l on l.id = p.leftover_id
                    where l.household_id = p_foyer and l.status = 'decided' and l.choice = 'take'), 0)
       -- Une déduction est consommée par le virement qu'elle baisse, préparé dès le 29 du mois d'avant.
       + coalesce((select sum(d.amount_cents) from public.budget_transfer_deduction d
                     join public.budget_leftover l on l.id = d.leftover_id
                     left join public.budget_transfer t on t.id = d.consumed_transfer_id
                    where d.household_id = p_foyer and d.sign = 'deduct'
                      and (t.month >= p_mois or (d.consumed_transfer_id is null and l.status = 'decided'))), 0)
$$;

revoke all on function private.budget_reste_sur_le_joint(uuid, date)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

do $migration$
declare
  v_corps text := pg_get_functiondef('private.budget_etat_calcule(uuid, uuid, timestamptz)'::regprocedure);
  v_avant constant text :=
    $a$        -- Un virement d'un mois passé pas arrivé n'est pas sur le joint : il n'y entre qu'à son annonce (§ 4).$a$;
begin
  if (length(v_corps) - length(replace(v_corps, v_avant, ''))) / length(v_avant) <> 1 then
    raise exception 'budget_etat_calcule : texte non reconnu : %', left(v_avant, 60);
  end if;
  v_corps := replace(v_corps, v_avant,
    $a$        -- Le reste d'un mois fini attend sur le joint qu'on le décide, le reprenne ou qu'il remplace un virement.
        + private.budget_reste_sur_le_joint(p_foyer, v_mois)
$a$ || v_avant);
  execute v_corps;
end $migration$;

revoke all on function private.budget_etat_calcule(uuid, uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
