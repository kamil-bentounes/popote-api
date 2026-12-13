/**
 * G24 : aucune fonction PL/pgSQL `returns table` du plan Foyer et réglages (migrations 0290 à 0309) n'a une colonne
 * de sortie du nom d'une colonne de table. En PL/pgSQL, une sortie est une variable : une requête du corps qui
 * nomme la colonne sans la qualifier échoue en `42702` (référence ambiguë), et seulement à l'exécution. Une
 * fonction `language sql` n'est pas concernée : ses sorties ne sont pas visibles dans son corps.
 *
 * Les exceptions forment une liste fermée, chacune avec sa raison relue à la main : la sortie n'est nommée dans le
 * corps que là où elle ne peut pas être ambiguë. Renommer ces sorties changerait le contrat des fonctions déjà
 * appelées par l'API qui tourne. Une exception qui ne correspond plus à une collision fait échouer le test.
 */
import { readdirSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { afterAll, beforeAll, describe, expect, it } from 'vitest'
import type pg from 'pg'
import { connexion } from './helpers/pg'

const PREMIERE_MIGRATION = 290
const DERNIERE_MIGRATION = 309

const SORTIES_ADMISES: Record<string, string> = {
  'private.comptes_d_export.section': 'absente du corps, qui lit la table par son alias',
  'public.corrige_un_produit.etat': 'absente du corps',
  'public.corrige_un_produit.version': 'seulement dans un texte d’erreur',
  'public.mes_preferences.hands_free': 'absente du corps, qui lit la session par son alias',
  'public.mes_preferences.speak_replies': 'absente du corps, qui lit la préférence par son alias',
  'public.mon_etat_d_appareil.subscription_id': 'absente du corps, qui lit l’abonnement par son alias',
  'public.mon_export_index_du_foyer.section': 'cible d’une affectation, lue qualifiée (`v_compte.section`)',
  'public.mon_export_index_du_foyer.total': 'cible d’un `execute … into`, qui ne peut être qu’une variable',
  'public.mon_export_table.cle': 'absente du corps, dont la requête dynamique ne voit pas les variables',
  'public.regle_la_preference_de_l_appareil.enabled': 'absente du corps',
  'public.regle_la_preference_de_l_appareil.etat': 'absente du corps',
  'public.regle_le_complement.etat': 'absente du corps',
  'public.regle_le_complement.version': 'cible d’un `set` d’`update`, qui ne peut être qu’une colonne',
  'public.regle_ma_preference.enabled': 'absente du corps',
  'public.regle_ma_preference.etat': 'absente du corps',
  'public.regle_mes_objectifs.outcome': 'absente du corps',
  'public.regle_un_appareil.etat': 'absente du corps',
  'public.regle_un_appareil.version': 'cible d’un `set` d’`update`, qui ne peut être qu’une colonne',
  'public.retenu_oublie.etat': 'absente du corps',
  'public.retenu_oublie.undo_until': 'absente du corps',
  'public.retenu_page.etat': 'absente du corps',
  'public.retire_un_produit.etat': 'absente du corps',
  'public.retire_un_produit.version': 'seulement dans un texte d’erreur',
}

let owner: pg.Client

beforeAll(async () => {
  owner = await connexion()
})

afterAll(async () => {
  await owner.end()
})

function fonctionsDuPlan(): string[] {
  const dossier = fileURLToPath(new URL('../../supabase/migrations/', import.meta.url))
  const noms = new Set<string>()
  for (const fichier of readdirSync(dossier)) {
    const numero = Number.parseInt(fichier.slice(0, 4), 10)
    if (!fichier.endsWith('.sql') || numero < PREMIERE_MIGRATION || numero > DERNIERE_MIGRATION) continue
    const sql = readFileSync(dossier + fichier, 'utf8')
    for (const [, nom] of sql.matchAll(/create (?:or replace )?function ([a-z_]+\.[a-z_]+)\s*\(/gi)) {
      noms.add(nom.toLowerCase())
    }
  }
  return [...noms]
}

async function collisions(): Promise<string[]> {
  const { rows } = await owner.query<{ collision: string }>(
    `with sortie as (
       select n.nspname || '.' || p.proname as fonction, unnest(p.proargnames) as nom, unnest(p.proargmodes) as mode
         from pg_proc p
         join pg_namespace n on n.oid = p.pronamespace
         join pg_language l on l.oid = p.prolang
        where l.lanname = 'plpgsql' and n.nspname || '.' || p.proname = any($1::text[])
     )
     select distinct s.fonction || '.' || s.nom as collision
       from sortie s
      where s.mode = 't'
        and exists (
          select 1
            from pg_attribute a
            join pg_class c on c.oid = a.attrelid
            join pg_namespace n on n.oid = c.relnamespace
           where n.nspname in ('public', 'private') and c.relkind in ('r', 'p', 'v', 'm')
             and a.attnum > 0 and not a.attisdropped and a.attname = s.nom
        )
      order by 1`,
    [fonctionsDuPlan()],
  )
  return rows.map(r => r.collision)
}

describe('sorties des fonctions du plan', () => {
  it('trouve les fonctions du plan dans les migrations', () => {
    expect(fonctionsDuPlan()).toEqual(expect.arrayContaining(['public.renomme_le_foyer', 'public.retenu_oublie']))
  })

  it('aucune sortie ne porte le nom d’une colonne, hors la liste fermée des exceptions', async () => {
    expect(await collisions()).toEqual(Object.keys(SORTIES_ADMISES).sort())
  })
})
