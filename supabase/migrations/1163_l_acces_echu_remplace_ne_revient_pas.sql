-- ═══════════════════════════════════════════════════════════════════════════
-- 1163 · L'ACCÈS ÉCHU REMPLACÉ NE REVIENT PAS (défaut verif-banc, tour 4, T4-30 : juste après « Débrancher », le Budget
--        disait « Mon accès à ta banque s'est arrêté. Renouveler » et les réglages « L'accès s'est arrêté. », sans bouton)
--
-- Renouveler un accès échu laisse l'ancien en `expired` : ses comptes passent au remplaçant (0202), la ligne reste. La
-- liste des connexions l'écarte déjà (#851, `LIT_LES_CONNEXIONS`) ; `private.budget_etat_banque` le classait avant un
-- joint révoqué, et `public.budget_reglages` le prenait comme dernier joint non révoqué. Une fois le remplaçant débranché,
-- l'ancien revenait donc, banque, donneur et date d'accès compris, avec un « Renouveler » qui ne mène à rien.
-- Les deux lectures écartent désormais, comme la liste, un accès échu remplacé et vide. Une candidate laissée en plan
-- (reprise ou renouvellement pas choisi) n'a rien pris : l'accès échu reste à renouveler.
--
-- Les deux fonctions sont reprises de leur définition en place, comme en 0915, 0917 et 1172.
--
-- NUMÉRO : tranche 1160-1169.
-- DROITS : `private.*` à personne (redits ci-dessous) ; ceux de `public.budget_reglages` restent (`create or replace`).
-- COMPATIBLE avec l'appli en ligne : mêmes formes de sortie ; un joint échu remplacé se lit comme le remplaçant débranché.
-- RETOUR ARRIÈRE : dans les corps de `private.budget_etat_banque` et `public.budget_reglages`, retirer
--   `and not private.budget_acces_remplace(c.id)`, puis supprimer cette fonction.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create function private.budget_acces_remplace(p_connection uuid) returns boolean
language sql stable set search_path = '' as $$
  select exists (select 1 from public.budget_bank_connection c where c.id = p_connection and c.state = 'expired')
     and exists (select 1 from public.budget_bank_connection n where n.supersedes_id = p_connection)
     and not exists (select 1 from public.budget_bank_account a where a.connection_id = p_connection) $$;

revoke all on function private.budget_acces_remplace(uuid)
  from public, anon, authenticated, service_role, popote_api, popote_internal;

do $migration$
declare
  v_fonction text;
  v_corps text;
  v_avant text;
begin
  for v_fonction, v_avant in values
    ('private.budget_etat_banque(uuid, uuid, timestamptz)',
     $a$     where c.household_id = p_foyer and c.account_use = 'joint'$a$),
    ('public.budget_reglages()',
     $a$       where c.household_id = v_foyer and c.state <> 'revoked'$a$)
  loop
    v_corps := pg_get_functiondef(v_fonction::regprocedure);
    if (length(v_corps) - length(replace(v_corps, v_avant, ''))) / length(v_avant) <> 1 then
      raise exception '% : texte non reconnu : %', v_fonction, v_avant;
    end if;
    execute replace(v_corps, v_avant, v_avant || ' and not private.budget_acces_remplace(c.id)');
  end loop;
end $migration$;

revoke all on function private.budget_etat_banque(uuid, uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
