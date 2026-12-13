/**
 * La disponibilité de Popote (X1) et la limite de l'assistant (`public.ia_limite()`, P9), migration 0323.
 *
 * Chaque cas pose sa chaîne de `repondre_directe`, ses compteurs et ses réglages dans une transaction défaite à la
 * fin, en superutilisateur, puis lit comme la personne (`authenticated`) : la pile locale sert à d'autres bancs, et
 * rien n'y reste. Les maillons ont des noms à eux (`…/essai-…`) : aucun compteur partagé n'est touché.
 */
import { randomUUID } from 'node:crypto'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { connexion, URL_PG_ADMIN } from './helpers/pg'

// Un mercredi d'hiver à Paris (UTC+1) : le jour payant va du 10 à 6 h au 11 à 6 h, le mois du 1er mars à 6 h au
// 1er avril à 6 h (UTC+2 alors).
const SOIR = '2027-03-10T19:00:00+01:00'
const FIN_DU_JOUR = '2027-03-11T05:00:00.000Z'
const FIN_DU_MOIS = '2027-04-01T04:00:00.000Z'
const PAYANT = 10_000

const essai = randomUUID().slice(0, 8)
const GRATUIT = `groq/essai-${essai}`
const REDUIT = `cloudflare/essai-${essai}`
const PAYE = `gemini_payant/essai-${essai}`
const GEMINI_GRATUIT = `gemini_gratuit/essai-${essai}`

let admin: pg.Client
const foyers: string[] = []
const comptes: string[] = []

type Personne = { id: string; foyer: string }

async function compte(): Promise<string> {
  const id = randomUUID()
  await admin.query(
    `insert into auth.users (instance_id, id, aud, role, email, email_confirmed_at, created_at, updated_at)
     values ('00000000-0000-0000-0000-000000000000', $1, 'authenticated', 'authenticated', $2, now(), now(), now())`,
    [id, `${id.slice(0, 12)}@test.local`])
  comptes.push(id)
  return id
}

async function foyer(): Promise<{ sam: Personne; lea: Personne }> {
  const id = randomUUID()
  await admin.query('insert into public.household (id, name) values ($1, $2)', [id, `dispo-${id.slice(0, 8)}`])
  foyers.push(id)
  const membre = async (nom: string) => {
    const personne = await compte()
    await admin.query('insert into public.user_profile (id, household_id, display_name) values ($1, $2, $3)',
      [personne, id, `${nom}-${personne.slice(0, 6)}`])
    return { id: personne, foyer: id }
  }
  return { sam: await membre('sam'), lea: await membre('lea') }
}

type Maillon = {
  maillon: string
  payant?: boolean
  reduit?: boolean
  unites?: Record<string, number>
  requises?: string[]
  sante?: string[] | null
}

/** La chaîne de `repondre_directe`, telle que l'API la publie depuis 0322. */
function chaine(...maillons: Maillon[]): string {
  const lignes = maillons.map((m, index) => `('repondre_directe', ${index + 1}, '${m.maillon}', ${
    m.reduit ? `'reduit'` : `'equivalent'`}, null, ${m.payant ? PAYANT : 0}, true, ${m.reduit ?? false}, '${
    JSON.stringify(m.unites ?? { requests: 1, tokens: 22500 })}', '{${(m.requises ?? []).join(',')}}', ${
    m.sante === undefined ? `'{}'` : m.sante === null ? 'null' : `'{${m.sante.join(',')}}'`})`)
  return `delete from public.ia_chaine_maillon where tache = 'repondre_directe';
    insert into public.ia_chaine_maillon (tache, rang, maillon, niveau, variante, pire_cas_microusd, selectionnable,
      reduit, pire_cas_unites, lignes_requises, lignes_sante) values ${lignes.join(', ')};`
}

const reglage = (cle: string, valeur: unknown) => `
  insert into public.instance_setting (key, value) values ('${cle}', '${JSON.stringify(valeur)}')
  on conflict (key) do update set value = excluded.value;`
// Le payant ouvert : un solde, et le plafond global du mois tenu ici, que d'autres bancs (`ia-quota`) posent bas
// pendant que ceux-ci tournent.
const PAYANT_OUVERT = reglage('ia_solde_prepaye_microusd', { amount: 50_000_000 })
  + reglage('llm_global_monthly_cap_eur', { amount: 1000 }) + `
  update public.ia_quota q set consomme_microusd = 0, reserve_microusd = 0
    from private.ia_fenetres('${SOIR}') f
   where q.portee = 'global_mois' and q.household_id is null and q.debut = f.debut_mois;`

const quota = (portee: 'foyer_jour' | 'foyer_mois' | 'global_mois', foyerId: string, consomme: number, instant = SOIR) => `
  insert into public.ia_quota (portee, household_id, debut, consomme_microusd)
  select '${portee}', ${portee === 'global_mois' ? 'null' : `'${foyerId}'::uuid`},
         ${portee === 'foyer_jour' ? 'f.debut_jour' : 'f.debut_mois'}, ${consomme}
    from private.ia_fenetres('${instant}') f
  on conflict do nothing;
  update public.ia_quota q set consomme_microusd = ${consomme}
    from private.ia_fenetres('${instant}') f
   where q.portee = '${portee}' and q.household_id is not distinct from ${
     portee === 'global_mois' ? 'null' : `'${foyerId}'::uuid`}
     and q.debut = ${portee === 'foyer_jour' ? 'f.debut_jour' : 'f.debut_mois'};`

const etat = (maillon: string, valeur: 'repos' | 'epuise' | 'retire', jusqu?: string) => `
  insert into public.ia_maillon_etat (maillon, etat, jusqu_a, motif, depuis)
  values ('${maillon}', '${valeur}', ${jusqu ? `'${jusqu}'` : 'null'}, 'essai', '${SOIR}');`

const allergie = `
  create or replace function private.allergies_du_foyer(p_household uuid) returns table (allergen text)
  language sql stable set search_path = '' as $$ select 'arachide'::text $$;`

type Limite = {
  available: boolean
  mode: string
  cause: string | null
  back_at: Date | null
  remaining_day_pct: number | null
  remaining_month_pct: number | null
  day_back_at: Date | null
  month_back_at: Date | null
  warn_below_pct: number | null
}
type Lecture = { limite: Limite; x1: { available: boolean; back_at: Date | null }; avertissements: string[] }

/**
 * Pose le décor en superutilisateur, puis lit comme la personne : `ia_limite()` sous `authenticated`, X1 sous le
 * propriétaire, comme ses appelants `security definer` (l'écran d'accueil, le dosage), avec la même session.
 * `foyerLu` : le foyer passé à X1 (le sien par défaut).
 */
async function lis(qui: string, decor = '', options: { instant?: string; foyerLu?: string | null } = {})
  : Promise<Lecture> {
  const avertissements: string[] = []
  const ecoute = (n: pg.NoticeMessage) => { if (n.severity === 'WARNING') avertissements.push(n.message ?? '') }
  admin.on('notice', ecoute)
  await admin.query('begin')
  try {
    if (decor) await admin.query(decor)
    await admin.query(`select set_config('request.jwt.claims', $1, true), set_config('popote.maintenant', $2, true)`,
      [JSON.stringify({ sub: qui, role: 'authenticated' }), options.instant ?? SOIR])
    await admin.query('set local role authenticated')
    const limite = (await admin.query('select * from public.ia_limite()')).rows
    await admin.query('reset role')
    const x1 = (await admin.query(
      `select * from private.disponibilite_de_popote(${
        options.foyerLu === undefined ? 'public.current_household()' : '$1::uuid'}, public.maintenant())`,
      options.foyerLu === undefined ? [] : [options.foyerLu])).rows
    expect(limite).toHaveLength(1)
    expect(x1).toHaveLength(1)
    return { limite: limite[0] as Limite, x1: x1[0], avertissements }
  } finally {
    await admin.query('rollback')
    admin.off('notice', ecoute)
  }
}

/** Ce qu'`ia_reserve` répond, dans le même décor, à un appel payant du même pire cas. */
async function reserve(personne: Personne, decor: string, instant = SOIR) {
  await admin.query('begin')
  try {
    await admin.query(decor)
    await admin.query(`select set_config('popote.maintenant', $1, true)`, [instant])
    await admin.query('set local role popote_api')
    const { rows } = await admin.query('select cause, retour_a from private.ia_reserve($1, $2, $3)',
      [personne.foyer, personne.id, PAYANT])
    return rows[0] as { cause: string | null; retour_a: Date | null }
  } finally {
    await admin.query('rollback')
  }
}

const iso = (d: Date | null) => d?.toISOString() ?? null

beforeAll(async () => {
  admin = await connexion(URL_PG_ADMIN)
})

afterAll(async () => {
  await admin.query('delete from public.household where id = any($1)', [foyers])
  await admin.query('delete from auth.users where id = any($1)', [comptes])
  await admin.end()
})

describe('les neuf cas', () => {
  it('normal : un maillon de son niveau couvre le pire cas ; X1 dit disponible, sans heure', async () => {
    const { sam } = await foyer()
    const { limite, x1 } = await lis(sam.id, chaine({ maillon: GRATUIT }, { maillon: PAYE, payant: true }))
    expect(limite).toMatchObject({ available: true, mode: 'normal', cause: null, back_at: null })
    expect(x1).toEqual({ available: true, back_at: null })
  })

  it.each([
    ['day', (f: string) => quota('foyer_jour', f, 1_000_000 - PAYANT + 1), FIN_DU_JOUR],
    ['month', (f: string) => quota('foyer_mois', f, 5_000_000 - PAYANT + 1), FIN_DU_MOIS],
    ['global', () => reglage('llm_global_monthly_cap_eur', { amount: 0 }), FIN_DU_MOIS],
    ['balance', () => reglage('ia_solde_prepaye_microusd', { amount: PAYANT - 1 }), null],
  ])('réduit par le plafond %s : le gratuit réduit répond, `back_at` dit quand le payant revient, comme ia_reserve',
    async (cause, plafond, retour) => {
      const { sam } = await foyer()
      const decor = PAYANT_OUVERT + plafond(sam.foyer)
        + chaine({ maillon: PAYE, payant: true }, { maillon: REDUIT, reduit: true })
      const { limite, x1 } = await lis(sam.id, decor)
      expect(limite).toMatchObject({ available: true, mode: 'reduced', cause })
      expect(iso(limite.back_at)).toBe(retour)
      expect(x1).toEqual({ available: true, back_at: null })
      const reservee = await reserve(sam, decor)
      expect(reservee.cause).toBe(cause)
      expect(iso(reservee.retour_a)).toBe(retour)
    })

  it('réduit par un retrait : le payant retiré ne revient à aucune heure', async () => {
    const { sam } = await foyer()
    const { limite } = await lis(sam.id,
      PAYANT_OUVERT + etat(PAYE, 'retire') + chaine({ maillon: PAYE, payant: true }, { maillon: REDUIT, reduit: true }))
    expect(limite).toMatchObject({ available: true, mode: 'reduced', cause: 'removed', back_at: null })
  })

  it('repos : plus aucun maillon ; Popote revient au plus proche retour, et X1 le dit', async () => {
    const { sam } = await foyer()
    const { limite, x1 } = await lis(sam.id, PAYANT_OUVERT
      + etat(GRATUIT, 'epuise', '2027-03-11T00:00:00Z') + etat(PAYE, 'repos', '2027-03-10T18:05:00Z')
      + chaine({ maillon: GRATUIT }, { maillon: PAYE, payant: true }))
    expect(limite).toMatchObject({ available: false, mode: 'rest', cause: 'outage' })
    expect(iso(limite.back_at)).toBe('2027-03-10T18:05:00.000Z')
    expect({ available: x1.available, back_at: iso(x1.back_at) })
      .toEqual({ available: false, back_at: '2027-03-10T18:05:00.000Z' })
  })

  it('un repos échu ne compte plus', async () => {
    const { sam } = await foyer()
    const { limite } = await lis(sam.id, etat(GRATUIT, 'repos', '2027-03-10T17:59:59Z') + chaine({ maillon: GRATUIT }))
    expect(limite.mode).toBe('normal')
  })

  it.each([
    ['les paliers coupés', reglage('ia_paliers_coupes', { tiers: ['groq', 'gemini_payant'] })],
    ['les maillons coupés', reglage('ia_paliers_coupes', { tiers: [GRATUIT, PAYE] })],
    ['l’assistant éteint', reglage('assistant_actif', { enabled: false })],
  ])('coupé par %s : repos, cause off, aucune heure', async (_cas, coupure) => {
    const { sam } = await foyer()
    const { limite, x1 } = await lis(sam.id,
      PAYANT_OUVERT + coupure + chaine({ maillon: GRATUIT }, { maillon: PAYE, payant: true }))
    expect(limite).toMatchObject({ available: false, mode: 'rest', cause: 'off', back_at: null })
    expect(x1).toEqual({ available: false, back_at: null })
  })

  it.each([
    ['un réglage illisible', reglage('ia_paliers_coupes', { tiers: 'groq' })],
    ['une erreur', `create or replace function private.ia_etat_de_popote(p_household uuid, p_now timestamptz)
       returns table (mode text, cause text, back_at timestamptz, remaining_day_pct integer,
                      remaining_month_pct integer, day_back_at timestamptz, month_back_at timestamptz,
                      warn_below_pct integer)
       language plpgsql stable as $$ begin raise exception 'foyer %', p_household; end $$;`],
    ['un assert', `create or replace function private.ia_etat_de_popote(p_household uuid, p_now timestamptz)
       returns table (mode text, cause text, back_at timestamptz, remaining_day_pct integer,
                      remaining_month_pct integer, day_back_at timestamptz, month_back_at timestamptz,
                      warn_below_pct integer)
       language plpgsql stable as $$ begin assert false, 'foyer ' || p_household; end $$;`],
  ])('une panne (%s) : indisponible, jamais normal ; l’avertissement ne dit rien du foyer', async (_cas, panne) => {
    const { sam } = await foyer()
    const { limite, x1, avertissements } = await lis(sam.id, chaine({ maillon: GRATUIT }) + panne)
    expect(limite).toEqual({
      available: false, mode: 'rest', cause: null, back_at: null, remaining_day_pct: null,
      remaining_month_pct: null, day_back_at: null, month_back_at: null, warn_below_pct: null,
    })
    expect(x1).toEqual({ available: false, back_at: null })
    expect(avertissements).toHaveLength(2)
    for (const avertissement of avertissements) expect(avertissement).not.toContain(sam.foyer)
  })
})

describe('ce qui ferme un maillon', () => {
  it('seuls des maillons réduits utilisables : réduit, sans cause ni heure', async () => {
    const { sam } = await foyer()
    const { limite } = await lis(sam.id, chaine({ maillon: REDUIT, reduit: true }))
    expect(limite).toMatchObject({ available: true, mode: 'reduced', cause: null, back_at: null })
  })

  it('une fenêtre pleine du maillon : sauté jusqu’à la fin de sa fenêtre, à l’heure du fournisseur', async () => {
    const { sam } = await foyer()
    const plein = `
      insert into public.ia_maillon_limite (maillon, unite, fenetre, plafond) values
        ('${GEMINI_GRATUIT}', 'requests', 'day', 3), ('${GRATUIT}', 'tokens', 'minute', 30000);
      insert into public.ia_maillon_conso (maillon, unite, fenetre, debut, consomme, plafond)
      select '${GEMINI_GRATUIT}', 'requests', 'day', f.debut, 3, 3
        from private.ia_maillon_fenetre('${GEMINI_GRATUIT}', 'day', '${SOIR}') f;
      insert into public.ia_maillon_conso (maillon, unite, fenetre, debut, reserve, plafond)
      select '${GRATUIT}', 'tokens', 'minute', f.debut, 7501, 30000
        from private.ia_maillon_fenetre('${GRATUIT}', 'minute', '${SOIR}') f;`
    const { limite } = await lis(sam.id, plein + chaine({ maillon: GEMINI_GRATUIT }, { maillon: GRATUIT }))
    expect(limite).toMatchObject({ available: false, mode: 'rest', cause: 'outage' })
    expect(iso(limite.back_at)).toBe('2027-03-10T18:01:00.000Z')
    const sansLeGroq = await lis(sam.id, plein + chaine({ maillon: GEMINI_GRATUIT }))
    // Minuit du Pacifique (UTC-8 avant le 14 mars) : le jour de Gemini n'est pas celui de Paris.
    expect(iso(sansLeGroq.limite.back_at)).toBe('2027-03-11T08:00:00.000Z')
  })

  it('le pool du palier compte aussi : un maillon libre dans un palier plein est sauté', async () => {
    const { sam } = await foyer()
    const { limite } = await lis(sam.id, `
      insert into public.ia_maillon_limite (maillon, unite, fenetre, plafond) values ('cloudflare', 'neurons', 'day', 10)
      on conflict (maillon, unite, fenetre) do update set plafond = 10;
      insert into public.ia_maillon_conso (maillon, unite, fenetre, debut, consomme, plafond)
      select 'cloudflare', 'neurons', 'day', f.debut, 10, 10
        from private.ia_maillon_fenetre('cloudflare', 'day', '${SOIR}') f
      on conflict (maillon, unite, fenetre, debut) do update set consomme = 10;`
      + chaine({ maillon: REDUIT, unites: { requests: 1, neurons: 1 } }))
    expect(limite).toMatchObject({ mode: 'rest', back_at: new Date('2027-03-11T00:00:00Z') })
  })

  it('une ligne datée à poser ferme le maillon jusqu’au jour où elle l’est', async () => {
    const { sam } = await foyer()
    const ligne = 'ia_gemini_gratuit_accepte_le'
    const decor = chaine({ maillon: GEMINI_GRATUIT, requises: [ligne] })
    expect((await lis(sam.id, decor)).limite).toMatchObject({ mode: 'rest', cause: null, back_at: null })
    expect((await lis(sam.id, decor + reglage(ligne, { date: '2027-03-11' }))).limite.mode).toBe('rest')
    expect((await lis(sam.id, decor + reglage(ligne, { date: 'demain' }))).limite.mode).toBe('rest')
    expect((await lis(sam.id, decor + reglage(ligne, { date: '2027-03-10' }))).limite.mode).toBe('normal')
  })

  it('un membre allergique : seuls les maillons qui reçoivent la santé comptent, pour tout le foyer', async () => {
    const { sam, lea } = await foyer()
    const zdr = 'ia_groq_zdr_confirme_le'
    const decor = chaine({ maillon: GEMINI_GRATUIT, sante: null }, { maillon: GRATUIT, sante: [zdr] })
    expect((await lis(sam.id, decor)).limite.mode).toBe('normal')
    expect((await lis(sam.id, allergie + decor)).limite.mode).toBe('rest')
    expect((await lis(lea.id, allergie + decor)).limite.mode).toBe('rest')
    expect((await lis(lea.id, allergie + decor + reglage(zdr, { date: '2027-03-01' }))).limite.mode).toBe('normal')
  })

  it('une ligne publiée avant 0322 se juge par son niveau, une requête, sans ligne à poser', async () => {
    const { sam } = await foyer()
    const heritee = (niveau: string) => `
      delete from public.ia_chaine_maillon where tache = 'repondre_directe';
      insert into public.ia_chaine_maillon (tache, rang, maillon, niveau, pire_cas_microusd)
      values ('repondre_directe', 1, '${GRATUIT}', ${niveau}, 0);`
    expect((await lis(sam.id, heritee(`'equivalent'`))).limite.mode).toBe('normal')
    expect((await lis(sam.id, heritee(`'reduit'`))).limite.mode).toBe('reduced')
    expect((await lis(sam.id, heritee('null'))).limite.mode).toBe('rest')
  })

  it('une chaîne vide : Popote se repose', async () => {
    const { sam } = await foyer()
    const { limite, x1 } = await lis(sam.id, `delete from public.ia_chaine_maillon where tache = 'repondre_directe';`)
    expect(limite).toMatchObject({ available: false, mode: 'rest', cause: null, back_at: null })
    expect(x1).toEqual({ available: false, back_at: null })
  })
})

describe('les restes et la fenêtre de 6 h', () => {
  it('Léa voit le même reste que Sam, en pourcentages arrondis vers le bas, et le seuil jaune', async () => {
    const { sam, lea } = await foyer()
    const decor = chaine({ maillon: GRATUIT }) + quota('foyer_jour', sam.foyer, 250_001)
      + quota('foyer_mois', sam.foyer, 1_000_000) + reglage('ia_seuil_jaune_pct', { percent: 20 })
    const attendu = {
      remaining_day_pct: 74, remaining_month_pct: 80, warn_below_pct: 20,
      day_back_at: new Date(FIN_DU_JOUR), month_back_at: new Date(FIN_DU_MOIS),
    }
    expect((await lis(sam.id, decor)).limite).toMatchObject(attendu)
    expect((await lis(lea.id, decor)).limite).toMatchObject(attendu)
  })

  it('un plafond dépassé reste à 0 %, un plafond nul aussi', async () => {
    const { sam } = await foyer()
    const { limite } = await lis(sam.id, chaine({ maillon: GRATUIT }) + quota('foyer_jour', sam.foyer, 1_500_000)
      + `update public.household set llm_monthly_cap_eur = 0 where id = '${sam.foyer}';`)
    expect(limite).toMatchObject({ remaining_day_pct: 0, remaining_month_pct: 0, warn_below_pct: null })
  })

  it('05:59 de Paris compte encore la veille, 06:00 ouvre le jour suivant', async () => {
    const { sam } = await foyer()
    const veille = '2027-03-11T05:59:00+01:00'
    const decor = PAYANT_OUVERT
      + quota('foyer_jour', sam.foyer, 1_000_000, veille) + chaine({ maillon: PAYE, payant: true })
    const avant = await lis(sam.id, decor, { instant: veille })
    expect(avant.limite).toMatchObject({ mode: 'rest', cause: 'day', back_at: new Date(FIN_DU_JOUR) })
    expect((await reserve(sam, decor, veille)).cause).toBe('day')
    const apres = await lis(sam.id, decor, { instant: '2027-03-11T06:00:00+01:00' })
    expect(apres.limite).toMatchObject({ mode: 'normal', remaining_day_pct: 100 })
    expect(apres.limite.day_back_at).toEqual(new Date('2027-03-12T05:00:00Z'))
  })

  it('au changement d’heure, le jour payant finit à 6 h de Paris, heure d’été', async () => {
    const { sam } = await foyer()
    const { limite } = await lis(sam.id, chaine({ maillon: GRATUIT }), { instant: '2027-03-27T12:00:00+01:00' })
    expect(limite.day_back_at).toEqual(new Date('2027-03-28T04:00:00Z'))
  })
})

describe('qui lit quoi', () => {
  it('X1 ne lit que le foyer de la personne connectée', async () => {
    const { sam } = await foyer()
    const autre = await foyer()
    const { x1 } = await lis(sam.id, chaine({ maillon: GRATUIT }), { foyerLu: autre.sam.foyer })
    expect(x1).toEqual({ available: false, back_at: null })
    expect((await lis(sam.id, chaine({ maillon: GRATUIT }), { foyerLu: null })).x1)
      .toEqual({ available: false, back_at: null })
  })

  it('une personne sans foyer : indisponible, sans aucun reste', async () => {
    const seule = await compte()
    const { limite } = await lis(seule, chaine({ maillon: GRATUIT }))
    expect(limite).toMatchObject({ available: false, mode: 'rest', remaining_day_pct: null })
  })

  it('l’écran d’accueil dit ce que X1 dit', async () => {
    const { sam } = await foyer()
    await admin.query('begin')
    try {
      await admin.query(PAYANT_OUVERT + etat(PAYE, 'repos', '2027-03-10T18:30:00Z') + chaine({ maillon: PAYE, payant: true }))
      await admin.query(`select set_config('request.jwt.claims', $1, true), set_config('popote.maintenant', $2, true)`,
        [JSON.stringify({ sub: sam.id, role: 'authenticated' }), SOIR])
      await admin.query('set local role authenticated')
      const { rows } = await admin.query(`select public.aujourdhui_etat('2027-03-10', 'diner') -> 'popote' as popote`)
      expect(rows[0].popote).toEqual({ available: false, back_at: '2027-03-10T18:30:00+00:00' })
    } finally {
      await admin.query('rollback')
    }
  })

  it.each(['anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal'])('%s n’exécute que ce qui lui revient', async (role) => {
    const appels = ['select * from private.disponibilite_de_popote(gen_random_uuid(), now())',
      'select * from private.ia_etat_de_popote(gen_random_uuid(), now())',
      'select private.ia_reste_en_pourcentage(1, 0)']
    // Une personne lit P9, sans choisir son instant (B19) ; aucun autre rôle n'y a droit.
    if (role !== 'authenticated') appels.push('select * from public.ia_limite()')
    for (const appel of appels) {
      await admin.query('begin')
      try {
        await admin.query(`set local role ${role}`)
        await expect(admin.query(appel)).rejects.toMatchObject({ code: '42501' })
      } finally {
        await admin.query('rollback')
      }
    }
  })

  it('une lecture simple : aucun verrou de ligne, aucun identifiant de transaction', async () => {
    const { sam } = await foyer()
    const c = await connexion(URL_PG_ADMIN)
    try {
      await c.query('begin')
      await c.query(`select set_config('request.jwt.claims', $1, true)`,
        [JSON.stringify({ sub: sam.id, role: 'authenticated' })])
      await c.query('set local role authenticated')
      await c.query('select * from public.ia_limite()')
      await c.query('reset role')
      await c.query('select * from private.disponibilite_de_popote(public.current_household(), now())')
      const { rows } = await c.query(`
        select pg_catalog.array_agg(distinct l.mode) filter (where l.locktype <> 'virtualxid') as modes,
               pg_catalog.txid_current_if_assigned() as xid
          from pg_catalog.pg_locks l where l.pid = pg_catalog.pg_backend_pid()`)
      expect(rows[0]).toEqual({ modes: ['AccessShareLock'], xid: null })
    } finally {
      await c.query('rollback')
      await c.end()
    }
  })
})
