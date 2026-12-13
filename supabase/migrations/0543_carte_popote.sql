-- ═══════════════════════════════════════════════════════════════════════════
-- 0543 · LA CARTE « POPOTE ET MOI » DES RÉGLAGES (plan Foyer et réglages, G23 ; R1, R7)
--
-- La carte Popote de `public.etat_des_reglages` (0307) était nulle en attendant la limite de l'assistant. Elle lit
-- désormais `private.ia_etat_de_popote` (0323), la même vérité que `public.ia_limite()` et que le compteur de
-- « Popote et moi », pour le foyer de la session et à l'heure de l'assemblage :
--   - `remaining_pct` : le plus bas des restes du jour et du mois, en pourcentage entier (aucun plafond chiffré) ;
--   - `state` : `full` quand Popote ne répond plus (`rest`) ; sinon `warn` quand ce reste passe sous le seuil
--     jaune de l'instance (`ia_seuil_jaune_pct` ; à la borne, pas encore ; sans seuil posé, jamais), `ok` sinon.
--     En `reduced`, un maillon plus léger répond encore : la carte n'est pas pleine ;
--   - `blocking` : ce qui fait taire Popote quand c'est une limite que l'écran sait nommer (`day`, `month`,
--     `global`) ou l'assistant coupé (`off`) ; nul sinon (le solde prépayé, un maillon retiré ou en panne).
-- Le fournisseur cadre lui-même `public.current_household()` : sans foyer, la carte est nulle. Un compte impossible
-- (un plafond de l'instance manquant) rend la carte nulle avec un avertissement qui ne porte que le code d'erreur,
-- comme `ia_limite()` rend « indisponible » : il ne fait pas tomber l'écran des réglages, et ne dit jamais « ok ».
--
-- DROITS : inchangés, aucun rôle (le fournisseur ne s'exécute que sous le propriétaire, depuis l'assemblage) ;
-- réécrits ci-dessous.
-- COMPATIBLE avec l'appli en ligne : même signature ; la carte, déjà au contrat (`PopoteCard | null`), se remplit.
-- RETOUR ARRIÈRE :
--   create or replace function private.carte_popote(p_now timestamptz)
--   returns jsonb
--   language sql stable security invoker set search_path = '' as $$
--     select null::jsonb
--   $$;
--   revoke all on function private.carte_popote(timestamptz)
--     from public, anon, authenticated, service_role, popote_api, popote_internal;
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- Le langage change (`sql` → `plpgsql`, pour attraper un compte impossible) ; la signature et le retour, non.
create or replace function private.carte_popote(p_now timestamptz)
returns jsonb
language plpgsql stable security invoker set search_path = '' as $$
declare
  v_foyer uuid := public.current_household();
  v_etat record;
  v_reste integer;
begin
  if v_foyer is null then
    return null;
  end if;
  begin
    select * into strict v_etat from private.ia_etat_de_popote(v_foyer, p_now);
  -- `others` n'attrape ni un délai dépassé (le délai global tient) ni un `assert`, qu'il faut nommer.
  exception when others or assert_failure then
    raise warning 'popote : la carte Popote ne se lit pas (%).', sqlstate;
    return null;
  end;
  v_reste := least(v_etat.remaining_day_pct, v_etat.remaining_month_pct);
  return jsonb_build_object(
    'state', case when v_etat.mode = 'rest' then 'full'
                  when v_reste < v_etat.warn_below_pct then 'warn'
                  else 'ok' end,
    'remaining_pct', v_reste,
    'blocking', case when v_etat.mode = 'rest' and v_etat.cause in ('day', 'month', 'global', 'off')
                     then v_etat.cause end);
end $$;

revoke all on function private.carte_popote(timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
