// Le capteur de la page d'essai des mains libres : il découpe le son du micro en trames de 20 ms et les envoie à
// la page avec l'heure de leur fin, à l'horloge du contexte audio (celle qui date aussi l'arrêt de la voix).

class Capteur extends AudioWorkletProcessor {
  #size = Math.round(sampleRate * 0.02)
  #frame = new Float32Array(this.#size)
  #filled = 0

  process(inputs) {
    const channel = inputs[0]?.[0]
    if (!channel) return true
    for (let index = 0; index < channel.length; index += 1) {
      this.#frame[this.#filled] = channel[index]
      this.#filled += 1
      if (this.#filled === this.#size) {
        const endTime = currentTime + (index + 1) / sampleRate
        // Le tampon passe à la page sans copie ; détaché, il ne se réutilise pas.
        this.port.postMessage({ samples: this.#frame, endTime }, [this.#frame.buffer])
        this.#frame = new Float32Array(this.#size)
        this.#filled = 0
      }
    }
    return true
  }
}

registerProcessor('capteur', Capteur)
