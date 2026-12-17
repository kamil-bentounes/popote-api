-- ═══════════════════════════════════════════════════════════════════════════
-- 0935 · LE LIEN D'INVITATION DIT LA COULEUR DE L'HÔTE (défaut verif-monde-foyer, tour 3)
--
-- Sur /invitation, l'avatar de l'hôte prenait la première couleur et celui de l'invitée la deuxième, écrites en dur :
-- Sam, en Menthe, apparaissait en Jaune, et Léa, qui recevra le Jaune, en Menthe. L'écran n'avait pas la couleur de
-- l'hôte : `public.ouvre_une_invitation` la rend désormais (`host_color_slot`), aux mêmes conditions que son prénom
-- (lien valide, ou échu depuis moins de sept jours). L'invitée prend la première place libre (R-C9), que l'écran
-- déduit de celle de l'hôte.
--
-- Corps de 0161 § 7 ; seule la colonne ajoutée change (en dernier : les lectures par position restent justes).
--
-- DROITS : inchangés, à `popote_api` et `service_role`.
-- COMPATIBLE avec l'appli en ligne : l'API en ligne nomme les colonnes qu'elle lit ; une colonne de plus ne la gêne pas.
-- RETOUR ARRIÈRE : recréer la fonction de 0161 (§ 7) après
--   drop function public.ouvre_une_invitation(bytea);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

drop function public.ouvre_une_invitation(bytea);

/* Dit l'état du lien et pose `opened_at` au premier passage valide (jamais pour un lien échu, utilisé ou révoqué).
   Le prénom et la couleur de l'hôte ne sont rendus que pour un lien valide ou échu depuis moins de sept jours
   (« {Hôte} reçoit ta demande ») ; jamais l'adresse. Un jeton inconnu rend `inconnue` et rien d'autre. */
create function public.ouvre_une_invitation(p_hash bytea)
returns table (
  etat text, host_first_name text, invited_first_name text, expires_at timestamptz, delivered_by_host boolean,
  host_color_slot smallint
)
language plpgsql
volatile
security definer
set search_path = ''
as $$
begin
  update public.invite_link l
     set opened_at = pg_catalog.now()
   where l.token_hash = p_hash and l.opened_at is null
     and l.accepted_at is null and l.revoked_at is null and l.expires_at > pg_catalog.now();
  return query
  select e.etat, case when e.montre_l_hote then nullif(pg_catalog.btrim(p.display_name), '') end,
         e.invited_first_name, e.expires_at, e.delivered_by_host,
         case when e.montre_l_hote then p.color_slot end
    from (
      select case
               when l.accepted_at is not null then 'utilisee'
               when l.revoked_at is not null then 'revoquee'
               when l.expires_at <= pg_catalog.now() then 'expiree'
               else 'valide'
             end as etat,
             (l.accepted_at is null and l.revoked_at is null
              and l.expires_at + interval '7 days' > pg_catalog.now()) as montre_l_hote,
             l.created_by, l.invited_first_name, l.expires_at, l.delivered_by_host
        from public.invite_link l
       where l.token_hash = p_hash
    ) e
    left join public.user_profile p on p.id = e.created_by
  union all
  select 'inconnue', null, null, null::timestamptz, false, null::smallint
   where not exists (select 1 from public.invite_link l2 where l2.token_hash = p_hash);
end;
$$;
comment on function public.ouvre_une_invitation(bytea) is
  'État d''un lien par l''empreinte de son jeton, les prénoms, la couleur de l''hôte et delivered_by_host ; pose opened_at au premier passage valide. popote_api et service_role.';
revoke all on function public.ouvre_une_invitation(bytea)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.ouvre_une_invitation(bytea) to popote_api, service_role;
