-- ═══════════════════════════════════════════════════════════════════════════
-- 0307 · L'ÉTAT DES RÉGLAGES EN UNE LECTURE (plan Foyer et réglages, G23a, migration GM10 ; R1)
--
-- `public.etat_des_reglages(p_session)` rend en une instruction ce que l'écran des réglages affiche : la
-- personne (prénom, couleur), le foyer (membres, nom choisi, places libres), la ligne d'état des six cartes et
-- leurs points (`dots.to_set` : « À régler », point jaune ; `dots.green` : un bug réparé pas encore vu). La session
-- vient de la requête : sans elle, la carte des notifications ne saurait pas dire « cet appareil ». Pas de paramètre
-- d'horloge (B19 : une personne ne choisit pas sa date) : l'assemblage lit `public.maintenant()` une fois.
--
-- Chaque carte vient d'un fournisseur `private.carte_*`, remplaçable seul (la carte Popote, G18, viendra ainsi).
-- Chacun cadre lui-même `auth.uid()` et `public.current_household()`, jamais un identifiant reçu : aucun ne peut
-- lire pour une autre personne, même appelé à tort. `security definer` pour l'assemblage seul : `push_subscription`,
-- `login_session` et `bug_report` ne se lisent pas par `authenticated` ; les fournisseurs sont `invoker` et n'ont
-- aucun droit, ils ne s'exécutent que sous le propriétaire, depuis l'assemblage.
--
-- Sans foyer (30 jours après un départ), `household` est nul et seules les cartes `notifications` et `help`
-- existent ; `person` reste, ses deux champs nuls (le profil part avec le foyer). Les notifications comptent les
-- abonnements des sessions actives à l'horloge réelle, comme `public.mon_etat_d_appareil` (une session expire en
-- temps réel, pas à l'heure de Popote). La carte Popote est nulle jusqu'à G18 (la limite de l'IA, `ia_limite`).
--
-- DROITS : `public.etat_des_reglages`, `authenticated` seul ; les six fournisseurs, aucun rôle.
-- COMPATIBLE avec l'appli en ligne : sept fonctions neuves, rien d'autre ne change.
-- RETOUR ARRIÈRE :
--   drop function public.etat_des_reglages(uuid), private.carte_objectifs(timestamptz),
--     private.carte_notifications(uuid), private.carte_cuisine(), private.carte_foyer(),
--     private.carte_popote(timestamptz), private.carte_aide();
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '5s';
set local statement_timeout = '30s';

-- ── 1. Les fournisseurs : une carte chacun, nulle quand elle n'a pas lieu d'être ────────────────────────────
-- Les dernières valeurs enregistrées, celles en attente comprises, et le jour d'effet de celles-ci : la carte dit
-- « 2 200 kcal · 160 g dès demain ».
create function private.carte_objectifs(p_now timestamptz)
returns jsonb
language sql stable security invoker set search_path = '' as $$
  with moi as (
    select auth.uid() as person, public.current_household() as household, private.jour_de_paris(p_now) as day
  ), derniers as (
    select coalesce(a.energy_kcal, v.energy_kcal) as energy_kcal, coalesce(a.protein_g, v.protein_g) as protein_g,
           private.jour_de_paris(a.valid_from) as pending_from
      from moi
      left join lateral private.objectif_en_attente(moi.person, moi.household, moi.day) a on true
      left join lateral private.objectif_en_vigueur(moi.person, moi.household, moi.day) v on true
  )
  select jsonb_build_object(
           'state', case when d.energy_kcal is null then 'to_set' else 'set' end,
           'energy_kcal', round(d.energy_kcal)::int,
           'protein_g', round(d.protein_g)::int,
           'pending', case when d.pending_from is not null then jsonb_build_object('effective_from', d.pending_from) end)
    from moi cross join derniers d
   where moi.household is not null
$$;

create function private.carte_notifications(p_session uuid)
returns jsonb
language sql stable security invoker set search_path = '' as $$
  with actifs as (
    select ps.session_id
      from public.push_subscription ps
      join public.login_session s on s.id = ps.session_id and s.person_id = ps.person_id
     where ps.person_id = auth.uid()
       and s.revoked_at is null
       and s.expires_at > pg_catalog.now()
       and s.absolute_expires_at > pg_catalog.now()
  )
  select jsonb_build_object(
           'state', case when bool_or(a.session_id = p_session) then 'this_device'
                         when count(*) > 0 then 'other_device'
                         else 'off' end,
           'devices_activated', count(*))
    from actifs a
$$;

-- Réglée dès sa première écriture (la ligne `household_kitchen` naît avec elle) ; les codes des appareils dans
-- l'ordre du code, le complément par son nom.
create function private.carte_cuisine()
returns jsonb
language sql stable security invoker set search_path = '' as $$
  select jsonb_build_object(
           'state', case when k.household_id is null then 'to_set' else 'set' end,
           'appliances', coalesce((select jsonb_agg(ha.appliance_code order by ha.appliance_code)
                                     from public.household_appliance ha
                                    where ha.household_id = k.household_id), '[]'::jsonb),
           'supplement', (select jsonb_build_object('name', al.label)
                            from public.aliment al
                           where al.id = k.supplement_food_id))
    from (select public.current_household() as household) moi
    left join public.household_kitchen k on k.household_id = moi.household
   where moi.household is not null
$$;

create function private.carte_foyer()
returns jsonb
language sql stable security invoker set search_path = '' as $$
  select jsonb_build_object('state', case when count(p.id) < public.places_du_foyer() then 'alone' else 'two' end)
    from (select public.current_household() as household) moi
    left join public.user_profile p on p.household_id = moi.household
   where moi.household is not null
   group by moi.household
$$;

-- Provisoire jusqu'à G18 : la limite de l'IA (`ia_limite`, plan IA) n'existe pas encore. G18 la remplace seule.
create function private.carte_popote(p_now timestamptz)
returns jsonb
language sql stable security invoker set search_path = '' as $$
  select null::jsonb
$$;

-- Les signalements de la personne, qu'elle ait un foyer ou non : ouverts (reçus ou vus) et réparés pas encore vus.
create function private.carte_aide()
returns jsonb
language sql stable security invoker set search_path = '' as $$
  select jsonb_build_object(
           'open_reports', count(*) filter (where r.state in ('received', 'seen')),
           'fixed_unseen', count(*) filter (where r.state = 'fixed' and r.fixed_seen_at is null))
    from public.bug_report r
   where r.person_id = auth.uid()
$$;

-- ── 2. L'assemblage ─────────────────────────────────────────────────────────────────────────────────────────
create function public.etat_des_reglages(p_session uuid)
returns jsonb
language plpgsql stable security definer set search_path = '' as $$
declare
  v_person uuid := auth.uid();
  v_household uuid := public.current_household();
  v_now timestamptz := public.maintenant();
begin
  if v_person is null then
    raise exception 'Aucune personne dans ce contexte.' using errcode = 'invalid_authorization_specification';
  end if;
  if p_session is null then
    raise exception 'La session est obligatoire.' using errcode = 'invalid_parameter_value';
  end if;
  return (
    with cartes as (
      select jsonb_build_object(
               'goals', private.carte_objectifs(v_now),
               'notifications', private.carte_notifications(p_session),
               'kitchen', private.carte_cuisine(),
               'household', private.carte_foyer(),
               'popote', case when v_household is not null then private.carte_popote(v_now) end,
               'help', private.carte_aide()) as c
    ), membres as (
      select jsonb_agg(jsonb_build_object('first_name', nullif(btrim(p.display_name), ''),
                                          'color_slot', p.color_slot,
                                          'is_me', p.id = v_person)
                       order by (p.role = 'owner') desc, p.created_at, p.id) as liste,
             count(*) as nombre
        from public.user_profile p
       where p.household_id = v_household
    )
    select jsonb_build_object(
             'person', jsonb_build_object('first_name', (select nullif(btrim(p.display_name), '')
                                                           from public.user_profile p where p.id = v_person),
                                          'color_slot', (select p.color_slot
                                                           from public.user_profile p where p.id = v_person)),
             'household', (select jsonb_build_object('members', m.liste,
                                                     'custom_name', h.custom_name,
                                                     'seats_free', greatest(public.places_du_foyer() - m.nombre, 0))
                             from public.household h where h.id = v_household),
             'cards', cartes.c,
             'dots', jsonb_build_object(
               'to_set', coalesce((select jsonb_agg(carte.cle order by carte.rang)
                                     from (values (1, 'goals'), (2, 'kitchen')) carte (rang, cle)
                                    where cartes.c -> carte.cle ->> 'state' = 'to_set'), '[]'::jsonb),
               'green', case when (cartes.c -> 'help' ->> 'fixed_unseen')::int > 0
                             then '["help"]'::jsonb else '[]'::jsonb end))
      from cartes cross join membres m
  );
end $$;
comment on function public.etat_des_reglages(uuid) is
  'L''état de l''écran des réglages (R1) : la personne, le foyer, six cartes et leurs points. authenticated seul.';

revoke all on function public.etat_des_reglages(uuid), private.carte_objectifs(timestamptz),
  private.carte_notifications(uuid), private.carte_cuisine(), private.carte_foyer(),
  private.carte_popote(timestamptz), private.carte_aide()
  from public, anon, authenticated, service_role, popote_api, popote_internal;
grant execute on function public.etat_des_reglages(uuid) to authenticated;
