-- ═══════════════════════════════════════════════════════════════════════════
-- 0521 · LE RETRAIT DU MOT DE PASSE (0.4bis S15 ; spec § 4)
--
-- La connexion se fait par un code reçu par mail (0149) ou par une clé d'accès (0154) ; les routes du mot de passe
-- sont parties (S3, S7, S11, S13). Plus rien n'appelle ce qui suit, qui part :
--  - la vérification : `public.verifie_mot_de_passe`, `public.verifie_mot_de_passe_de`,
--    `private.mot_de_passe_correspond` (0137, 0150) ;
--  - le changement : `public/private.fait_tourner_et_ferme_les_autres`, `public.confirme_le_changement_de_mot_de_passe`
--    et `private.ferme_les_autres_sessions`, qu'elles seules appelaient (0141, 0148) ; `ferme_les_autres_appareils`
--    (0140, 0148) reste la seule fermeture des autres sessions ;
--  - la réinitialisation : `public.cree_reinitialisation`, la table `public.password_reset`, sa purge
--    `private.purge_password_reset` et le job `password-reset-purge` (0146), `public/private.prend_un_creneau_reinit`
--    et le scope `reset` de `login_throttle` (0138), après l'effacement de ses lignes ;
--  - l'invitation sans adresse : `public/private.cree_invitation` (0142), `public.mes_invitations`,
--    `public.revoque_invitation` (0143), `public.etat_invitation`, `public.compte_pour_email` (0144) ;
--    `cree_invitation_par_mail`, `liste_les_invitations` et `retire_une_invitation` les remplacent ;
--  - `public/private.cree_session` (0139, 0148) : `ouvre_la_session` (0149) porte son corps, et 0149 annonçait ce
--    retrait.
-- RESTENT : `reprise_en_cours`, `reserve_reprise` et `libere_reprise` (S13 sérialise deux liens vers la même
-- adresse), `compte_pour_invitation` (les fonctions Edge), `user_profile.password_set` et les hachages
-- d'`auth.users` (l'appli en ligne les lit : contraction à J+2), les types d'événement du journal (l'historique).
--
-- COMPATIBLE avec l'appli en ligne : ni le front en ligne, ni les fonctions Edge, ni l'API déployée n'appellent ce qui
-- part (recherche dans les trois dépôts ; l'API n'appelle plus `cree_session` depuis #199, le 2 décembre, et le
-- `main` d'avant cette migration n'a plus de chemin vivant vers ce qui part) ; le registre de l'export ne lisait pas
-- `password_reset`. Le CHECK des scopes se resserre sur une valeur que plus rien n'écrit.
--
-- DROITS : rien n'est créé ; les objets partent avec leurs droits.
--
-- RETOUR ARRIÈRE : rejouer, dans cet ordre, la dernière définition de chaque objet avec ses `revoke` et ses `grant` :
-- 0137 (§ 1 à 3) puis le `revoke` de 0150 sur `verifie_mot_de_passe` ; `prend_un_creneau_reinit` de 0138 ; 0139
-- (`cree_session`, public et privée) puis le corps de `private.cree_session` de 0148 ; 0141 puis les corps de 0148 ;
-- 0142 (`cree_invitation`) ; 0143 (`mes_invitations`, `revoque_invitation`) ; 0144 (`etat_invitation`,
-- `compte_pour_email`) ; 0146 entier (table, fonctions, job). Le scope revient en lisant la contrainte comme
-- ci-dessous et en y ajoutant 'reset'. Les liens de réinitialisation et les compteurs `reset` effacés ne reviennent
-- pas : plus rien ne les écrivait depuis S3, ils étaient tous échus.
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. La vérification et le changement ─────────────────────────────────────
drop function public.verifie_mot_de_passe(text, text);
drop function public.verifie_mot_de_passe_de(uuid, text);
drop function private.mot_de_passe_correspond(text, text);
drop function public.fait_tourner_et_ferme_les_autres(bytea, bytea);
drop function private.fait_tourner_et_ferme_les_autres(bytea, bytea, timestamptz);
drop function public.confirme_le_changement_de_mot_de_passe(uuid, uuid, text);
drop function private.ferme_les_autres_sessions(uuid, uuid, timestamptz);

-- ── 2. La réinitialisation ──────────────────────────────────────────────────
-- Comme sa planification (0146) : sans `pg_cron`, il n'y a pas de job à retirer.
do $migration$
begin
  if exists (select 1 from pg_catalog.pg_extension where extname = 'pg_cron') then
    perform cron.unschedule(j.jobid) from cron.job j where j.jobname = 'password-reset-purge';
  end if;
end $migration$;

drop function private.purge_password_reset(timestamptz, integer);
drop function public.cree_reinitialisation(text, bytea);
drop table public.password_reset;
drop function public.prend_un_creneau_reinit(bytea, integer, integer);
drop function private.prend_un_creneau_reinit(bytea, integer, integer, timestamptz);

delete from public.login_throttle where scope = 'reset';

-- La liste des scopes est LUE puis privée de 'reset' (comme 0252 l'élargit) : une migration voisine qui en ajoute
-- un ne le perd pas.
do $migration$
declare
  v_definition text;
  v_scopes text[];
begin
  select pg_catalog.pg_get_constraintdef(c.oid) into strict v_definition
    from pg_catalog.pg_constraint c
   where c.conrelid = 'public.login_throttle'::regclass and c.conname = 'login_throttle_scope_check';
  select pg_catalog.array_agg(t.m[1] order by t.n) into v_scopes
    from pg_catalog.regexp_matches(v_definition, '''([a-z_]+)''::text', 'g') with ordinality as t (m, n);
  -- Un scope que le motif ne lirait pas serait retiré de la contrainte en silence : on s'arrête plutôt.
  if pg_catalog.cardinality(v_scopes) is distinct from
     (select pg_catalog.count(*) from pg_catalog.regexp_matches(v_definition, '''::text', 'g'))::int then
    raise exception 'login_throttle_scope_check : un scope n''a pas été lu';
  end if;
  if 'reset' = any (v_scopes) then
    execute pg_catalog.format(
      'alter table public.login_throttle drop constraint login_throttle_scope_check,'
      ' add constraint login_throttle_scope_check check (scope in (%s)) not valid',
      (select pg_catalog.string_agg(pg_catalog.quote_literal(t), ', ' order by o)
         from pg_catalog.unnest(v_scopes) with ordinality as s (t, o)
        where t <> 'reset'));
    alter table public.login_throttle validate constraint login_throttle_scope_check;
  end if;
end $migration$;

-- ── 3. L'invitation sans adresse ────────────────────────────────────────────
drop function public.cree_invitation(bytea);
drop function private.cree_invitation(uuid, bytea, timestamptz);
drop function public.mes_invitations(integer, timestamptz, uuid);
drop function public.revoque_invitation(uuid);
drop function public.etat_invitation(bytea);
drop function public.compte_pour_email(text);

-- ── 4. La création de session d'avant le code ───────────────────────────────
drop function public.cree_session(uuid, bytea, text, text, bytea);
drop function private.cree_session(uuid, bytea, text, text, bytea, timestamptz);
