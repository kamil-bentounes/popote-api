// Le détecteur de parole de la page d'essai des mains libres (socle 0.6, J5). Il juge des trames de 20 ms :
// une trame est de la parole si elle est voisée (une hauteur entre 80 et 400 Hz) et nettement plus forte que le
// bruit de la pièce, appris en continu. Quatre trames de suite (80 ms) disent qu'une personne parle : un choc
// bref ou un bruit régulier ne suffisent pas, et ce que l'annulation d'écho laisse de la voix de Popote reste
// sous la marge.

export const FRAME_SECONDS = 0.02
const ANALYSIS_RATE = 12_000
const PITCH_MIN_HZ = 80
const PITCH_MAX_HZ = 400
const VOICED = 0.5
// Quatre fois la valeur efficace du bruit de la pièce (12 dB), et jamais sous -54 dBFS.
const MARGIN = 4
const QUIETEST = 0.002
const CONFIRM_FRAMES = 4
const HANGOVER_FRAMES = 15
// Les premières trames apprennent le bruit de la pièce sans rien juger.
const WARMUP_FRAMES = 15
const FLOOR_RISE = 0.02
const FLOOR_FALL = 0.2

export function rms(samples) {
  let energy = 0
  for (const sample of samples) energy += sample * sample
  return Math.sqrt(energy / Math.max(samples.length, 1))
}

/** À quel point `samples` est périodique dans les hauteurs de la voix, de 0 (bruit) à 1 (son pur). */
export function voicing(samples, sampleRate) {
  // Moyenner par paquets ramène à environ 12 kHz et coupe le haut du spectre, où la voix n'a plus sa hauteur.
  const step = Math.max(1, Math.round(sampleRate / ANALYSIS_RATE))
  const rate = sampleRate / step
  const reduced = new Float32Array(Math.floor(samples.length / step))
  for (let index = 0; index < reduced.length; index += 1) {
    let sum = 0
    for (let offset = 0; offset < step; offset += 1) sum += samples[index * step + offset]
    reduced[index] = sum / step
  }
  const mean = reduced.reduce((total, sample) => total + sample, 0) / Math.max(reduced.length, 1)
  for (let index = 0; index < reduced.length; index += 1) reduced[index] -= mean
  let best = 0
  const longest = Math.min(Math.floor(rate / PITCH_MIN_HZ), Math.floor(reduced.length / 2))
  for (let lag = Math.ceil(rate / PITCH_MAX_HZ); lag <= longest; lag += 1) {
    let product = 0
    let head = 0
    let tail = 0
    for (let index = 0; index + lag < reduced.length; index += 1) {
      product += reduced[index] * reduced[index + lag]
      head += reduced[index] * reduced[index]
      tail += reduced[index + lag] * reduced[index + lag]
    }
    if (head > 0 && tail > 0) best = Math.max(best, product / Math.sqrt(head * tail))
  }
  return best
}

export class SpeechDetector {
  #sampleRate
  #previous = null
  #floor = 0
  #frames = 0
  #run = 0
  #runStart = 0
  #quiet = 0
  speaking = false

  constructor(sampleRate) {
    this.#sampleRate = sampleRate
  }

  /** Juge la trame qui finit à `endTime` (secondes) ; rend `{type: 'start', onset}`, `{type: 'end'}` ou `null`. */
  push(samples, endTime) {
    const level = rms(samples)
    const window = this.#previous === null ? samples : concatenated(this.#previous, samples)
    this.#previous = samples.slice()
    this.#frames += 1
    if (this.#frames <= WARMUP_FRAMES) {
      this.#floor += (level - this.#floor) / this.#frames
      return null
    }
    const speech =
      level >= Math.max(QUIETEST, this.#floor * MARGIN) && voicing(window, this.#sampleRate) >= VOICED
    if (this.speaking) {
      this.#quiet = speech ? 0 : this.#quiet + 1
      if (this.#quiet < HANGOVER_FRAMES) return null
      this.speaking = false
      this.#run = 0
      return { type: 'end' }
    }
    if (!speech) {
      this.#run = 0
      this.#floor += (level - this.#floor) * (level < this.#floor ? FLOOR_FALL : FLOOR_RISE)
      return null
    }
    if (this.#run === 0) this.#runStart = endTime - samples.length / this.#sampleRate
    this.#run += 1
    if (this.#run < CONFIRM_FRAMES) return null
    this.speaking = true
    this.#quiet = 0
    return { type: 'start', onset: this.#runStart }
  }
}

function concatenated(first, second) {
  const both = new Float32Array(first.length + second.length)
  both.set(first)
  both.set(second, first.length)
  return both
}
