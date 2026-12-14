import { afterEach, describe, expect, it, vi } from 'vitest'

import { SpeechDetector, voicing } from './mains-libres/detecteur.js'
import { CUT_LIMIT_MS, RESULT_MARK, Watch, cutDelayMs, describeCut, resultBlock } from './mains-libres/essai.js'
import { framesOf, mix, seededRandom, silence, syntheticVoice, tone, whiteNoise } from './mains-libres/signaux.js'

const RATE = 48_000
const ROOM = 0.003

/** Les événements du détecteur sur tout le signal, avec l'heure de fin de la trame qui les a levés. */
function run(signal, sampleRate = RATE) {
  const detector = new SpeechDetector(sampleRate)
  const events = []
  for (const [samples, endTime] of framesOf(signal, sampleRate)) {
    const event = detector.push(samples, endTime)
    if (event) events.push({ ...event, at: endTime })
  }
  return events
}

/** Du bruit de pièce, puis `signal` à partir de `onset` secondes. */
function after(onset, signal, seconds, random) {
  const lead = Math.round(onset * RATE)
  const placed = new Float32Array(Math.round(seconds * RATE))
  placed.set(signal.subarray(0, placed.length - lead), lead)
  return mix(whiteNoise(RATE, seconds, ROOM, random), placed)
}

describe('le détecteur de parole', () => {
  it('entend une voix qui commence, vite, et date son début', () => {
    const random = seededRandom(1)
    const events = run(after(1.5, syntheticVoice(RATE, 2, random, 0.08), 4, random))

    const start = events.find((event) => event.type === 'start')
    expect(start.onset).toBeGreaterThan(1.5 - 0.03)
    expect(start.onset).toBeLessThan(1.5 + 0.06)
    expect(start.at - 1.5).toBeLessThan(0.15)
  })

  it.each([8_000, 16_000, 44_100])('entend une voix à %i Hz', (rate) => {
    const random = seededRandom(2)
    const signal = new Float32Array(rate * 3)
    signal.set(syntheticVoice(rate, 1.5, random, 0.08), rate)

    expect(run(mix(whiteNoise(rate, 3, ROOM, random), signal), rate).map((event) => event.type)).toContain('start')
  })

  it('dit la fin de la parole après un court silence, une seule fois', () => {
    const random = seededRandom(3)
    const events = run(after(1, syntheticVoice(RATE, 1.5, random, 0.08), 4, random))

    expect(events.map((event) => event.type)).toEqual(['start', 'end'])
    expect(events[1].at).toBeGreaterThan(2.5)
    expect(events[1].at).toBeLessThan(3)
  })

  it.each([
    ['un bruit de pièce fort et régulier', (random) => whiteNoise(RATE, 4, 0.05, random)],
    ['un sifflement régulier (hotte, frigo)', () => mix(tone(RATE, 4, 220, 0.05), tone(RATE, 4, 50, 0.05))],
    ['le silence numérique', () => silence(RATE, 4)],
  ])("ne s'éveille pas sur %s", (_, signal) => {
    expect(run(signal(seededRandom(4)))).toEqual([])
  })

  it("ne s'éveille pas sur un choc bref (une casserole, une porte)", () => {
    const random = seededRandom(5)
    const signal = whiteNoise(RATE, 3, ROOM, random)
    signal.set(whiteNoise(RATE, 0.15, 0.4, random), RATE * 1.5)

    expect(run(signal)).toEqual([])
  })

  it("ne s'éveille pas sur un tintement bref (un verre, une cuillère)", () => {
    const random = seededRandom(8)
    const signal = whiteNoise(RATE, 3, ROOM, random)
    const ring = tone(RATE, 0.06, 1200, 0.3).map((sample, index) => sample * Math.exp(-index / (RATE * 0.03)))
    signal.set(ring, RATE * 1.5)

    expect(run(signal)).toEqual([])
  })

  it("ne s'éveille pas sur ce que l'annulation d'écho laisse de la voix de Popote", () => {
    const random = seededRandom(6)

    expect(run(after(1, syntheticVoice(RATE, 2.5, random, ROOM * 1.5), 4, random))).toEqual([])
  })

  it('distingue une voix du bruit sur deux trames', () => {
    const random = seededRandom(7)
    const voice = syntheticVoice(RATE, 0.5, random, 0.1)
    const noise = whiteNoise(RATE, 0.5, 0.1, random)
    const window = (signal) => signal.subarray(RATE * 0.2, RATE * 0.24)

    expect(voicing(window(voice), RATE)).toBeGreaterThan(0.6)
    expect(voicing(window(noise), RATE)).toBeLessThan(0.3)
  })
})

describe('le capteur', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
    vi.resetModules()
  })

  it('envoie des trames de 20 ms, sans perte, datées de leur fin', async () => {
    const posted = []
    let Processor = null
    vi.stubGlobal('sampleRate', 8_000)
    vi.stubGlobal('currentTime', 0)
    vi.stubGlobal(
      'AudioWorkletProcessor',
      class {
        // Comme le vrai port : le tampon transféré est détaché chez l'envoyeur.
        port = { postMessage: (message, transfer) => posted.push(structuredClone(message, { transfer })) }
      },
    )
    vi.stubGlobal('registerProcessor', (_, processor) => (Processor = processor))
    await import('./mains-libres/capteur.js')
    const capteur = new Processor()

    for (let block = 0; block < 10; block += 1) {
      vi.stubGlobal('currentTime', (block * 128) / 8_000)
      const samples = Float32Array.from({ length: 128 }, (_, index) => block * 128 + index)
      expect(capteur.process([[samples]])).toBe(true)
    }

    expect(posted.map((message) => message.samples.length)).toEqual([160, 160, 160, 160, 160, 160, 160, 160])
    posted.forEach((message, frame) => expect(message.endTime).toBeCloseTo((frame + 1) * 0.02, 9))
    expect(posted.every((message, frame) => message.samples[0] === frame * 160)).toBe(true)
  })
})

describe('le délai de coupure', () => {
  it("compte du début de la parole jusqu'au son qui se tait dans le haut-parleur", () => {
    expect(cutDelayMs({ onset: 10, stoppedAt: 10.12, inputLatency: 0.03, outputLatency: 0.05 })).toBe(200)
    expect(cutDelayMs({ onset: 10, stoppedAt: 10.12, inputLatency: undefined, outputLatency: undefined })).toBe(120)
  })

  it('se dit sur la page, avec la limite à tenir', () => {
    expect(describeCut(240)).toBe('Coupée en 240 ms : réussi.')
    expect(describeCut(CUT_LIMIT_MS + 1)).toBe('Coupée en 301 ms : trop lent (300 ms au plus).')
  })
})

describe("la continuité de l'écoute", () => {
  it('compte le temps écouté, les trous et le micro devenu muet', () => {
    const watch = new Watch()
    for (let time = 0; time < 20; time += 0.02) {
      if (time > 5 && time < 6.5) continue
      watch.frame(time, time > 12 && time < 14 ? 0 : ROOM)
    }

    expect(watch.listenedSeconds).toBeCloseTo(20, 1)
    expect(watch.gaps).toBe(1)
    expect(watch.mutes).toBe(1)
    watch.finish(21)
    expect(watch.gaps).toBe(2)
  })

  it("ne prend pas un court silence numérique pour un micro muet", () => {
    const watch = new Watch()
    for (let time = 0; time < 5; time += 0.02) watch.frame(time, time > 2 && time < 2.5 ? 0 : ROOM)

    expect(watch.mutes).toBe(0)
  })
})

describe('le bloc à copier', () => {
  it('porte la marque, puis les mesures en JSON', () => {
    const block = resultBlock({
      phone: 'premier',
      platform: 'android',
      voice: 'synthetique',
      echoCancellation: true,
      cuts: [210, 250],
      selfTriggers: 0,
      watch: Object.assign(new Watch(), { listenedSeconds: 612.4, gaps: 0, mutes: 0 }),
      screenKeptOn: true,
      resumed: null,
    })

    expect(block.startsWith(RESULT_MARK)).toBe(true)
    expect(JSON.parse(block.slice(RESULT_MARK.length))).toEqual({
      version: 1,
      telephone: 'premier',
      plateforme: 'android',
      voix: 'synthetique',
      annulation_echo: true,
      coupures_ms: [210, 250],
      auto_declenchements: 0,
      ecoute_secondes: 612,
      trous: 0,
      micro_muet: 0,
      ecran_allume: true,
      reprise: null,
    })
  })
})
