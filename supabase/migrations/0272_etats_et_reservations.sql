-- ═══════════════════════════════════════════════════════════════════════════
-- 0272 · LES ÉTATS D'UNE PART, SES RÉSERVATIONS, « SORS… » (plan Semaine et Frigo, W5, MS2 ; spec § 4.3 à § 4.6)
--
-- Une seule définition de chaque règle, que la semaine, le frigo, la tuile, les gestes, le placement et les rappels
-- appelleront : l'état et le mot d'urgence d'une part (en jours de Paris), la fin d'un repas (midi à 15 h, soir à minuit,
-- D17), le verrou d'un repas (celui de `note_un_repas` d'« Aujourd'hui »), qui peut voir les valeurs de qui (D13), les
-- parts réservées, les parts à jeter encore liées à leur repas (B2), les parts à sortir la veille dès 17 h et celles du
-- dernier jour. Toutes reçoivent l'instant (`p_now`) ou le jour : aucune ne lit d'horloge.
--
-- COMPATIBLE avec l'appli en ligne : fonctions neuves, en lecture seule (sauf le verrou), fermées à tout rôle.
--
-- Retour arrière :
--   drop function private.parts_a_manger_aujourdhui(uuid, timestamptz), private.parts_a_sortir(uuid, timestamptz),
--     private.parts_a_jeter_liees(uuid, timestamptz), private.parts_reservees(uuid, timestamptz),
--     private.peut_voir_les_valeurs_de(uuid), private.verrouille_le_repas(uuid, date, text), private.fin_du_repas(date, text),
--     private.urgence_de_la_part(text, text, date, date), private.etat_de_la_part(text, text, date, date);
-- ═══════════════════════════════════════════════════════════════════════════
set local lock_timeout = '3s';
set local statement_timeout = '30s';

-- Une part passe « à jeter » à 0 h (Paris) le jour de sa date.
create function private.etat_de_la_part(p_location text, p_state text, p_due_on date, p_today date)
returns text language sql immutable parallel safe set search_path = pg_catalog as $$
  select case
    when p_state = 'mangee' then 'eaten'
    when p_state = 'jetee' then 'discarded'
    when p_due_on <= p_today then 'to_discard'
    when p_state = 'decongelee' then 'taken_out'
    when p_location = 'congelateur' then 'freezer'
    else 'fridge' end
$$;

-- Le tableau du § 4.3, mot pour mot. N = la date moins aujourd'hui : les jours qui restent, aujourd'hui compris. Une part
-- mangée ou jetée n'a plus de mot.
create function private.urgence_de_la_part(p_location text, p_state text, p_due_on date, p_today date)
returns jsonb language sql immutable parallel safe set search_path = pg_catalog as $$
  select case
    when p_state in ('mangee', 'jetee') then null
    when n <= 0 then jsonb_build_object('code', 'to_discard', 'since', p_due_on)
    when p_state = 'decongelee' and n = 2 then jsonb_build_object('code', 'taken_out_today')
    when p_state = 'decongelee' and n = 1 then jsonb_build_object('code', 'taken_out_yesterday')
    when p_location = 'congelateur' and n > 7 then jsonb_build_object('code', 'freezer_until', 'until', p_due_on)
    when p_location = 'congelateur' then jsonb_build_object('code', 'finish_within', 'days', n)
    when n >= 3 then jsonb_build_object('code', 'days_left', 'days', n)
    when n = 2 then jsonb_build_object('code', 'last_day_tomorrow')
    else jsonb_build_object('code', 'eat_today') end
  from (select p_due_on - p_today as n) j
$$;

-- D17 : un repas est passé à la bascule de l'accueil, le midi à 15 h, le soir à minuit (le jour change), heure de Paris.
-- `timestamp` explicite avant `at time zone` : sur un `date`, Postgres prendrait le fuseau de la session.
create function private.fin_du_repas(p_day date, p_meal text) returns timestamptz
language sql immutable parallel safe set search_path = pg_catalog as $$
  select case p_meal when 'dejeuner' then (p_day + time '15:00') at time zone 'Europe/Paris'
                     when 'diner' then (p_day + 1)::timestamp at time zone 'Europe/Paris' end
$$;

-- La clé de `note_un_repas` d'« Aujourd'hui », à l'identique : deux téléphones sur le même repas, l'un par « Aujourd'hui »,
-- l'autre par la semaine, s'attendent. Pris AVANT les parts. `to_char` plutôt que `date::text`, qui suit le `DateStyle`.
create function private.verrouille_le_repas(p_person uuid, p_day date, p_meal text) returns void
language sql volatile set search_path = pg_catalog as $$
  select pg_advisory_xact_lock(hashtext('repas'), hashtext(p_person::text || to_char(p_day, 'YYYY-MM-DD') || p_meal))
$$;

-- D13 : la personne connectée lit les valeurs d'une personne de SON foyer, jamais d'un autre ; sans connexion, de personne.
create function private.peut_voir_les_valeurs_de(p_person uuid) returns boolean
language sql stable security definer set search_path = public, pg_temp as $$
  select coalesce(p_person = auth.uid(), false)
      or exists (select 1 from public.user_profile moi join public.user_profile autre on autre.household_id = moi.household_id
                  where moi.id = auth.uid() and autre.id = p_person)
$$;

-- Une part est RÉSERVÉE par un repas (midi ou soir) prévu qui la porte, tant qu'elle est bonne et que le repas n'est pas
-- libéré : un repas passé et pas noté la garde jusqu'à la fin du lendemain (règle 2). Une case « pas là » ne porte jamais
-- de part (0271). Une part dont le repas a été noté « autre chose » ou « rien » et dont personne n'a décidé le devenir
-- reste réservée sans limite de jour (D20), sauf si une case la porte depuis : la ligne d'attente est alors périmée.
-- Une ligne par réservation : une part que l'ancienne appli a posée sur deux cases y est deux fois.
create function private.parts_reservees(p_household uuid, p_now timestamptz)
returns table (portion_id uuid, slot_id uuid, person_id uuid, day date, meal text)
language sql stable set search_path = public, pg_temp as $$
  select s.portion_id, s.id, s.user_profile_id, s.day, s.meal
    from public.meal_slot s
    join public.portion p on p.id = s.portion_id
   where s.household_id = p_household
     and s.state = 'prevu' and s.meal in ('dejeuner', 'diner')
     and p.state in ('au_frais', 'decongelee') and p.due_on > private.jour_de_paris(p_now)
     and s.day >= private.jour_de_paris(p_now) - 1
  union all
  select f.portion_id, null, f.person_id, f.day, f.meal
    from public.part_fate_pending f
    join public.portion p on p.id = f.portion_id
   where f.household_id = p_household
     and p.state in ('au_frais', 'decongelee') and p.due_on > private.jour_de_paris(p_now)
     and not exists (select 1 from public.meal_slot s where s.portion_id = f.portion_id)
$$;

-- B2 : une part « à jeter » portée par un repas prévu, passé et pas noté y reste LIÉE (« Tu l'as mangée mercredi soir ? »)
-- jusqu'à la fin de la fenêtre de rattrapage, 7 jours après le repas. « Je ne sais plus » ne délie rien.
create function private.parts_a_jeter_liees(p_household uuid, p_now timestamptz)
returns table (portion_id uuid, slot_id uuid, person_id uuid, day date, meal text)
language sql stable set search_path = public, pg_temp as $$
  select s.portion_id, s.id, s.user_profile_id, s.day, s.meal
    from public.meal_slot s
    join public.portion p on p.id = s.portion_id
   where s.household_id = p_household
     and s.state = 'prevu' and s.meal in ('dejeuner', 'diner')
     and p.state in ('au_frais', 'decongelee') and p.due_on <= private.jour_de_paris(p_now)
     and private.fin_du_repas(s.day, s.meal) <= p_now
     and s.day >= private.jour_de_paris(p_now) - 7
$$;

-- § 4.6 : une part congelée (jamais sortie) réservée par un repas de demain est à sortir la veille, de 17 h à minuit. À N = 1
-- elle ne peut plus être sortie à temps : elle n'est pas à sortir. Chaque part une fois, pour son premier repas.
create function private.parts_a_sortir(p_household uuid, p_now timestamptz)
returns table (portion_id uuid, dish_id uuid, day date, meal text)
language sql stable set search_path = public, pg_temp as $$
  select distinct on (r.portion_id) r.portion_id, p.dish_id, r.day, r.meal
    from private.parts_reservees(p_household, p_now) r
    join public.portion p on p.id = r.portion_id
   where p.location = 'congelateur' and p.state = 'au_frais'
     and r.day = private.jour_de_paris(p_now) + 1
     and (p_now at time zone 'Europe/Paris')::time >= time '17:00'
     and p.due_on >= private.jour_de_paris(p_now) + 2
   order by r.portion_id, private.fin_du_repas(r.day, r.meal)
$$;

-- La bulle « à manger aujourd'hui » et le rappel « Dernier jour » : les parts bonnes du frigo dont c'est le dernier jour
-- (N = 1) et qu'aucun repas d'aujourd'hui encore à venir ne porte.
create function private.parts_a_manger_aujourdhui(p_household uuid, p_now timestamptz)
returns table (portion_id uuid, dish_id uuid)
language sql stable set search_path = public, pg_temp as $$
  select p.id, p.dish_id
    from public.portion p
   where p.household_id = p_household
     and p.location = 'frigo' and p.state in ('au_frais', 'decongelee')
     and p.due_on = private.jour_de_paris(p_now) + 1
     and not exists (select 1 from private.parts_reservees(p_household, p_now) r
                      where r.portion_id = p.id and r.slot_id is not null
                        and r.day = private.jour_de_paris(p_now) and private.fin_du_repas(r.day, r.meal) > p_now)
$$;

revoke all on function private.etat_de_la_part(text, text, date, date), private.urgence_de_la_part(text, text, date, date),
  private.fin_du_repas(date, text), private.verrouille_le_repas(uuid, date, text), private.peut_voir_les_valeurs_de(uuid),
  private.parts_reservees(uuid, timestamptz), private.parts_a_jeter_liees(uuid, timestamptz),
  private.parts_a_sortir(uuid, timestamptz), private.parts_a_manger_aujourdhui(uuid, timestamptz)
  from public, anon, authenticated, service_role, popote_api, popote_internal;
