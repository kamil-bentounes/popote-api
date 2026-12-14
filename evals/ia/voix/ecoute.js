// La page d'écoute à l'aveugle de la voix de Popote (socle 0.6, J3), servie avec `ecoute.json` et les sons que
// `ops/ia_ecoute_voix.py pages` y dépose. Elle ne connaît que des codes : aucun nom de voix ni de modèle
// n'arrive jusqu'au téléphone. L'ordre des voix est tiré à nouveau pour chaque phrase.

export const BALLOT_MARK = 'POPOTE-ECOUTE v1 '
export const LISTENERS = [
  { value: 'proprietaire', label: 'Le propriétaire' },
  { value: 'seconde_personne', label: 'La seconde personne du foyer' },
]

/** Un entier de 0 à `bound` exclu, sans le biais du modulo. */
export function cryptoRandomInt(bound) {
  const limit = Math.floor(0x100000000 / bound) * bound
  const draw = new Uint32Array(1)
  do {
    crypto.getRandomValues(draw)
  } while (draw[0] >= limit)
  return draw[0] % bound
}

/** Une permutation de `items` (Fisher et Yates), tirée par `randomInt`. */
export function shuffled(items, randomInt) {
  const copy = [...items]
  for (let index = copy.length - 1; index > 0; index -= 1) {
    const other = randomInt(index + 1)
    ;[copy[index], copy[other]] = [copy[other], copy[index]]
  }
  return copy
}

/** Pour chaque phrase, les candidats dans un ordre tiré, numérotés de 1 à n : ce que la page montre. */
export function rounds(manifest, randomInt) {
  return manifest.phrases.map((phrase) => ({
    phrase,
    options: shuffled(manifest.candidats, randomInt).map((candidate, index) => ({
      label: `Voix ${index + 1}`,
      code: candidate.code,
      sound: candidate.appareil ? null : candidate.sons[phrase.id],
    })),
  }))
}

export function platformOf(userAgent) {
  if (/iPhone|iPad|iPod/.test(userAgent)) return 'ios'
  if (/Android/.test(userAgent)) return 'android'
  return 'autre'
}

/** La voix française de l'appareil, celle d'origine d'abord ; `null` s'il n'en a pas. */
export function frenchVoice(voices) {
  const french = voices.filter((voice) => voice.lang.toLowerCase().startsWith('fr'))
  return french.find((voice) => voice.localService) ?? french[0] ?? null
}

/** Le bloc à copier, ou `null` tant qu'une phrase n'a pas de choix ou que la personne n'est pas dite. */
export function ballotBlock({ draw, listener, platform, choices, phrases }) {
  if (!listener || phrases.some((phrase) => !choices[phrase.id])) return null
  const ballot = { version: 1, tirage: draw, auditeur: listener, plateforme: platform, choix: choices }
  return BALLOT_MARK + JSON.stringify(ballot)
}

function element(document, tag, properties = {}, children = []) {
  const node = Object.assign(document.createElement(tag), properties)
  node.append(...children)
  return node
}

export async function start(document, window) {
  const root = document.getElementById('ecoute')
  const response = await window.fetch('ecoute.json', { cache: 'no-store' })
  if (!response.ok) {
    root.textContent = "La page d'écoute ne trouve pas ses phrases : la republier."
    return
  }
  const manifest = await response.json()
  const platform = platformOf(window.navigator.userAgent)
  const choices = {}
  let listener = null
  let playing = null

  const stop = () => {
    playing?.pause()
    playing = null
    window.speechSynthesis?.cancel()
  }
  const deviceVoice = () => frenchVoice(window.speechSynthesis?.getVoices() ?? [])
  const play = (option, text) => {
    stop()
    if (option.sound) {
      playing = new window.Audio(option.sound)
      playing.play()
      return
    }
    const utterance = new window.SpeechSynthesisUtterance(text)
    utterance.lang = 'fr-FR'
    utterance.voice = deviceVoice()
    window.speechSynthesis.speak(utterance)
  }

  const result = element(document, 'textarea', { readOnly: true, rows: 4, hidden: true })
  const copy = element(document, 'button', { type: 'button', textContent: 'Copier', hidden: true })
  const refresh = () => {
    const block = ballotBlock({
      draw: manifest.tirage,
      listener,
      platform,
      choices,
      phrases: manifest.phrases,
    })
    result.hidden = copy.hidden = block === null
    result.value = block ?? ''
  }
  copy.addEventListener('click', () => window.navigator.clipboard.writeText(result.value))

  const who = element(document, 'fieldset', {}, [element(document, 'legend', { textContent: 'Qui écoute ?' })])
  for (const { value, label } of LISTENERS) {
    const input = element(document, 'input', { type: 'radio', name: 'auditeur', value })
    input.addEventListener('change', () => {
      listener = value
      refresh()
    })
    who.append(element(document, 'label', {}, [input, ` ${label}`]))
  }
  root.append(who)

  const noDevice = !window.speechSynthesis
  for (const [number, { phrase, options }] of rounds(manifest, cryptoRandomInt).entries()) {
    const card = element(document, 'fieldset', {}, [
      element(document, 'legend', { textContent: `Phrase ${number + 1} sur ${manifest.phrases.length}` }),
      element(document, 'p', { className: 'phrase', textContent: phrase.texte }),
    ])
    for (const option of options) {
      const listen = element(document, 'button', { type: 'button', textContent: `Écouter la ${option.label.toLowerCase()}` })
      listen.disabled = option.sound === null && noDevice
      listen.addEventListener('click', () => play(option, phrase.texte))
      const pick = element(document, 'input', { type: 'radio', name: phrase.id, value: option.code })
      pick.addEventListener('change', () => {
        choices[phrase.id] = option.code
        refresh()
      })
      card.append(
        element(document, 'div', { className: 'option' }, [
          listen,
          element(document, 'label', {}, [pick, ` Je préfère la ${option.label.toLowerCase()}`]),
        ]),
      )
    }
    root.append(card)
  }
  root.append(
    element(document, 'p', {
      textContent:
        'Quand chaque phrase a son choix, ton résultat apparaît ici : copie-le et envoie-le au propriétaire.',
    }),
    result,
    copy,
  )
}

// Chargée par la page, elle démarre ; importée par les tests (Node), elle ne fait rien.
if (typeof document !== 'undefined') start(document, window)
