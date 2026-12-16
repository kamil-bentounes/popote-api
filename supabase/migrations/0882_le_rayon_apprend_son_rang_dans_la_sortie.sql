-- ═══════════════════════════════════════════════════════════════════════════
-- 0882 · L'ORDRE DES RAYONS S'APPREND AU RANG DU RAYON DANS LA SORTIE (défaut de la passe 3, verif-monde-cuisine,
--        « Courses › ordre des rayons appris en cochant » ; spec Cuisiner § 9.2, K8, K16)
--
-- `private.cuisiner_apprend_l_ordre_des_rayons` (0383) apprenait à chaque coche le rang de L'ARTICLE dans la sortie
-- (1, 2, 3… sur tous les articles), alors que la liste range un rayon jamais appris à son rang dans l'ordre de la
-- spec (1 à 10) : deux échelles comparées. Trois articles cochés aux fruits et légumes poussaient le rayon à 2,04,
-- derrière la boucherie jamais apprise (rang 2) : la liste sautait sous le doigt pendant les courses ; après une
-- sortie de 19 articles, tout rayon appris tombait sous ceux jamais appris.
-- Désormais seul le premier article coché d'un rayon dans une sortie apprend, et il apprend le rang du RAYON dans la
-- sortie : un de plus que le nombre d'autres rayons déjà cochés ce jour-là (le rayon de chaque coche est gardé dans
-- `shopping_line.checked_aisle`, 0751 ; nul pour une ligne sans rayon ni aliment, que la liste range aux autres
-- comme 0383 l'apprenait). Le lissage (40 % vers le rang de la sortie) et la sortie (le jour de Paris)
-- ne changent pas. Les positions déjà apprises sous les codes de la nouvelle liste sont remises à l'échelle des
-- rayons : leur rang, magasin par magasin, dans l'ordre appris (une égalité suit l'ordre de la spec).
--
-- NUMÉRO : tranche 0880-0889.
-- DROITS : inchangés (`create or replace` garde ceux de 0383 : aucun rôle ne peut appeler la fonction du
--   déclencheur).
-- VERROUS : inchangés (0383) ; la remise à l'échelle prend les lignes de `aisle_order` des codes de la nouvelle
--   liste, que seul le déclencheur écrit.
-- COMPATIBLE avec l'appli en ligne : `aisle_order` garde ses lignes ; celles de l'ancienne appli, sous ses noms de
--   rayons, ne sont pas touchées.
-- RETOUR ARRIÈRE : rejouer `private.cuisiner_apprend_l_ordre_des_rayons` de 0383 (`create or replace`). Les
--   positions remises à l'échelle restent : elles gardent l'ordre appris.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

create or replace function private.cuisiner_apprend_l_ordre_des_rayons() returns trigger
language plpgsql security definer set search_path = '' as $$
declare
  v_aisle text := coalesce(new.checked_aisle, 'other');
  v_rank int;
begin
  if tg_op = 'UPDATE' and old.checked_at is not null
     and private.jour_de_paris(old.checked_at) = private.jour_de_paris(new.checked_at) then
    return null;
  end if;
  perform 1
     from public.shopping_line l
    where l.household_id = new.household_id and l.line_key <> new.line_key and l.checked_at <= new.checked_at
      and coalesce(l.checked_aisle, 'other') = v_aisle
      and private.jour_de_paris(l.checked_at) = private.jour_de_paris(new.checked_at);
  if found then
    return null;
  end if;
  select count(distinct coalesce(l.checked_aisle, 'other')) + 1 into v_rank
    from public.shopping_line l
   where l.household_id = new.household_id and l.checked_at <= new.checked_at
     and coalesce(l.checked_aisle, 'other') <> v_aisle
     and private.jour_de_paris(l.checked_at) = private.jour_de_paris(new.checked_at);
  perform private.apprend_le_rayon(private.cuisiner_magasin_du_foyer(new.household_id), v_aisle, v_rank);
  return null;
end $$;

update public.aisle_order o
   set position = ranked.rank, updated_at = now()
  from (select a.store_id, a.aisle,
               row_number() over (
                 partition by a.store_id
                 order by a.position,
                          array_position(array['produce', 'butcher_fish', 'chilled', 'frozen', 'dry_savory',
                                               'dry_sweet', 'drinks', 'cleaning', 'hygiene', 'other'], a.aisle)
               ) as rank
          from public.aisle_order a
         where a.aisle in ('produce', 'butcher_fish', 'chilled', 'frozen', 'dry_savory', 'dry_sweet', 'drinks',
                           'cleaning', 'hygiene', 'other')) ranked
 where o.store_id = ranked.store_id and o.aisle = ranked.aisle and o.position is distinct from ranked.rank;
