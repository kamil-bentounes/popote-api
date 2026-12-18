/**
 * restaure.sh (ops/sauvegarde), sur une base jetable du Postgres local et avec le faux pg_restore de
 * helpers/faux-outils (la sauvegarde y est du SQL en texte) :
 *
 *  · une table à 0 ligne dans le manifeste n'est pas rejouée : elle reste vidée et comparée, même si la pile
 *    n'a pas toutes ses colonnes (l'Auth hébergé a parfois une version d'avance) ;
 *  · une table avec des lignes dont une colonne manque à la pile est refusée avant de rien vider, en nommant
 *    la table et les colonnes (jamais une valeur) ;
 *  · un échec de pg_restore ne relaie que la table et le début du message, jamais le texte d'une ligne.
 */
import { execFile } from 'node:child_process'
import { mkdir, mkdtemp, readdir, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import { promisify } from 'node:util'
import type pg from 'pg'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { connexion, URL_PG_ADMIN } from './helpers/pg'

const run = promisify(execFile)
const root = resolve(import.meta.dirname, '../..')
const fakeTools = resolve(import.meta.dirname, 'helpers/faux-outils')

const adminUrl = new URL(URL_PG_ADMIN)
const connectionEnv = (database: string) => ({
  PGHOST: adminUrl.hostname,
  PGPORT: adminUrl.port,
  PGUSER: decodeURIComponent(adminUrl.username),
  PGPASSWORD: decodeURIComponent(adminUrl.password),
  PGDATABASE: database,
})

// Le sous-ensemble de la pile que restaure.sh interroge, au niveau des migrations du dépôt.
const stackSchema = (migrationCount: number) => `
  create schema supabase_migrations;
  create table supabase_migrations.schema_migrations (version text);
  insert into supabase_migrations.schema_migrations select generate_series(1, ${migrationCount})::text;
  create schema storage;
  create table storage.buckets (id text);
  create table storage.objects (id text);
  create schema auth;
  create table auth.custom_oauth_providers (id int, name text);
  create table public.recipe (title text, id int);
  insert into public.recipe values ('graine de la pile', 9);
  insert into auth.custom_oauth_providers values (9, 'graine de la pile');
`

// Un titre peut commencer par « COPY » sans être un en-tête.
const recipeBlock = `COPY public.recipe (title, id) FROM stdin;
Tarte\t1
COPY public.recipe (faux_titre) FROM stdin;\t2
\\.
`
const bucketsBlock = `COPY storage.buckets (id) FROM stdin;
\\.
`
// La colonne que la pile n'a pas (l'Auth hébergé a une version d'avance).
const emptyProviderBlock = `COPY auth.custom_oauth_providers (id, name, client_auth_method) FROM stdin;
\\.
`
const providerBlock = `COPY auth.custom_oauth_providers (id, name, client_auth_method) FROM stdin;
1\tgithub-secret\tsecret_basic
\\.
`
const manifest = (providerRows: number) =>
  `public.recipe\t2\nauth.custom_oauth_providers\t${providerRows}\nstorage.buckets\t0\nstorage.objects\t0\n`

describe('restaure.sh', () => {
  let database: string
  let backup: string
  let admin: pg.Client
  let scratch: pg.Client

  beforeEach(async () => {
    database = `restaure_test_${Date.now()}`
    admin = await connexion(URL_PG_ADMIN)
    await admin.query(`create database ${database}`)
    const scratchUrl = new URL(URL_PG_ADMIN)
    scratchUrl.pathname = `/${database}`
    scratch = await connexion(scratchUrl.href)
    const migrationCount = (await readdir(join(root, 'supabase/migrations'))).filter((file) => file.endsWith('.sql')).length
    await scratch.query(stackSchema(migrationCount))
    backup = await mkdtemp(join(tmpdir(), 'restaure-'))
    await mkdir(join(backup, 'seaux'))
    await writeFile(join(backup, 'seaux/index.jsonl'), '')
    await writeFile(join(backup, 'meta.txt'), '')
  })

  afterEach(async () => {
    await scratch.end()
    await admin.query(`drop database ${database} with (force)`)
    await admin.end()
    await rm(backup, { recursive: true, force: true })
  })

  const writeBackup = async (dump: string, providerRows: number) => {
    await writeFile(join(backup, 'base.dump'), dump)
    await writeFile(join(backup, 'comptes.txt'), manifest(providerRows))
  }

  const restore = async (extraEnv: Record<string, string> = {}) => {
    try {
      const { stdout, stderr } = await run('bash', ['ops/sauvegarde/restaure.sh', backup], {
        cwd: root,
        env: {
          ...process.env,
          ...connectionEnv(database),
          PATH: `${fakeTools}:${process.env.PATH}`,
          SUPABASE_URL: 'http://127.0.0.1:54321',
          SUPABASE_SECRET_KEY: 'cle-de-demonstration',
          ...extraEnv,
        },
      })
      return { ok: true, output: stdout + stderr }
    } catch (error) {
      const { stdout, stderr } = error as { stdout: string; stderr: string }
      return { ok: false, output: stdout + stderr }
    }
  }

  const count = async (table: string) =>
    Number((await scratch.query(`select count(*) from ${table}`)).rows[0].count)

  it("ne rejoue pas une table à 0 ligne : elle reste vidée et comparée", async () => {
    await writeBackup(recipeBlock + bucketsBlock + emptyProviderBlock, 0)

    const { ok, output } = await restore()

    expect(output).toContain('restauration: ok')
    expect(ok).toBe(true)
    expect(await count('public.recipe')).toBe(2)
    expect(await count('auth.custom_oauth_providers')).toBe(0)
  })

  it('refuse, avant de rien vider, une table avec des lignes dont une colonne manque à la pile', async () => {
    await writeBackup(recipeBlock + bucketsBlock + providerBlock, 1)

    const { ok, output } = await restore()

    expect(ok).toBe(false)
    expect(output).toContain('auth.custom_oauth_providers : colonnes absentes de la pile : client_auth_method')
    expect(output).not.toContain('faux_titre')
    expect(output).not.toContain('github-secret')
    expect(await count('public.recipe')).toBe(1)
  })

  const pgRestoreFailures = [
    {
      name: "une valeur citée par l'erreur",
      stderr: `pg_restore: error: COPY failed for table "recipe": ERROR:  invalid input syntax for type integer: "valeur-secrete"
CONTEXT:  COPY recipe, line 1, column id: "valeur-secrete"
`,
      expected: 'pg_restore a échoué sur la table recipe : invalid input syntax for type integer',
    },
    {
      name: 'une valeur citée par le détail',
      stderr: `pg_restore: error: COPY failed for table "recipe": ERROR:  duplicate key value violates unique constraint "recipe_pkey"
DETAIL:  Key (id)=(valeur-secrete) already exists.
CONTEXT:  COPY recipe, line 1
`,
      expected: 'pg_restore a échoué sur la table recipe : duplicate key value violates unique constraint',
    },
    {
      name: 'une requête refusée, avec la ligne en cause',
      stderr: `pg_restore: error: could not execute query: ERROR:  null value in column "title" of relation "recipe" violates not-null constraint
DETAIL:  Failing row contains (valeur-secrete, 1).
Command was: COPY public.recipe (title, id) FROM stdin;
`,
      expected: 'pg_restore a échoué sur la table public.recipe : null value in column',
    },
  ]
  it.each(pgRestoreFailures)('un échec de pg_restore ne relaie ni la valeur ni le texte de la ligne : $name', async ({ stderr, expected }) => {
    await writeBackup(recipeBlock + bucketsBlock + emptyProviderBlock, 0)
    await writeFile(join(backup, 'erreur.txt'), stderr)

    const { ok, output } = await restore({ FAUX_PG_RESTORE_ERREUR: join(backup, 'erreur.txt') })

    expect(ok).toBe(false)
    expect(output).toContain(expected)
    expect(output).not.toContain('valeur-secrete')
    expect(output).not.toContain('CONTEXT')
    expect(output).not.toContain('DETAIL')
  })
})
