-- ═══════════════════════════════════════════════════════════════════════════
-- 0897 · LE NOM COURT D'UN PLAT GARDE SA PRÉPOSITION (vérification finale, verif-monde-semaine tour 2)
--
-- `private.nom_court` (0232) reprenait la règle `nomCourt` de l'ancienne appli : ôter le premier « au », « aux »,
-- « à la » ou « à l' » du nom. Les bulles et les cartes disaient donc « 2 parts de tarte pommes périmées », « Pâtes
-- carbonara », « Lentilles corail lait de coco » : ce n'est pas du français, et trois lettres gagnées ne valent pas
-- un nom qu'on ne sait plus lire. Le nom court ne retire plus que le « protéinée » final des recettes du foyer, qui
-- n'ajoute rien à l'oreille, et les espaces en trop. La copie des mails de rappel
-- (`supabase/functions/_shared/rappels/texte.ts`) suit la même règle.
--
-- Redéfinie à signature égale ; aucun index ni aucune colonne calculée ne la lit (immutable sans risque).
--
-- DROITS : inchangés, rappelés ci-dessous (`private.*` à personne).
-- COMPATIBLE avec l'appli en ligne : même signature ; seuls les `short_name` rendus gardent leur préposition.
-- RETOUR ARRIÈRE : `create or replace` de la fonction avec sa définition de 0232.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- « Pizza vietnamienne protéinée » → « Pizza vietnamienne », « Tarte aux pommes » reste « Tarte aux pommes ».
create or replace function private.nom_court(p_label text) returns text
language sql immutable parallel safe security invoker set search_path = pg_catalog as $$
  select regexp_replace(
           regexp_replace(regexp_replace(p_label, '^\s+|\s+$', '', 'g'), '\s+prot[ée]in[ée]e?s?$', '', 'i'),
           '\s{2,}', ' ', 'g')
$$;

revoke all on function private.nom_court(text) from public, anon, authenticated, service_role, popote_api, popote_internal;
