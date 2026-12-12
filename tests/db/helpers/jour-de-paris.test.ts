import { describe, expect, it } from 'vitest'
import { anneeDeParis, jourDeParis, moisCourantDeParis, numeroDuMoisDeParis } from './jour-de-paris'

describe('le jour à Paris', () => {
  it('passe au mois suivant à minuit à Paris, pas à minuit UTC', () => {
    // 23 h 30 UTC le 30 novembre : 0 h 30 à Paris le 1er décembre (heure d'hiver).
    const instant = new Date('2026-11-30T23:30:00Z')
    expect(jourDeParis(instant)).toBe('2026-12-01')
    expect(moisCourantDeParis(instant)).toBe('2026-12-01')
    expect(numeroDuMoisDeParis(instant)).toBe(12)
  })

  it('passe à l’année suivante à minuit à Paris', () => {
    const instant = new Date('2026-12-31T23:30:00Z')
    expect(anneeDeParis(instant)).toBe(2027)
    expect(numeroDuMoisDeParis(instant)).toBe(1)
  })

  it('suit l’heure d’été : 22 h 30 UTC le 31 mai est le 1er juin à Paris', () => {
    expect(jourDeParis(new Date('2026-05-31T22:30:00Z'))).toBe('2026-06-01')
  })
})
