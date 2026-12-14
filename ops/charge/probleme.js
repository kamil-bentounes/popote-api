// Le code stable d'une réponse d'erreur de l'API, ou null quand le corps n'en est pas une (un proxy, un délai).
export function problemCode(response) {
  try {
    return response.json('code');
  } catch {
    return null;
  }
}
