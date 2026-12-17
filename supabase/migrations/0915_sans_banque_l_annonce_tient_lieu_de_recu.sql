-- ═══════════════════════════════════════════════════════════════════════════
-- 0915 · SANS BANQUE, UN VIREMENT ANNONCÉ TIENT LIEU DE REÇU (spec Budget § 4 et critère 19 ; vérification du monde
--        Budget, tour 4 : « Pour finir novembre » sans banque)
--
-- Spec § 4 : « Sans banque branchée (…) « reçu » n'existe pas, un virement annoncé en tient lieu. » Le solde estimé
-- comptait déjà les virements annoncés, mais la note du bloc, « le mois est payé », la bulle et la tuile ne lisaient
-- que l'état « reçu », que rien ne pose sans banque : Léa avait dit « C'est fait », le bloc disait « Sur le compte :
-- 1 799 € (…) Il manque vos deux virements », sa bulle restait « Merci ! Je regarde ce soir s'il est arrivé. » sans
-- « Lui rappeler », et Sam ne lisait pas que Léa avait versé.
--
-- Sans compte joint lu (`v_connecte` faux), ces lectures voient désormais un virement annoncé comme reçu
-- (`private.budget_tenu_pour_recu`). Les lignes `transfers` rendues à l'appli gardent leur état réel (« Pas encore
-- fait » reste possible) ; seul ce qui s'en déduit change.
--
-- `private.budget_etat_calcule`, longue, est reprise de sa définition en place, comme en 0704, 0707 et 0910.
--
-- NUMÉRO : tranche 0910-0919.
-- DROITS : `private.*` à personne (redits ci-dessous).
-- COMPATIBLE avec l'appli en ligne : mêmes clés, mêmes valeurs ; avec une banque, rien ne change.
-- RETOUR ARRIÈRE : dans le corps de `private.budget_etat_calcule`, remplacer chaque
--   `private.budget_tenu_pour_recu(X, v_connecte)` par `X`, puis
--   `drop function private.budget_tenu_pour_recu(jsonb, boolean);`.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Les lignes de virements telles que les lit le Budget : sans banque, une ligne annoncée est tenue pour reçue.
create function private.budget_tenu_pour_recu(p_lignes jsonb, p_connecte boolean)
returns jsonb
language sql immutable set search_path = '' as $$
  select case when p_connecte then p_lignes
              else coalesce((select jsonb_agg(case when e ->> 'state' = 'announced' then e || '{"state": "received"}'::jsonb else e end
                                              order by rang)
                               from jsonb_array_elements(p_lignes) with ordinality as t (e, rang)), '[]'::jsonb) end
$$;

do $migration$
declare
  v_corps text := pg_get_functiondef('private.budget_etat_calcule(uuid, uuid, timestamptz)'::regprocedure);
  v_remplacement text[];
  -- Chaque lecture d'un état « reçu » : le texte en place, sa forme nouvelle.
  v_remplacements constant text[][] := array[
    array[$a$v_recu_moi := coalesce((select e ->> 'state' = 'received' from jsonb_array_elements(v_courants) as e$a$,
          $a$v_recu_moi := coalesce((select e ->> 'state' = 'received' from jsonb_array_elements(private.budget_tenu_pour_recu(v_courants, v_connecte)) as e$a$],
    array[$a$v_recu_autre := coalesce((select e ->> 'state' = 'received' from jsonb_array_elements(v_courants) as e$a$,
          $a$v_recu_autre := coalesce((select e ->> 'state' = 'received' from jsonb_array_elements(private.budget_tenu_pour_recu(v_courants, v_connecte)) as e$a$],
    array[$a$from (select 0 as rang, v_precedents as lignes
                          union all select 1, v_courants
                          union all select 2, v_suivants where v_suivant_prepare) as src$a$,
          $a$from (select 0 as rang, private.budget_tenu_pour_recu(v_precedents, v_connecte) as lignes
                          union all select 1, private.budget_tenu_pour_recu(v_courants, v_connecte)
                          union all select 2, private.budget_tenu_pour_recu(v_suivants, v_connecte) where v_suivant_prepare) as src$a$],
    array[$a$'month_paid', v_prets and not exists (select 1 from jsonb_array_elements(v_courants) as e where e ->> 'state' <> 'received'),$a$,
          $a$'month_paid', v_prets and not exists (select 1 from jsonb_array_elements(private.budget_tenu_pour_recu(v_courants, v_connecte)) as e
                                                     where e ->> 'state' <> 'received'),$a$]];
begin
  foreach v_remplacement slice 1 in array v_remplacements loop
    if (length(v_corps) - length(replace(v_corps, v_remplacement[1], ''))) / length(v_remplacement[1]) <> 1 then
      raise exception 'budget_etat_calcule : lecture du reçu non reconnue : %', left(v_remplacement[1], 60);
    end if;
    v_corps := replace(v_corps, v_remplacement[1], v_remplacement[2]);
  end loop;
  execute v_corps;
end $migration$;

revoke all on function private.budget_tenu_pour_recu(jsonb, boolean)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
revoke all on function private.budget_etat_calcule(uuid, uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
