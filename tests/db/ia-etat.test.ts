/**
 * L'état de l'assistant en base (migration 0317) : les quatre tables du checkpointer, fermées à tous sauf à
 * `popote_api` ; le fil, ses tours et ses blocs, lisibles par leur seule personne et écrits par les seules fonctions
 * de `private`, qui tiennent le fil puis le bloc.
 *
 * Chaque scénario joue dans une transaction annulée, à des instants de 2030 : la pile locale sert à d'autres bancs.
 * Seuls les scénarios à deux sessions valident leurs lignes, retirées avec le foyer à la fin.
 */
import { createHash, randomUUID } from 'node:crypto'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { attends, connexion, suivie, URL_PG_ADMIN } from './helpers/pg'

let admin: pg.Client
const foyers: string[] = []
const comptes: string[] = []

const POINTS = ['checkpoints', 'checkpoint_blobs', 'checkpoint_writes']
const ETAT = ['ia_fil', 'ia_bloc', 'ia_tour']
const FERMEES_A_LA_PERSONNE: Record<string, string[]> = { ia_fil: ['jeton', 'bail_jusqu_a'], ia_bloc: [], ia_tour: [] }
const OUVERTES_A_L_API = [
  'private.ia_cree_le_fil(uuid, uuid)',
  'private.ia_efface_le_fil(uuid, uuid, uuid)',
  'private.ia_ouvre_tour(uuid, uuid, uuid, uuid, text, text)',
  'private.ia_renouvelle_le_bail(uuid, uuid, uuid, uuid)',
  'private.ia_cree_le_bloc(uuid, uuid, uuid, uuid, text, jsonb, boolean)',
  'private.ia_modifie_le_bloc(uuid, uuid, uuid, uuid, integer, jsonb, boolean, text)',
  'private.ia_prend_la_conclusion(uuid, uuid, uuid)',
  'private.ia_ferme_le_tour(uuid, uuid, uuid, uuid, uuid, text, text, jsonb, uuid)',
  'private.ia_expire_les_blocs()',
]
const FERMEES = ['private.ia_fil_du_membre(uuid, uuid, uuid)']
const ROLES = ['anon', 'authenticated', 'service_role', 'popote_api', 'popote_internal']
const PRIVILEGES = ['select', 'insert', 'update', 'delete', 'truncate', 'references', 'trigger']
const T = '2030-03-04T10:00:00Z'
const MINUTE = 60_000
const JOUR = 24 * 60 * MINUTE
const CHARGE = { lignes: [{ libelle: 'pâtes', marque: 'compris' }] }
const REPONSE = { segments: [{ t: 'txt', v: 'C’est noté.' }], bloc: null, avertissements: [] }

const plus = (ms: number, depuis = T): string => new Date(Date.parse(depuis) + ms).toISOString()
const empreinte = (texte: string): string => createHash('sha256').update(texte).digest('hex')

async function foyer(): Promise<string> {
  const id = randomUUID()
  await admin.query('insert into public.household (id, name) values ($1, $2)', [id, `etat-${id.slice(0, 8)}`])
  foyers.push(id)
  return id
}

async function personne(foyerId: string): Promise<string> {
  const id = randomUUID()
  await admin.query(
    `insert into auth.users (instance_id, id, aud, role, email, email_confirmed_at, created_at, updated_at)
     values ('00000000-0000-0000-0000-000000000000', $1, 'authenticated', 'authenticated', $2, now(), now(), now())`,
    [id, `${id.slice(0, 12)}@test.local`])
  comptes.push(id)
  await admin.query('insert into public.user_profile (id, household_id, display_name) values ($1, $2, $3)',
    [id, foyerId, `etat-${id.slice(0, 6)}`])
  return id
}

/** Ce que l'API ferait à un instant donné, dans la transaction du scénario. */
type Api = (instant: string, requete: string, parametres?: unknown[]) => Promise<pg.QueryResult>

/** Un scénario dans une transaction annulée ; `api` agit comme `popote_api`, `admin` hors de ce rôle. */
async function scenario(corps: (api: Api) => Promise<void>): Promise<void> {
  await admin.query('begin')
  try {
    await corps(async (instant, requete, parametres = []) => {
      await admin.query(`select set_config('popote.maintenant', $1, true)`, [instant])
      await admin.query('set local role popote_api')
      const resultat = await admin.query(requete, parametres)
      await admin.query('reset role')
      return resultat
    })
  } finally {
    await admin.query('rollback')
  }
}

/** Ce que lit ou tente un membre connecté (`authenticated`, `auth.uid()` = lui), dans la transaction du scénario. */
async function commeMembre(membre: string, requete: string, parametres: unknown[] = []): Promise<pg.QueryResult> {
  await admin.query(`select set_config('request.jwt.claims', $1, true)`,
    [JSON.stringify({ sub: membre, role: 'authenticated' })])
  await admin.query('set local role authenticated')
  const resultat = await admin.query(requete, parametres)
  await admin.query('reset role')
  return resultat
}

/** L'erreur que lève `essai`, la transaction du scénario rendue utilisable ensuite. */
async function refus(essai: () => Promise<unknown>): Promise<{ code: string, message: string }> {
  await admin.query('savepoint refus')
  try {
    await essai()
  } catch (erreur) {
    await admin.query('rollback to savepoint refus')
    return erreur as { code: string, message: string }
  }
  throw new Error('aucun refus')
}

type Ouverture = {
  issue: string, jeton: string | null, generation: number | null, dernier_point_complet: string | null,
  dernier_point_generation: number | null, texte_repris: string | null, reponse: unknown
}
type Bloc = {
  id: string, fil_id: string, person_id: string, version: number, genre: string, etat: string, charge: unknown,
  valide_possible: boolean, a_recomposer: string | null, jour_bloc: string, expire_a: string
}

const creeFil = async (api: Api, instant: string, f: string, p: string): Promise<string> =>
  (await api(instant, 'select private.ia_cree_le_fil($1, $2) as id', [f, p])).rows[0].id

const ouvre = async (api: Api, instant: string, f: string, p: string, fil: string, tour: string,
  texte = 'J’ai mangé des pâtes', cle = empreinte(texte)): Promise<Ouverture> =>
  (await api(instant, 'select * from private.ia_ouvre_tour($1, $2, $3, $4, $5, $6)',
    [f, p, fil, tour, cle, texte])).rows[0]

const ferme = async (api: Api, instant: string, f: string, p: string, fil: string, jeton: string | null,
  tour: string | null, etat = 'fini', point: string | null = randomUUID()): Promise<boolean> =>
  (await api(instant, 'select private.ia_ferme_le_tour($1, $2, $3, $4, $5, $6, $7, $8, $9) as ok',
    [f, p, fil, jeton, tour, etat, etat === 'fini' ? 'repondu' : 'erreur',
      etat === 'fini' && tour ? JSON.stringify(REPONSE) : null, etat === 'fini' ? point : null])).rows[0].ok

const creeBloc = async (api: Api, instant: string, f: string, p: string, fil: string, jeton: string,
  genre = 'recapitulatif'): Promise<Bloc | null> =>
  (await api(instant, 'select private.ia_cree_le_bloc($1, $2, $3, $4, $5, $6, true) as bloc',
    [f, p, fil, jeton, genre, JSON.stringify(CHARGE)])).rows[0].bloc

const modifie = async (api: Api, instant: string, f: string, p: string, fil: string, bloc: string,
  version: number, recomposer: string | null = null): Promise<{ issue: string, bloc: Bloc | null }> =>
  (await api(instant, 'select * from private.ia_modifie_le_bloc($1, $2, $3, $4, $5, $6, $7, $8)',
    [f, p, fil, bloc, version, JSON.stringify({ ...CHARGE, version }), recomposer === null, recomposer])).rows[0]

const fil = async (id: string) =>
  (await admin.query('select * from public.ia_fil where id = $1', [id])).rows[0]
const tour = async (filId: string, id: string) =>
  (await admin.query('select * from public.ia_tour where fil_id = $1 and id = $2', [filId, id])).rows[0]

beforeAll(async () => {
  admin = await connexion(URL_PG_ADMIN)
})

afterAll(async () => {
  await admin.query('delete from public.household where id = any($1)', [foyers])
  await admin.query('delete from auth.users where id = any($1)', [comptes])
  await admin.end()
})

// Les lectures de l'assistant (0320) sont `security invoker` : leurs gardes d'argument s'exécutent sous la session de la
// personne. Elles ne lisent aucune donnée (un libellé fermé, un jour borné) ; toute autre fonction ouverte est une fuite.
// Les gardes des lectures de l'assistant (0320, 0321), exécutées sous la session de la personne.
// `ia_personne_lue` (0471, I22) lit un identifiant, celui de l'autre membre du foyer courant : sous la RLS de la
// session, elle ne rend rien que la personne ne lise déjà.
const GARDES_DES_LECTURES = [
  'private.ia_jour_lisible(date)',
  'private.ia_lieu_lisible(text)',
  'private.ia_nom_du_repas(text)',
  'private.ia_personne_lue(text)',
  'private.ia_recherche_lisible(text)',
]
// Les allergies du foyer (0329, I17f), que `ia_lit_contexte` lit sous la session : `security definer`, parce que
// `private.allergies_du_foyer` n'est ouverte à aucun rôle ; sans paramètre, elle ne lit que le foyer de la session.
// La journée (0582, I5c), pour la même raison (`private.journee_de` et `journee_du_membre`) : elle ne lit que la
// personne de la session ou l'autre membre de son foyer, désigné par `moi` ou `l_autre`, jamais par un identifiant.
// Les goûts du foyer (0620), pour la même raison (`private.gouts_du_foyer`) : ceux du seul foyer de la session.
const LECTURES_SOUS_ACCORD = [
  'private.ia_allergies_du_contexte()',
  'private.ia_gouts_du_contexte()',
  'private.ia_journee_lue(date,text)',
]

describe('les droits', () => {
  it('les points de contrôle ne sont qu’à `popote_api`, sous une RLS forcée', async () => {
    for (const table of ['checkpoint_migrations', ...POINTS]) {
      const { rows } = await admin.query(
        `select relrowsecurity and relforcerowsecurity as forcee from pg_class where oid = $1::regclass`,
        [`public.${table}`])
      expect([table, rows[0].forcee]).toEqual([table, true])
      for (const role of ROLES) {
        for (const privilege of PRIVILEGES) {
          const { rows: droit } = await admin.query('select has_table_privilege($1, $2, $3) as ok',
            [role, `public.${table}`, privilege])
          const attendu = role === 'popote_api'
            && (table === 'checkpoint_migrations' ? privilege === 'select'
              : ['select', 'insert', 'update', 'delete'].includes(privilege))
          expect([table, role, privilege, droit[0].ok]).toEqual([table, role, privilege, attendu])
        }
      }
      const { rows: politiques } = await admin.query(
        `select polroles::regrole[]::text[] as roles, polcmd from pg_policy where polrelid = $1::regclass`,
        [`public.${table}`])
      expect([table, politiques]).toEqual([table, [{ roles: ['popote_api'], polcmd: '*' }]])
    }
  })

  it('`authenticated` et `service_role` ne lisent rien des points de contrôle', async () => {
    await scenario(async () => {
      for (const role of ['authenticated', 'service_role']) {
        for (const table of ['checkpoint_migrations', ...POINTS]) {
          const erreur = await refus(async () => {
            await admin.query(`set local role ${role}`)
            await admin.query(`select count(*) from public.${table}`)
          })
          expect([role, table, erreur.code]).toEqual([role, table, '42501'])
        }
      }
    })
  })

  it('le fil, ses tours et ses blocs : `select` seul pour la personne, sans le jeton ni le bail ; rien aux autres', async () => {
    for (const table of ETAT) {
      const { rows } = await admin.query(
        `select relrowsecurity and relforcerowsecurity as forcee from pg_class where oid = $1::regclass`,
        [`public.${table}`])
      expect([table, rows[0].forcee]).toEqual([table, true])
      for (const role of ROLES) {
        for (const privilege of PRIVILEGES) {
          const { rows: droit } = await admin.query('select has_table_privilege($1, $2, $3) as ok',
            [role, `public.${table}`, privilege])
          expect([table, role, privilege, droit[0].ok]).toEqual([table, role, privilege, false])
        }
      }
      const { rows: colonnes } = await admin.query(
        `select attname, has_column_privilege('authenticated', attrelid, attnum, 'select') as lit,
                has_column_privilege('authenticated', attrelid, attnum, 'update') as ecrit
           from pg_attribute where attrelid = $1::regclass and attnum > 0 and not attisdropped`,
        [`public.${table}`])
      for (const { attname, lit, ecrit } of colonnes) {
        expect([table, attname, lit, ecrit])
          .toEqual([table, attname, !FERMEES_A_LA_PERSONNE[table].includes(attname), false])
      }
    }
  })

  it('seule l’API exécute les fonctions d’état ; l’aide qui tient le fil n’est à personne', async () => {
    for (const fonction of [...OUVERTES_A_L_API, ...FERMEES]) {
      for (const role of ROLES) {
        const { rows } = await admin.query(
          `select has_function_privilege($1, $2::regprocedure, 'execute') as ok`, [role, fonction])
        expect([fonction, role, rows[0].ok]).toEqual([fonction, role,
          role === 'popote_api' && OUVERTES_A_L_API.includes(fonction)])
      }
      const { rows: acl } = await admin.query(
        `select coalesce(bool_or(a.grantee = 0), false) as a_public
           from pg_proc p left join lateral aclexplode(p.proacl) a on true where p.oid = $1::regprocedure`,
        [fonction])
      expect([fonction, acl[0].a_public]).toEqual([fonction, false])
    }
  })

  it('aucune fonction `private.ia_*` n’est exécutable par `anon`, `authenticated`, `service_role` ni `public`, hors lectures sous la session', async () => {
    const { rows } = await admin.query(
      `select p.oid::regprocedure::text as fonction, r.role, p.prosecdef as definer
         from pg_proc p join pg_namespace n on n.oid = p.pronamespace
         cross join (values ('anon'), ('authenticated'), ('service_role')) as r (role)
        where n.nspname = 'private' and p.proname like 'ia\\_%'
          and (has_function_privilege(r.role, p.oid, 'execute')
               or exists (select from aclexplode(coalesce(p.proacl, acldefault('f', p.proowner))) a
                           where a.grantee = 0))
        order by 1, 2`)
    const parFonction = (a: { fonction: string }, b: { fonction: string }) => (a.fonction < b.fonction ? -1 : 1)
    expect(rows.sort(parFonction)).toEqual([
      ...GARDES_DES_LECTURES.map(fonction => ({ fonction, role: 'authenticated', definer: false })),
      ...LECTURES_SOUS_ACCORD.map(fonction => ({ fonction, role: 'authenticated', definer: true })),
    ].sort(parFonction))
  })

  it('`checkpoint_migrations` porte les versions 0 à 9 de LangGraph', async () => {
    const { rows } = await admin.query('select array_agg(v order by v) as versions from public.checkpoint_migrations')
    expect(rows[0].versions).toEqual([0, 1, 2, 3, 4, 5, 6, 7, 8, 9])
  })
})

describe('la personne et les autres', () => {
  it('Léa ne lit ni le fil, ni les tours, ni les blocs de Sam, même dans leur foyer', async () => {
    await scenario(async api => {
      const f = await foyer(); const sam = await personne(f); const lea = await personne(f)
      const id = await creeFil(api, T, f, sam)
      const { jeton } = await ouvre(api, T, f, sam, id, randomUUID())
      await creeBloc(api, T, f, sam, id, jeton!)
      for (const table of ETAT) {
        const colonne = table === 'ia_fil' ? 'id' : 'fil_id'
        const lue = async (membre: string) =>
          (await commeMembre(membre, `select count(*)::int as n from public.${table} where ${colonne} = $1`, [id]))
            .rows[0].n
        expect([table, await lue(sam), await lue(lea)]).toEqual([table, 1, 0])
      }
    })
  })

  it('la personne ne lit ni le jeton ni le bail de son propre fil', async () => {
    await scenario(async api => {
      const f = await foyer(); const sam = await personne(f)
      const id = await creeFil(api, T, f, sam)
      for (const colonne of ['jeton', 'bail_jusqu_a']) {
        const erreur = await refus(() => commeMembre(sam, `select ${colonne} from public.ia_fil where id = $1`, [id]))
        expect([colonne, erreur.code]).toEqual([colonne, '42501'])
      }
    })
  })

  it('un `insert`, un `update` ou un `delete` direct de la personne échoue, sur ses propres lignes', async () => {
    await scenario(async api => {
      const f = await foyer(); const sam = await personne(f)
      const id = await creeFil(api, T, f, sam)
      const { jeton } = await ouvre(api, T, f, sam, id, randomUUID())
      const bloc = (await creeBloc(api, T, f, sam, id, jeton!))!
      const essais = [
        [`insert into public.ia_fil (person_id, household_id, cree_le, derniere_activite, expire_a)
           values ($1, $2, now(), now(), now())`, [sam, f]],
        [`update public.ia_fil set etat = 'libre' where id = $1`, [id]],
        [`update public.ia_bloc set etat = 'valide', resultat = '{}' where id = $1`, [bloc.id]],
        [`update public.ia_tour set reponse = '{}' where fil_id = $1`, [id]],
        [`delete from public.ia_bloc where id = $1`, [bloc.id]],
        [`delete from public.ia_fil where id = $1`, [id]],
      ] as const
      for (const [requete, parametres] of essais) {
        const erreur = await refus(() => commeMembre(sam, requete, [...parametres]))
        expect([requete, erreur.code]).toEqual([requete, '42501'])
      }
    })
  })

  it('les fonctions ne donnent à Léa ni le fil ni le bloc de Sam', async () => {
    await scenario(async api => {
      const f = await foyer(); const sam = await personne(f); const lea = await personne(f)
      const id = await creeFil(api, T, f, sam)
      const { jeton } = await ouvre(api, T, f, sam, id, randomUUID())
      const bloc = (await creeBloc(api, T, f, sam, id, jeton!))!
      expect((await ouvre(api, plus(2 * MINUTE), f, lea, id, randomUUID())).issue).toBe('fil_introuvable')
      expect((await modifie(api, T, f, lea, id, bloc.id, 1)).issue).toBe('bloc_introuvable')
      expect(await creeBloc(api, T, f, lea, id, jeton!)).toBeNull()
      expect(await ferme(api, T, f, lea, id, jeton, null)).toBe(false)
      expect((await api(T, 'select * from private.ia_prend_la_conclusion($1, $2, $3)', [f, lea, id])).rows)
        .toEqual([])
      expect((await fil(id)).etat).toBe('en_cours')
    })
  })

  it('un fil n’est plus à la personne qui a changé de foyer', async () => {
    await scenario(async api => {
      const f = await foyer(); const sam = await personne(f); const autre = await foyer()
      const id = await creeFil(api, T, f, sam)
      await admin.query('update public.user_profile set household_id = $1 where id = $2', [autre, sam])
      expect((await ouvre(api, T, autre, sam, id, randomUUID())).issue).toBe('fil_introuvable')
    })
  })

  it('refuse une personne qui n’est pas du foyer de la session', async () => {
    await scenario(async api => {
      const f = await foyer(); const sam = await personne(f); const autre = await foyer()
      const erreur = await refus(() => creeFil(api, T, autre, sam))
      expect(erreur.message).toMatch(/la personne n'est pas du foyer/)
    })
  })
})

describe('le fil et ses tours', () => {
  it('un fil neuf est libre, à la génération 0, et vit 30 jours', async () => {
    await scenario(async api => {
      const f = await foyer(); const sam = await personne(f)
      const id = await creeFil(api, T, f, sam)
      const ligne = await fil(id)
      expect([ligne.etat, ligne.generation, ligne.jeton, ligne.household_id, ligne.expire_a.toISOString()])
        .toEqual(['libre', 0, null, f, plus(30 * JOUR)])
    })
  })

  it('ouvrir un tour prend le fil pour 90 secondes, avec un jeton, et garde le message', async () => {
    await scenario(async api => {
      const f = await foyer(); const sam = await personne(f)
      const id = await creeFil(api, T, f, sam); const t = randomUUID()
      const ouverture = await ouvre(api, T, f, sam, id, t, 'Une soupe ce soir')
      expect(ouverture).toMatchObject({ issue: 'ouvert', generation: 0, dernier_point_complet: null, texte_repris: null })
      const ligne = await fil(id)
      expect([ligne.etat, ligne.jeton, ligne.bail_jusqu_a.toISOString()]).toEqual(['en_cours', ouverture.jeton, plus(MINUTE * 1.5)])
      expect(await tour(id, t)).toMatchObject({ etat: 'en_cours', texte: 'Une soupe ce soir', person_id: sam, repris: false })
    })
  })

  it('un autre tour pendant le bail : `fil_occupe`, rien ne change', async () => {
    await scenario(async api => {
      const f = await foyer(); const sam = await personne(f)
      const id = await creeFil(api, T, f, sam); const t = randomUUID()
      const { jeton } = await ouvre(api, T, f, sam, id, t)
      expect((await ouvre(api, plus(MINUTE), f, sam, id, randomUUID())).issue).toBe('fil_occupe')
      expect((await ouvre(api, plus(MINUTE), f, sam, id, t)).issue).toBe('fil_occupe')
      expect((await fil(id)).jeton).toBe(jeton)
    })
  })

  it('le même `turn_id` avec un autre contenu : `cle_idempotence_reutilisee`', async () => {
    await scenario(async api => {
      const f = await foyer(); const sam = await personne(f)
      const id = await creeFil(api, T, f, sam); const t = randomUUID()
      const { jeton } = await ouvre(api, T, f, sam, id, t, 'Des pâtes')
      await ferme(api, T, f, sam, id, jeton, t)
      expect((await ouvre(api, plus(MINUTE), f, sam, id, t, 'Du riz')).issue).toBe('cle_idempotence_reutilisee')
    })
  })

  it('fermer un tour fini garde sa réponse et le dernier point complet ; son rejeu la rend, sans rouvrir', async () => {
    await scenario(async api => {
      const f = await foyer(); const sam = await personne(f)
      const id = await creeFil(api, T, f, sam); const t = randomUUID(); const point = randomUUID()
      const { jeton } = await ouvre(api, T, f, sam, id, t)
      expect(await ferme(api, plus(MINUTE), f, sam, id, jeton, t, 'fini', point)).toBe(true)
      const ligne = await fil(id)
      expect([ligne.etat, ligne.jeton, ligne.bail_jusqu_a, ligne.dernier_point_complet, ligne.dernier_point_generation])
        .toEqual(['libre', null, null, point, 0])
      expect(await tour(id, t)).toMatchObject({ etat: 'fini', issue: 'repondu', reponse: REPONSE })
      const rejeu = await ouvre(api, plus(2 * MINUTE), f, sam, id, t)
      expect([rejeu.issue, rejeu.reponse, rejeu.jeton]).toEqual(['rejeu', REPONSE, null])
      expect((await fil(id)).etat).toBe('libre')
      const suivant = await ouvre(api, plus(3 * MINUTE), f, sam, id, randomUUID())
      expect([suivant.issue, suivant.generation, suivant.dernier_point_complet]).toEqual(['ouvert', 0, point])
    })
  })

  it('un jeton qui n’est plus celui du fil ne ferme rien, ne renouvelle rien, ne crée aucun bloc', async () => {
    await scenario(async api => {
      const f = await foyer(); const sam = await personne(f)
      const id = await creeFil(api, T, f, sam); const t = randomUUID()
      const { jeton: ancien } = await ouvre(api, T, f, sam, id, t)
      const { jeton: courant } = await ouvre(api, plus(91_000), f, sam, id, randomUUID())
      const bail = (await fil(id)).bail_jusqu_a
      expect(await ferme(api, plus(92_000), f, sam, id, ancien, t)).toBe(false)
      for (const jeton of [ancien, null]) {
        expect((await api(plus(92_000), 'select private.ia_renouvelle_le_bail($1, $2, $3, $4) as ok',
          [f, sam, id, jeton])).rows[0].ok).toBe(false)
      }
      expect(await creeBloc(api, plus(92_000), f, sam, id, ancien!)).toBeNull()
      const ligne = await fil(id)
      expect([ligne.jeton, ligne.bail_jusqu_a]).toEqual([courant, bail])
      expect((await admin.query('select count(*)::int as n from public.ia_bloc where fil_id = $1', [id])).rows[0].n).toBe(0)
    })
  })

  it('le bail se renouvelle avec le bon jeton', async () => {
    await scenario(async api => {
      const f = await foyer(); const sam = await personne(f)
      const id = await creeFil(api, T, f, sam)
      const { jeton } = await ouvre(api, T, f, sam, id, randomUUID())
      expect((await api(plus(MINUTE), 'select private.ia_renouvelle_le_bail($1, $2, $3, $4) as ok',
        [f, sam, id, jeton])).rows[0].ok).toBe(true)
      expect((await fil(id)).bail_jusqu_a.toISOString()).toBe(plus(MINUTE + 90_000))
      expect((await ouvre(api, plus(MINUTE + 89_000), f, sam, id, randomUUID())).issue).toBe('fil_occupe')
    })
  })

  it('un bail expiré : le tour suivant ouvre la génération suivante et reprend une fois le message coupé', async () => {
    await scenario(async api => {
      const f = await foyer(); const sam = await personne(f)
      const id = await creeFil(api, T, f, sam); const coupe = randomUUID(); const suivant = randomUUID()
      await ouvre(api, T, f, sam, id, coupe, 'Le message coupé')
      const ouverture = await ouvre(api, plus(91_000), f, sam, id, suivant, 'La suite')
      expect([ouverture.issue, ouverture.generation, ouverture.texte_repris]).toEqual(['ouvert', 1, 'Le message coupé'])
      expect(await tour(id, coupe)).toMatchObject({ etat: 'interrompu', issue: 'bail_expire', repris: true })
      await ferme(api, plus(2 * MINUTE), f, sam, id, ouverture.jeton, suivant)
      const apres = await ouvre(api, plus(3 * MINUTE), f, sam, id, randomUUID())
      expect([apres.generation, apres.texte_repris]).toEqual([1, null])
    })
  })

  it('« Réessayer » le même tour après un bail expiré le reprend lui-même, sans doubler son message', async () => {
    await scenario(async api => {
      const f = await foyer(); const sam = await personne(f)
      const id = await creeFil(api, T, f, sam); const t = randomUUID()
      const { jeton } = await ouvre(api, T, f, sam, id, t)
      const reprise = await ouvre(api, plus(91_000), f, sam, id, t)
      expect([reprise.issue, reprise.generation, reprise.texte_repris]).toEqual(['ouvert', 1, null])
      expect(reprise.jeton).not.toBe(jeton)
      expect(await tour(id, t)).toMatchObject({ etat: 'en_cours', issue: null, repris: true })
      expect(await ferme(api, plus(2 * MINUTE), f, sam, id, reprise.jeton, t)).toBe(true)
      expect((await ouvre(api, plus(3 * MINUTE), f, sam, id, randomUUID())).texte_repris).toBeNull()
    })
  })

  it('un tour fermé interrompu : génération suivante, point complet gardé, message repris par le tour suivant', async () => {
    await scenario(async api => {
      const f = await foyer(); const sam = await personne(f)
      const id = await creeFil(api, T, f, sam); const premier = randomUUID(); const point = randomUUID()
      const a = await ouvre(api, T, f, sam, id, premier)
      await ferme(api, plus(MINUTE), f, sam, id, a.jeton, premier, 'fini', point)
      const coupe = randomUUID()
      const b = await ouvre(api, plus(2 * MINUTE), f, sam, id, coupe, 'Interrompu')
      expect(await ferme(api, plus(3 * MINUTE), f, sam, id, b.jeton, coupe, 'interrompu')).toBe(true)
      const ligne = await fil(id)
      expect([ligne.etat, ligne.generation, ligne.dernier_point_complet, ligne.dernier_point_generation])
        .toEqual(['libre', 1, point, 0])
      expect(await tour(id, coupe)).toMatchObject({ etat: 'interrompu', issue: 'erreur', reponse: null })
      const c = await ouvre(api, plus(4 * MINUTE), f, sam, id, randomUUID())
      expect([c.generation, c.dernier_point_complet, c.dernier_point_generation, c.texte_repris])
        .toEqual([1, point, 0, 'Interrompu'])
    })
  })

  it('fermer exige le tour en cours du fil, et un point complet pour un tour fini', async () => {
    await scenario(async api => {
      const f = await foyer(); const sam = await personne(f)
      const id = await creeFil(api, T, f, sam); const t = randomUUID()
      const { jeton } = await ouvre(api, T, f, sam, id, t)
      expect((await refus(() => ferme(api, T, f, sam, id, jeton, null))).message).toMatch(/pas le tour en cours/)
      expect((await refus(() => ferme(api, T, f, sam, id, jeton, randomUUID()))).message).toMatch(/pas le tour en cours/)
      expect((await refus(() => ferme(api, T, f, sam, id, jeton, t, 'fini', null))).message).toMatch(/point complet/)
      expect((await refus(() => ferme(api, T, f, sam, id, jeton, t, 'valide'))).message).toMatch(/fini ou interrompu/)
      expect((await fil(id)).etat).toBe('en_cours')
    })
  })

  it('un fil échu n’est plus à personne', async () => {
    await scenario(async api => {
      const f = await foyer(); const sam = await personne(f)
      const id = await creeFil(api, T, f, sam)
      expect((await ouvre(api, plus(30 * JOUR), f, sam, id, randomUUID())).issue).toBe('fil_introuvable')
    })
  })
})

describe('la conclusion', () => {
  it('un fil `conclusion_due` refuse un tour tant que son bail court, puis se prend avec un jeton neuf', async () => {
    await scenario(async api => {
      const f = await foyer(); const sam = await personne(f)
      const id = await creeFil(api, T, f, sam)
      await admin.query(`update public.ia_fil set etat = 'conclusion_due', bail_jusqu_a = $2 where id = $1`,
        [id, plus(30_000)])
      expect((await ouvre(api, plus(10_000), f, sam, id, randomUUID())).issue).toBe('fil_occupe')
      const { rows } = await api(plus(10_000), 'select * from private.ia_prend_la_conclusion($1, $2, $3)', [f, sam, id])
      expect(rows).toHaveLength(1)
      expect(rows[0].generation).toBe(0)
      const ligne = await fil(id)
      expect([ligne.etat, ligne.jeton, ligne.bail_jusqu_a.toISOString()])
        .toEqual(['en_cours', rows[0].jeton, plus(100_000)])
      expect(await ferme(api, plus(20_000), f, sam, id, rows[0].jeton, null)).toBe(true)
      expect((await fil(id)).etat).toBe('libre')
    })
  })

  it('un fil qui n’attend pas de conclusion ne se prend pas', async () => {
    await scenario(async api => {
      const f = await foyer(); const sam = await personne(f)
      const id = await creeFil(api, T, f, sam)
      expect((await api(T, 'select * from private.ia_prend_la_conclusion($1, $2, $3)', [f, sam, id])).rows).toEqual([])
      await ouvre(api, T, f, sam, id, randomUUID())
      expect((await api(T, 'select * from private.ia_prend_la_conclusion($1, $2, $3)', [f, sam, id])).rows).toEqual([])
    })
  })

  it('une conclusion dont le bail a expiré laisse passer le tour suivant, dans la même génération', async () => {
    await scenario(async api => {
      const f = await foyer(); const sam = await personne(f)
      const id = await creeFil(api, T, f, sam)
      await admin.query(`update public.ia_fil set etat = 'conclusion_due', bail_jusqu_a = $2 where id = $1`,
        [id, plus(30_000)])
      const ouverture = await ouvre(api, plus(31_000), f, sam, id, randomUUID())
      expect([ouverture.issue, ouverture.generation]).toEqual(['ouvert', 0])
    })
  })

  it('la machine refuse un état hors liste et un bail incohérent', async () => {
    await scenario(async api => {
      const f = await foyer(); const sam = await personne(f)
      const id = await creeFil(api, T, f, sam)
      for (const requete of [
        `update public.ia_fil set etat = 'valide' where id = $1`,
        `update public.ia_fil set etat = 'en_cours' where id = $1`,
        `update public.ia_fil set jeton = gen_random_uuid() where id = $1`,
        `update public.ia_fil set etat = 'conclusion_due' where id = $1`,
      ]) {
        expect([requete, (await refus(() => admin.query(requete, [id]))).code]).toEqual([requete, '23514'])
      }
    })
  })
})

describe('les blocs', () => {
  it('un bloc naît en attente, à la version 1, et expire à minuit de son jour à Paris', async () => {
    await scenario(async api => {
      const f = await foyer(); const sam = await personne(f)
      const id = await creeFil(api, T, f, sam); const t = randomUUID()
      const { jeton } = await ouvre(api, T, f, sam, id, t)
      const bloc = (await creeBloc(api, T, f, sam, id, jeton!))!
      expect(bloc).toMatchObject({ fil_id: id, person_id: sam, version: 1, genre: 'recapitulatif', etat: 'attente',
        charge: CHARGE, valide_possible: true, a_recomposer: null, jour_bloc: '2030-03-04' })
      expect(new Date(bloc.expire_a).toISOString()).toBe('2030-03-04T23:00:00.000Z')
      await ferme(api, T, f, sam, id, jeton, t)
      expect((await fil(id)).etat).toBe('attente_validation')
    })
  })

  it('le jour d’un bloc est celui de Paris : à 23 h 30 UTC, c’est déjà le lendemain', async () => {
    await scenario(async api => {
      const f = await foyer(); const sam = await personne(f)
      const instant = '2030-07-01T22:30:00Z'
      const id = await creeFil(api, instant, f, sam)
      const { jeton } = await ouvre(api, instant, f, sam, id, randomUUID())
      const bloc = (await creeBloc(api, instant, f, sam, id, jeton!))!
      expect([bloc.jour_bloc, new Date(bloc.expire_a).toISOString()]).toEqual(['2030-07-02', '2030-07-02T22:00:00.000Z'])
    })
  })

  it('un nouveau bloc remplace celui en attente : l’ancien est abandonné', async () => {
    await scenario(async api => {
      const f = await foyer(); const sam = await personne(f)
      const id = await creeFil(api, T, f, sam)
      const { jeton } = await ouvre(api, T, f, sam, id, randomUUID())
      const premier = (await creeBloc(api, T, f, sam, id, jeton!))!
      const second = (await creeBloc(api, plus(MINUTE), f, sam, id, jeton!, 'navigation'))!
      const { rows } = await admin.query('select id, etat from public.ia_bloc where fil_id = $1 order by cree_le', [id])
      expect(rows).toEqual([{ id: premier.id, etat: 'abandonne' }, { id: second.id, etat: 'attente' }])
    })
  })

  it('deux blocs en attente dans un fil sont refusés par la base', async () => {
    await scenario(async api => {
      const f = await foyer(); const sam = await personne(f)
      const id = await creeFil(api, T, f, sam)
      const { jeton } = await ouvre(api, T, f, sam, id, randomUUID())
      const bloc = (await creeBloc(api, T, f, sam, id, jeton!))!
      const erreur = await refus(() => admin.query(
        `insert into public.ia_bloc (fil_id, person_id, genre, charge, valide_possible, jour_bloc, expire_a, cree_le, modifie_le)
         select fil_id, person_id, genre, charge, valide_possible, jour_bloc, expire_a, cree_le, modifie_le
           from public.ia_bloc where id = $1`, [bloc.id]))
      expect(erreur.code).toBe('23505')
    })
  })

  it('modifier un bloc le passe à la version suivante ; une version périmée rend le bloc courant', async () => {
    await scenario(async api => {
      const f = await foyer(); const sam = await personne(f)
      const id = await creeFil(api, T, f, sam)
      const { jeton } = await ouvre(api, T, f, sam, id, randomUUID())
      const bloc = (await creeBloc(api, T, f, sam, id, jeton!))!
      const v2 = await modifie(api, plus(MINUTE), f, sam, id, bloc.id, 1)
      expect([v2.issue, v2.bloc!.version, v2.bloc!.charge]).toEqual(['modifie', 2, { ...CHARGE, version: 1 }])
      const perimee = await modifie(api, plus(2 * MINUTE), f, sam, id, bloc.id, 1)
      expect([perimee.issue, perimee.bloc!.version]).toEqual(['bloc_version_perimee', 2])
    })
  })

  it('un bloc à recomposer ne se valide pas', async () => {
    await scenario(async api => {
      const f = await foyer(); const sam = await personne(f)
      const id = await creeFil(api, T, f, sam)
      const { jeton } = await ouvre(api, T, f, sam, id, randomUUID())
      const bloc = (await creeBloc(api, T, f, sam, id, jeton!))!
      const marque = await modifie(api, T, f, sam, id, bloc.id, 1, 'repas_change')
      expect(marque.bloc).toMatchObject({ version: 2, a_recomposer: 'repas_change', valide_possible: false })
      const erreur = await refus(() => api(T, `select private.ia_modifie_le_bloc($1, $2, $3, $4, 2, '{}', true, 'repas_change')`,
        [f, sam, id, bloc.id]))
      expect(erreur.code).toBe('23514')
    })
  })

  it('un bloc échu passe à `expire` quand on le modifie ; un bloc abandonné est déjà traité', async () => {
    await scenario(async api => {
      const f = await foyer(); const sam = await personne(f)
      const id = await creeFil(api, T, f, sam)
      const { jeton } = await ouvre(api, T, f, sam, id, randomUUID())
      const premier = (await creeBloc(api, T, f, sam, id, jeton!))!
      const second = (await creeBloc(api, T, f, sam, id, jeton!))!
      expect((await modifie(api, T, f, sam, id, premier.id, 1)).issue).toBe('bloc_deja_traite')
      const echu = await modifie(api, '2030-03-04T23:00:00Z', f, sam, id, second.id, 1)
      expect([echu.issue, echu.bloc!.etat, echu.bloc!.version]).toEqual(['bloc_expire', 'expire', 1])
      expect((await modifie(api, '2030-03-04T23:01:00Z', f, sam, id, second.id, 1)).issue).toBe('bloc_expire')
    })
  })

  it('aucune fonction ne passe un bloc à `valide`, et la base refuse un bloc valide sans résultat', async () => {
    await scenario(async api => {
      const f = await foyer(); const sam = await personne(f)
      const id = await creeFil(api, T, f, sam)
      const { jeton } = await ouvre(api, T, f, sam, id, randomUUID())
      const bloc = (await creeBloc(api, T, f, sam, id, jeton!))!
      const erreur = await refus(() => admin.query(`update public.ia_bloc set etat = 'valide' where id = $1`, [bloc.id]))
      expect(erreur.code).toBe('23514')
      const { rows } = await admin.query(
        `select p.proname from pg_proc p join pg_namespace n on n.oid = p.pronamespace
          where n.nspname = 'private' and p.proname like 'ia\\_%' and p.prosrc ~ '''valide'''`)
      expect(rows).toEqual([])
    })
  })

  it('l’expiration passe les blocs échus à `expire`, et seulement eux', async () => {
    await scenario(async api => {
      const f = await foyer(); const sam = await personne(f)
      const hier = await creeFil(api, T, f, sam); const aujourdhui = await creeFil(api, T, f, sam)
      const a = await ouvre(api, T, f, sam, hier, randomUUID())
      const echu = (await creeBloc(api, T, f, sam, hier, a.jeton!))!
      const demain = '2030-03-05T08:00:00Z'
      const b = await ouvre(api, demain, f, sam, aujourdhui, randomUUID())
      const frais = (await creeBloc(api, demain, f, sam, aujourdhui, b.jeton!))!
      expect((await api(demain, 'select private.ia_expire_les_blocs() as n')).rows[0].n).toBeGreaterThanOrEqual(1)
      const { rows } = await admin.query('select id, etat from public.ia_bloc where id = any($1) order by cree_le',
        [[echu.id, frais.id]])
      expect(rows).toEqual([{ id: echu.id, etat: 'expire' }, { id: frais.id, etat: 'attente' }])
    })
  })
})

describe('deux sessions', () => {
  it('un nouveau tour qui remplace le bloc et une modification de ce bloc s’attendent, sans interblocage', async () => {
    const f = await foyer(); const sam = await personne(f)
    const tour1 = randomUUID(); const tour2 = randomUUID()
    const api = async (c: pg.Client, requete: string, parametres: unknown[]) => {
      await c.query('set local role popote_api')
      return c.query(requete, parametres)
    }
    const a = await connexion(URL_PG_ADMIN); const b = await connexion(URL_PG_ADMIN)
    try {
      await a.query('begin')
      const id = (await api(a, 'select private.ia_cree_le_fil($1, $2) as id', [f, sam])).rows[0].id
      const premier = (await api(a, 'select * from private.ia_ouvre_tour($1, $2, $3, $4, $5, $6)',
        [f, sam, id, tour1, empreinte('un'), 'un'])).rows[0]
      const bloc = (await api(a, `select private.ia_cree_le_bloc($1, $2, $3, $4, 'recapitulatif', '{}', true) as b`,
        [f, sam, id, premier.jeton])).rows[0].b
      await api(a, `select private.ia_ferme_le_tour($1, $2, $3, $4, $5, 'fini', 'bloc', '{}', gen_random_uuid())`,
        [f, sam, id, premier.jeton, tour1])
      await a.query('commit')

      await a.query('begin')
      const second = (await api(a, 'select * from private.ia_ouvre_tour($1, $2, $3, $4, $5, $6)',
        [f, sam, id, tour2, empreinte('deux'), 'deux'])).rows[0]
      expect(second.issue).toBe('ouvert')
      await b.query('begin')
      const modification = suivie(api(b, 'select * from private.ia_modifie_le_bloc($1, $2, $3, $4, 1, $5, true, null)',
        [f, sam, id, bloc.id, '{"v": 2}']))
      await attends(300)
      expect(modification.fini).toBe(false)
      await api(a, `select private.ia_cree_le_bloc($1, $2, $3, $4, 'recapitulatif', '{}', true)`,
        [f, sam, id, second.jeton])
      await a.query('commit')
      const { rows } = await modification.p
      await b.query('commit')
      expect(rows[0].issue).toBe('bloc_deja_traite')
    } finally {
      await a.query('rollback').catch(() => undefined)
      await b.query('rollback').catch(() => undefined)
      await a.end(); await b.end()
    }
  })
})
