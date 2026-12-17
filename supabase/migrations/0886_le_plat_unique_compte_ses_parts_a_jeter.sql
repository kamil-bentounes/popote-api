-- ═══════════════════════════════════════════════════════════════════════════
-- 0886 · LE PLAT UNIQUE COMPTE AUSSI SES PARTS À JETER
--        (vérification finale, verif-banc T3-29 : 4 parts de clafoutis bonnes, 2 parts de tarte aux pommes
--        périmées ; la porte et la tuile Frigo disaient « 4 parts de clafoutis, 2 à jeter » : on lisait que 2 des
--        clafoutis étaient à jeter)
--
-- `private.etat_du_frigo` (0275) ne rend plus `single_dish` quand une part à jeter est d'un autre plat que le seul
-- plat à manger : la porte dit alors « 4 parts, 2 à jeter ». Des parts à jeter du même plat le gardent
-- (« 4 parts de clafoutis, 2 à jeter » reste vrai). Le reste du corps est celui de 0275.
--
-- NUMÉRO : tranche 0880-0889.
-- DROITS : inchangés (`create or replace` les garde).
-- COMPATIBLE avec l'appli en ligne : même signature, même forme ; `single_dish` était déjà nul pour plusieurs plats.
-- RETOUR ARRIÈRE : remettre le corps de `private.etat_du_frigo` de 0275.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.etat_du_frigo(p_household uuid, p_now timestamptz) returns jsonb
language sql stable set search_path = public, pg_temp as $$
  with vivantes as (
    select p.dish_id, p.label, p.due_on <= private.jour_de_paris(p_now) as a_jeter
      from public.portion p
     where p.household_id = p_household and p.state in ('au_frais', 'decongelee')
  ), plats as (
    select dish_id, min(label) as label, count(*)::int as portions from vivantes where not a_jeter group by dish_id
  ), compte as (
    select coalesce((select sum(portions) from plats), 0)::int as portions,
           (select count(*) from plats)::int as dishes,
           (select count(*) from private.parts_a_sortir(p_household, p_now))::int as to_take_out,
           (select count(*) from vivantes where a_jeter)::int as to_discard
  )
  select jsonb_build_object(
    'state', case when c.portions = 0 and c.to_discard = 0 then 'empty'
                  when c.to_discard > 0 then 'to_discard'
                  when c.to_take_out > 0 then 'to_take_out'
                  else 'ok' end,
    'portions', c.portions, 'dishes', c.dishes, 'to_take_out', c.to_take_out, 'to_discard', c.to_discard,
    'single_dish', (select jsonb_build_object('short_name', private.nom_court(p.label), 'portions', p.portions)
                      from plats p
                     where c.dishes = 1
                       and not exists (select from vivantes v where v.a_jeter and v.dish_id is distinct from p.dish_id)))
    from compte c
$$;
