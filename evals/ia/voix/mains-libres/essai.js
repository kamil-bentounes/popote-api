// La page d'essai des mains libres (socle 0.6, J5), ouverte sur chacun des deux téléphones du propriétaire. Elle
// mesure ce que les mains libres demandent (spec Cuisiner, § 11.5, K-C6) : Popote se tait en 300 ms au plus
// quand on parle par-dessus, sa propre voix ne la déclenche pas, l'écoute tient dix minutes, écran allumé, et
// reprend après un passage en arrière-plan. Elle n'envoie rien : le son reste dans le téléphone, et le bloc de
// mesures se copie à la main. `ops/ia_mains_libres.py` en tire la décision.

import { FRAME_SECONDS, SpeechDetector, rms } from './detecteur.js'
import { seededRandom, syntheticVoice } from './signaux.js'

export const RESULT_MARK = 'POPOTE-MAINS-LIBRES v1 '
export const CUT_LIMIT_MS = 300
export const CUT_ROUNDS = 5
export const ENDURANCE_SECONDS = 600
// Aucune trame pendant une demi-seconde : l'écoute a un trou.
const GAP_SECONDS = 0.5
// Des trames toutes nulles pendant une seconde : le micro s'est tu (un iPhone, après un son de l'appli).
const MUTE_SECONDS = 1
const QUIET_SECONDS = 2
const ECHO_SECONDS = 15
const ROUND_TIMEOUT_SECONDS = 20
const RESUME_WAIT_SECONDS = 3
const SPOKEN_EVERY_SECONDS = 60
const SPOKEN_SECONDS = 4
const VOICE_LEVEL = 0.1

/** Du début de la parole jusqu'au silence du haut-parleur, latences annoncées du micro et de la sortie
 * comprises. */
export function cutDelayMs({ onset, stoppedAt, inputLatency, outputLatency }) {
  return Math.round((stoppedAt - onset + (inputLatency ?? 0) + (outputLatency ?? 0)) * 1000)
}

export function describeCut(milliseconds) {
  return milliseconds <= CUT_LIMIT_MS
    ? `Coupée en ${milliseconds} ms : réussi.`
    : `Coupée en ${milliseconds} ms : trop lent (${CUT_LIMIT_MS} ms au plus).`
}

/** Ce que l'écoute a tenu : sa durée, ses trous et les moments où le micro s'est tu. */
export class Watch {
  listenedSeconds = 0
  gaps = 0
  mutes = 0
  last = null
  #first = null
  #silentSince = null
  #muted = false

  frame(time, level) {
    this.#first ??= time
    this.finish(time)
    this.last = time
    this.listenedSeconds = time - this.#first + FRAME_SECONDS
    if (level > 0) {
      this.#silentSince = null
      this.#muted = false
      return
    }
    this.#silentSince ??= time
    if (!this.#muted && time - this.#silentSince >= MUTE_SECONDS) {
      this.mutes += 1
      this.#muted = true
    }
  }

  /** Compte le trou depuis la dernière trame, s'il y en a un. */
  finish(time) {
    if (this.last !== null && time - this.last > GAP_SECONDS) this.gaps += 1
  }
}

export function resultBlock({ phone, platform, voice, echoCancellation, cuts, selfTriggers, watch, screenKeptOn, resumed }) {
  const result = {
    version: 1,
    telephone: phone,
    plateforme: platform,
    voix: voice,
    annulation_echo: echoCancellation,
    coupures_ms: cuts,
    auto_declenchements: selfTriggers,
    ecoute_secondes: Math.floor(watch.listenedSeconds),
    trous: watch.gaps,
    micro_muet: watch.mutes,
    ecran_allume: screenKeptOn,
    reprise: resumed,
  }
  return RESULT_MARK + JSON.stringify(result)
}

function platformOf(userAgent) {
  if (/iPhone|iPad|iPod/.test(userAgent)) return 'ios'
  if (/Android/.test(userAgent)) return 'android'
  return 'autre'
}

const sleep = (window, seconds) => new Promise((resolve) => window.setTimeout(resolve, seconds * 1000))

function nextVisibility(document, state) {
  return new Promise((resolve) => {
    const changed = () => {
      if (document.visibilityState !== state) return
      document.removeEventListener('visibilitychange', changed)
      resolve()
    }
    document.addEventListener('visibilitychange', changed)
  })
}

/** La voix de Popote : `popote.wav` si le dossier publié en a un, sinon la voix de synthèse. */
async function popoteVoice(window, context) {
  const response = await window.fetch('popote.wav', { cache: 'no-store' }).catch(() => null)
  if (response?.ok) return { kind: 'fichier', buffer: await context.decodeAudioData(await response.arrayBuffer()) }
  const samples = syntheticVoice(context.sampleRate, 20, seededRandom(Date.now()), VOICE_LEVEL)
  const buffer = context.createBuffer(1, samples.length, context.sampleRate)
  buffer.copyToChannel(samples, 0)
  return { kind: 'synthetique', buffer }
}

async function trial(document, window, phone, show) {
  const context = new window.AudioContext()
  let stream = null
  try {
    await context.audioWorklet.addModule('capteur.js')
    stream = await window.navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
    })
    return await measure(document, window, phone, show, context, stream)
  } finally {
    // Même si l'essai s'arrête en route, le micro se rend.
    for (const track of stream?.getTracks() ?? []) track.stop()
    await context.close()
  }
}

async function measure(document, window, phone, show, context, stream) {
  const [track] = stream.getAudioTracks()
  const settings = track.getSettings()
  const voice = await popoteVoice(window, context)
  const capteur = new window.AudioWorkletNode(context, 'capteur')
  // Le capteur doit mener à la sortie pour être joué ; il y mène sans bruit.
  const muted = context.createGain()
  muted.gain.value = 0
  context.createMediaStreamSource(stream).connect(capteur).connect(muted).connect(context.destination)

  const detector = new SpeechDetector(context.sampleRate)
  const watch = new Watch()
  const listeners = new Set()
  capteur.port.onmessage = ({ data }) => {
    watch.frame(data.endTime, rms(data.samples))
    const event = detector.push(data.samples, data.endTime)
    if (event) for (const listener of listeners) listener(event)
  }
  const onSpeech = (listener) => {
    listeners.add(listener)
    return () => listeners.delete(listener)
  }

  let speaking = null
  const stopSpeaking = () => {
    speaking?.stop()
    speaking = null
  }
  const speak = (seconds) => {
    stopSpeaking()
    const source = context.createBufferSource()
    source.buffer = voice.buffer
    source.loop = true
    source.connect(context.destination)
    source.start()
    if (seconds) source.stop(context.currentTime + seconds)
    speaking = source
  }

  let backgroundAllowed = false
  let screenKeptOn = 'wakeLock' in window.navigator
  const keepScreenOn = async () => {
    try {
      const lock = await window.navigator.wakeLock.request('screen')
      lock.addEventListener('release', () => {
        if (document.visibilityState === 'visible') screenKeptOn = false
      })
    } catch {
      screenKeptOn = false
    }
  }
  if (screenKeptOn) await keepScreenOn()
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') {
      if (screenKeptOn) keepScreenOn()
    } else if (!backgroundAllowed) {
      // L'écran s'est éteint, ou la personne est partie hors de l'étape prévue.
      screenKeptOn = false
    }
  })

  show.step('1 sur 4 : l’écho', 'Ne dis rien : Popote parle quinze secondes, le téléphone ne doit pas croire que tu parles.')
  await sleep(window, QUIET_SECONDS)
  let selfTriggers = 0
  const offEcho = onSpeech((event) => {
    if (event.type === 'start') selfTriggers += 1
  })
  speak(ECHO_SECONDS)
  await sleep(window, ECHO_SECONDS)
  offEcho()
  show.note(`Écho : ${selfTriggers} faux départ${selfTriggers > 1 ? 's' : ''}.`)

  const cuts = []
  for (let round = 1; round <= CUT_ROUNDS; round += 1) {
    show.step(`2 sur 4 : la coupure (${round} sur ${CUT_ROUNDS})`, 'Popote parle : coupe-la en parlant par-dessus, à voix normale (« Popote, stop »).')
    await sleep(window, QUIET_SECONDS)
    const delay = await new Promise((resolve) => {
      const timer = window.setTimeout(() => {
        off()
        stopSpeaking()
        resolve(null)
      }, ROUND_TIMEOUT_SECONDS * 1000)
      const off = onSpeech((event) => {
        if (event.type !== 'start') return
        stopSpeaking()
        const stoppedAt = context.currentTime
        off()
        window.clearTimeout(timer)
        resolve(
          cutDelayMs({
            onset: event.onset,
            stoppedAt,
            inputLatency: settings.latency,
            outputLatency: context.outputLatency ?? context.baseLatency,
          }),
        )
      })
      speak()
    })
    if (delay === null) {
      show.note(`Coupure ${round} : rien entendu en ${ROUND_TIMEOUT_SECONDS} secondes.`)
      continue
    }
    cuts.push(delay)
    show.note(`Coupure ${round} : ${describeCut(delay)}`)
    while (detector.speaking) await sleep(window, 0.1)
  }

  show.step('3 sur 4 : l’arrière-plan', 'Passe sur une autre appli une dizaine de secondes, puis reviens ici.')
  backgroundAllowed = true
  await nextVisibility(document, 'hidden')
  await nextVisibility(document, 'visible')
  backgroundAllowed = false
  await context.resume().catch(() => {})
  await sleep(window, RESUME_WAIT_SECONDS)
  const resumed =
    context.state === 'running' &&
    track.readyState === 'live' &&
    !track.muted &&
    watch.last !== null &&
    context.currentTime - watch.last < 1
  show.note(resumed ? "Retour d'arrière-plan : l'écoute a repris seule." : "Retour d'arrière-plan : l'écoute n'a pas repris.")

  show.step('4 sur 4 : dix minutes', 'Pose le téléphone, écran allumé, et fais autre chose ; parle quand tu veux. Popote dit une phrase chaque minute.')
  let heard = 0
  const offEndurance = onSpeech((event) => {
    if (event.type !== 'start') return
    stopSpeaking()
    heard += 1
  })
  const finished = show.finishEarly()
  const startedAt = window.performance.now()
  let elapsed = 0
  let nextSpoken = SPOKEN_EVERY_SECONDS
  while (elapsed < ENDURANCE_SECONDS && !finished.asked) {
    if (elapsed >= nextSpoken) {
      speak(SPOKEN_SECONDS)
      nextSpoken += SPOKEN_EVERY_SECONDS
    }
    show.countdown(ENDURANCE_SECONDS - elapsed, heard)
    await sleep(window, 1)
    elapsed = Math.floor((window.performance.now() - startedAt) / 1000)
  }
  offEndurance()
  stopSpeaking()
  watch.finish(context.currentTime)

  return resultBlock({
    phone,
    platform: platformOf(window.navigator.userAgent),
    voice: voice.kind,
    echoCancellation: settings.echoCancellation === true,
    cuts,
    selfTriggers,
    watch,
    screenKeptOn,
    resumed,
  })
}

export function start(document, window) {
  const byId = (id) => document.getElementById(id)
  const step = byId('etape')
  const instruction = byId('consigne')
  const measures = byId('mesures')
  const finish = byId('finir')
  const result = byId('resultat')
  const copy = byId('copier')
  const show = {
    step(title, text) {
      step.textContent = title
      instruction.textContent = text
    },
    note(text) {
      measures.append(Object.assign(document.createElement('li'), { textContent: text }))
    },
    countdown(seconds, heard) {
      const minutes = Math.ceil(seconds / 60)
      instruction.textContent = `Encore ${minutes} minute${minutes > 1 ? 's' : ''}. Paroles entendues : ${heard}.`
    },
    finishEarly() {
      const state = { asked: false }
      finish.hidden = false
      finish.addEventListener('click', () => (state.asked = true), { once: true })
      return state
    },
  }
  copy.addEventListener('click', () => window.navigator.clipboard.writeText(result.value))
  byId('commencer').addEventListener('click', async (event) => {
    const phone = document.querySelector('input[name="telephone"]:checked')?.value
    if (!phone) {
      show.step('Avant de commencer', 'Dis de quel téléphone il s’agit.')
      return
    }
    event.currentTarget.disabled = true
    try {
      result.value = await trial(document, window, phone, show)
      finish.hidden = true
      show.step('Fini', 'Copie ton résultat et envoie-le au propriétaire.')
      result.hidden = copy.hidden = false
    } catch (error) {
      show.step("L'essai s'arrête", `${error.name} : ${error.message}. Recharge la page pour recommencer.`)
    }
  })
}

// Chargée par la page, elle démarre ; importée par les tests (Node), elle ne fait rien.
if (typeof document !== 'undefined') start(document, window)
