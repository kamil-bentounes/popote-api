// Un champ du corps JSON d'une réponse, ou null quand le corps n'en est pas un (un proxy, un délai).
export function fieldOf(response, field) {
  try {
    return response.json(field) ?? null;
  } catch {
    return null;
  }
}

// Le code stable d'une réponse d'erreur de l'API.
export function problemCode(response) {
  return fieldOf(response, 'code');
}
