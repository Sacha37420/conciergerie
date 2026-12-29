/**
 * Mise en place par l'API : crée les données dont un test a besoin sans repasser par des écrans déjà
 * éprouvés ailleurs. Le geste testé, lui, passe toujours par l'écran.
 */
import type { Page } from '@playwright/test';
import { ouvrir } from './outils';

const API = process.env.ESSAI_API_URL ?? '';

export type Appel = <T = { id: number }>(methode: string, chemin: string, corps?: unknown) => Promise<T>;

/** Ouvre `chemin` et rend un appel d'API fait par la page elle-même, avec le jeton qu'elle vient d'utiliser. */
export async function ouvrirAvecApi(page: Page, chemin = ''): Promise<Appel> {
  const requete = page.waitForRequest((r) => r.url().startsWith(API) && !!r.headers()['authorization']);
  await ouvrir(page, chemin);
  const jeton = (await requete).headers()['authorization'];
  return (methode, route, corps) => page.evaluate(async ({ url, methode, jeton, corps }) => {
    const r = await fetch(url, {
      method: methode, headers: { Authorization: jeton, 'Content-Type': 'application/json' },
      body: corps === undefined ? undefined : JSON.stringify(corps),
    });
    const texte = await r.text();
    if (!r.ok) throw new Error(`${methode} ${url} : ${r.status} ${texte.slice(0, 300)}`);
    return texte ? JSON.parse(texte) : null;
  }, { url: `${API}api/${route}`, methode, jeton, corps });
}

/** Jour (AAAA-MM-JJ) à Paris, décalé de `delta` jours. */
export function jour(delta = 0): string {
  return new Intl.DateTimeFormat('sv-SE', { timeZone: 'Europe/Paris' }).format(new Date(Date.now() + delta * 86_400_000));
}
