-- ═══════════════════════════════════════════════════════════════════════════
-- 0251 · SUPPRIMER SON COMPTE : LE BILAN ET L'AVIS À LA PERSONNE QUI RESTE (0.4ter F6, R6 ; décision du 13/11)
--
-- La personne qui reste garde le foyer : le transfert du rôle est déjà fait par la base (0182, déclencheur
-- `after delete`). Cette migration met en file le mail « départ de l'autre » dans la transaction de l'effacement.
--  - `public.efface_mes_donnees_avec_bilan()` : les verrous et les effets de `efface_mes_donnees()` (0171, 0184),
--    puis le bilan, sans adresse : `restant_id` (la personne restée, nulle sinon), `partant_first_name` (le prénom
--    de la personne effacée, nul sans profil), `seule` (vrai : le foyer part avec elle ; nul : elle n'avait pas de
--    foyer). La personne restée est lue sous les verrous, dans l'ordre de `quitte_le_foyer` (0185).
--    Avant de mettre l'avis en file, les mails adressés à la personne effacée ou qui la citent partent
--    (`private.efface_les_mails_de`) : sans cela ils attendraient la suppression du compte Auth, qu'une panne
--    peut retarder (`503 suppression_incomplete`), et la seconde des deux suppressions simultanées laisserait
--    l'avis de la première.
--    L'avis (paramètre : le prénom de la personne effacée ; échéance 7 jours) a `concerned_persons` VIDE, seule
--    exception de la file : la personne citée n'a plus de compte, la cascade de `auth.users` ne doit pas l'emporter.
--    `prend_les_mails` le passe à `dropped` (paramètres effacés) s'il échoit sans être remis. Sa clé de
--    dédoublonnage est tirée au hasard : aucun identifiant de la personne effacée ne reste dans la file. Rejouer
--    l'effacement ne trouve plus de profil, donc ne remet rien en file.
--  - `public.efface_mes_donnees()` garde sa signature et ses droits (l'appli en ligne l'appelle par
--    `delete_my_account`) : elle appelle la nouvelle et jette le bilan.
--
-- DROITS : `efface_mes_donnees_avec_bilan`, `execute` à `authenticated` seul ; `efface_mes_donnees`, inchangés
-- (réécrits ici, comme ils étaient).
--
-- COMPATIBLE avec l'appli en ligne : une fonction neuve ; `efface_mes_donnees()` garde sa forme et ajoute l'avis.
--
-- RETOUR ARRIÈRE (d'abord `DELETE /api/v1/me` d'avant, qui appelle `efface_mes_donnees()`) :
--   recréer `public.efface_mes_donnees()` avec le corps de 0171 (mêmes droits), puis
--   drop function public.efface_mes_donnees_avec_bilan();
--   les avis déjà en file partent ou échoient seuls.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. L'effacement, avec son bilan ─────────────────────────────────────────
create or replace function public.efface_mes_donnees_avec_bilan()
returns table (restant_id uuid, partant_first_name text, seule boolean)
language plpgsql
volatile
security definer
set search_path = ''
as $$
declare
  v_uid uuid := auth.uid();
  v_hh uuid;
  v_hh_sous_verrou uuid;
  v_prenom text;
  v_restant uuid;
  v_existait boolean;
begin
  if v_uid is null then
    raise exception 'non authentifié' using errcode = 'insufficient_privilege';
  end if;
  select p.household_id into v_hh from public.user_profile p where p.id = v_uid;

  -- L'ordre des verrous de `efface_mes_donnees` (0171) : le foyer, l'invitation du foyer, la personne.
  perform public.verrou_du_foyer(v_hh);
  if v_hh is not null then
    perform pg_catalog.pg_advisory_xact_lock(pg_catalog.hashtext('invitation'), pg_catalog.hashtext(v_hh::text));
  end if;
  perform private.verrouille_la_personne(v_uid);
  -- Le foyer lu avant les verrous doit être celui d'après : sinon un autre ordre de verrous se serait formé.
  select p.household_id, p.display_name into v_hh_sous_verrou, v_prenom from public.user_profile p where p.id = v_uid;
  if v_hh is distinct from v_hh_sous_verrou then
    raise exception 'Le foyer de la personne a changé pendant son effacement.' using errcode = '40001';
  end if;

  if v_hh is not null then
    select p.id into v_restant
      from public.user_profile p
     where p.household_id = v_hh and p.id <> v_uid
     order by p.role = 'owner' desc, p.created_at, p.id
     limit 1;
  end if;

  perform private.revoque_les_liens_de(v_uid);
  v_existait := private.sort_du_foyer(v_uid);
  perform private.efface_le_compte(v_uid, v_existait);
  perform private.efface_les_mails_de(v_uid);

  if v_restant is not null then
    perform private.met_en_file(
      'depart_de_l_autre', v_restant, '{}', pg_catalog.jsonb_build_object('prenom_parti', v_prenom),
      pg_catalog.gen_random_uuid()::text, pg_catalog.now() + interval '7 days');
  end if;

  return query select v_restant, v_prenom, case when v_hh is not null then v_restant is null end;
end;
$$;
comment on function public.efface_mes_donnees_avec_bilan() is
  'Efface les données de la personne appelante comme efface_mes_donnees(), met en file l''avis de départ pour la personne restée, et rend le bilan sans adresse. Exécutable par authenticated seul.';
revoke all on function public.efface_mes_donnees_avec_bilan()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.efface_mes_donnees_avec_bilan() to authenticated;

-- ── 2. L'ancienne, pour `delete_my_account` ─────────────────────────────────
create or replace function public.efface_mes_donnees()
returns void
language plpgsql
volatile
security definer
set search_path = ''
as $$
begin
  perform public.efface_mes_donnees_avec_bilan();
end;
$$;
comment on function public.efface_mes_donnees() is
  'Efface les données de la personne appelante (foyer, charges, liens, sessions, clés, codes) SANS supprimer son compte Auth, qu''elle inscrit dans compte_a_supprimer ; met en file l''avis de départ pour la personne restée. Idempotente. Exécutable par authenticated seul.';
revoke all on function public.efface_mes_donnees()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.efface_mes_donnees() to authenticated;
