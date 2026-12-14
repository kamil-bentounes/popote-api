// Des signaux fabriqués : une voix de synthèse (assez proche d'une voix pour le détecteur, sans les mots), du
// bruit et des sons purs. La page d'essai fait parler Popote avec cette voix quand le dossier n'a pas de
// `popote.wav` ; les tests en font des pièces bruyantes. Le hasard est semé : un essai se rejoue.

const VOWELS = [
  [750, 1300, 2500],
  [400, 2000, 2600],
  [280, 2250, 2900],
  [450, 800, 2600],
  [320, 800, 2300],
]
const BANDWIDTHS = [80, 100, 150]
const HIGHEST_HARMONIC_HZ = 4000
const RAMP_SECONDS = 0.02

/** Un tirage reproductible dans [0, 1) (mulberry32). */
export function seededRandom(seed) {
  let state = seed >>> 0
  return () => {
    state = (state + 0x6d2b79f5) >>> 0
    let value = Math.imul(state ^ (state >>> 15), 1 | state)
    value ^= value + Math.imul(value ^ (value >>> 7), 61 | value)
    return ((value ^ (value >>> 14)) >>> 0) / 0x100000000
  }
}

const between = (random, low, high) => low + (high - low) * random()

function envelopeGain(frequency, formants) {
  return formants.reduce(
    (gain, formant, index) => gain + 1 / (1 + ((frequency - formant) / BANDWIDTHS[index]) ** 2) / (index + 1),
    0,
  )
}

/** Des syllabes voisées (hauteur qui glisse, voyelle tirée) séparées de courts silences, de valeur efficace
 * `level` sur les syllabes. */
export function syntheticVoice(sampleRate, seconds, random, level) {
  const signal = new Float32Array(Math.round(seconds * sampleRate))
  const ramp = RAMP_SECONDS * sampleRate
  let position = 0
  let voiced = 0
  let energy = 0
  while (position < signal.length) {
    const length = Math.min(Math.round(between(random, 0.12, 0.26) * sampleRate), signal.length - position)
    const formants = VOWELS[Math.floor(random() * VOWELS.length)]
    const startPitch = between(random, 100, 220)
    const endPitch = startPitch * between(random, 0.8, 1.2)
    const harmonics = Math.floor(Math.min(HIGHEST_HARMONIC_HZ, sampleRate / 2 - 200) / Math.max(startPitch, endPitch))
    const gains = Array.from({ length: harmonics }, (_, index) => envelopeGain((index + 1) * startPitch, formants))
    let phase = 0
    for (let index = 0; index < length; index += 1) {
      phase += (2 * Math.PI * (startPitch + ((endPitch - startPitch) * index) / length)) / sampleRate
      let sample = 0
      for (let harmonic = 0; harmonic < harmonics; harmonic += 1) sample += gains[harmonic] * Math.sin((harmonic + 1) * phase)
      const shape = Math.min(1, index / ramp, (length - index) / ramp)
      signal[position + index] = shape * (sample + 0.05 * (random() * 2 - 1))
      energy += signal[position + index] ** 2
    }
    voiced += length
    position += length + Math.round(between(random, 0.03, 0.09) * sampleRate)
  }
  const scale = level / Math.sqrt(energy / Math.max(voiced, 1))
  return signal.map((sample) => sample * scale)
}

/** Un bruit blanc de valeur efficace `level`. */
export function whiteNoise(sampleRate, seconds, level, random) {
  const amplitude = level * Math.sqrt(3)
  return Float32Array.from({ length: Math.round(seconds * sampleRate) }, () => amplitude * (random() * 2 - 1))
}

/** Un son pur de valeur efficace `level`. */
export function tone(sampleRate, seconds, frequency, level) {
  const amplitude = level * Math.SQRT2
  return Float32Array.from(
    { length: Math.round(seconds * sampleRate) },
    (_, index) => amplitude * Math.sin((2 * Math.PI * frequency * index) / sampleRate),
  )
}

export function silence(sampleRate, seconds) {
  return new Float32Array(Math.round(seconds * sampleRate))
}

/** La somme des signaux, à la longueur du plus long. */
export function mix(...signals) {
  const sum = new Float32Array(Math.max(...signals.map((signal) => signal.length)))
  for (const signal of signals) signal.forEach((sample, index) => (sum[index] += sample))
  return sum
}

/** Le signal en trames de 20 ms, chacune avec l'heure de sa fin, comme le capteur de la page les envoie. */
export function* framesOf(signal, sampleRate) {
  const size = Math.round(sampleRate * 0.02)
  for (let start = 0; start + size <= signal.length; start += size) {
    yield [signal.subarray(start, start + size), (start + size) / sampleRate]
  }
}
