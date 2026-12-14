import { describe, expect, it } from 'vitest'

import { BALLOT_MARK, ballotBlock, frenchVoice, platformOf, rounds, shuffled } from './ecoute.js'

const manifest = {
  version: 1,
  tirage: 'a1b2c3d4',
  phrases: [
    { id: 'resume-midi', texte: 'Ce midi, 200 g de riz.' },
    { id: 'conseil-four', texte: 'Le four à 180 degrés.' },
  ],
  candidats: [
    { code: 'c0ffee', sons: { 'resume-midi': 'sons/1.wav', 'conseil-four': 'sons/2.wav' } },
    { code: 'beef01', appareil: true },
  ],
}

function sequence(...draws) {
  let index = 0
  return () => draws[index++ % draws.length]
}

describe("la page d'écoute", () => {
  it('tire une permutation de tous les candidats', () => {
    expect(shuffled(['a', 'b', 'c'], sequence(0, 0))).toEqual(['b', 'c', 'a'])
    expect(shuffled(['a', 'b', 'c'], sequence(2, 1))).toEqual(['a', 'b', 'c'])
  })

  it("tire un ordre à chaque phrase et ne montre qu'un numéro", () => {
    const [first, second] = rounds(manifest, sequence(0, 1))

    expect(first.options.map((option) => option.code)).toEqual(['beef01', 'c0ffee'])
    expect(second.options.map((option) => option.code)).toEqual(['c0ffee', 'beef01'])
    expect(first.options.map((option) => option.label)).toEqual(['Voix 1', 'Voix 2'])
    expect(first.options[0].sound).toBeNull()
    expect(first.options[1].sound).toBe('sons/1.wav')
  })

  it("ne rend le bloc qu'une fois la personne dite et chaque phrase choisie", () => {
    const base = { draw: manifest.tirage, platform: 'ios', phrases: manifest.phrases }
    const all = { 'resume-midi': 'c0ffee', 'conseil-four': 'beef01' }

    expect(ballotBlock({ ...base, listener: null, choices: all })).toBeNull()
    expect(ballotBlock({ ...base, listener: 'proprietaire', choices: { 'resume-midi': 'c0ffee' } })).toBeNull()

    const block = ballotBlock({ ...base, listener: 'proprietaire', choices: all })
    expect(block.startsWith(BALLOT_MARK)).toBe(true)
    expect(JSON.parse(block.slice(BALLOT_MARK.length))).toEqual({
      version: 1,
      tirage: 'a1b2c3d4',
      auditeur: 'proprietaire',
      plateforme: 'ios',
      choix: all,
    })
  })

  it('reconnaît le téléphone', () => {
    expect(platformOf('Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)')).toBe('ios')
    expect(platformOf('Mozilla/5.0 (Linux; Android 15; Pixel 9)')).toBe('android')
    expect(platformOf('Mozilla/5.0 (X11; Linux x86_64)')).toBe('autre')
  })

  it("prend la voix française de l'appareil, celle d'origine d'abord", () => {
    const network = { lang: 'fr-FR', localService: false }
    const local = { lang: 'fr-CA', localService: true }

    expect(frenchVoice([{ lang: 'en-US', localService: true }, network, local])).toBe(local)
    expect(frenchVoice([network])).toBe(network)
    expect(frenchVoice([{ lang: 'en-US', localService: true }])).toBeNull()
  })
})
