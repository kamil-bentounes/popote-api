/**
 * Le jour, le mois et l'année tels que la BASE les compte : à Paris.
 *
 * Les fonctions de charges lisent `now() at time zone 'Europe/Paris'`. `new Date().getMonth()` lit le
 * fuseau du poste, UTC en CI : entre minuit et 1 h (2 h l'été) le 1er du mois, il dit encore le mois
 * d'avant et le test attend des dépenses que la base ne produit pas.
 */

/** « 2026-12-01 ». */
export function jourDeParis(instant: Date = new Date()): string {
  return instant.toLocaleDateString('sv-SE', { timeZone: 'Europe/Paris' })
}

/** « 2026-12-01 » : le premier jour du mois en cours à Paris. */
export function moisCourantDeParis(instant?: Date): string {
  return `${jourDeParis(instant).slice(0, 7)}-01`
}

export function anneeDeParis(instant?: Date): number {
  return Number(jourDeParis(instant).slice(0, 4))
}

/** De 1 à 12. */
export function numeroDuMoisDeParis(instant?: Date): number {
  return Number(jourDeParis(instant).slice(5, 7))
}
