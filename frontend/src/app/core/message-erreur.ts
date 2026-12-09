import { HttpErrorResponse } from '@angular/common/http';

/**
 * Message lisible tiré d'un refus de l'API : le premier message de validation
 * (global, `detail`, puis celui d'un champ), sinon `defaut`. Jamais le corps
 * brut de la réponse, ni le nom technique d'un champ.
 */
export function messageErreur(err: unknown, defaut: string): string {
  const corps = err instanceof HttpErrorResponse ? err.error : null;
  if (!corps || typeof corps !== 'object') return defaut;
  const premier = (v: unknown): string | null =>
    typeof v === 'string' ? v : Array.isArray(v) && typeof v[0] === 'string' ? v[0] : null;
  const valeurs = corps as Record<string, unknown>;
  const message = premier(valeurs['non_field_errors']) ?? premier(valeurs['detail'])
    ?? Object.values(valeurs).map(premier).find(m => m !== null);
  return message ?? defaut;
}
