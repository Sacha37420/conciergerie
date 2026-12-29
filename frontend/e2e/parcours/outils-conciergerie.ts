import { expect, type Locator, type Page } from '@playwright/test';
import type { Appel } from './api';
import { ouvrir, unique } from './outils';

const echapper = (texte: string) => texte.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

/** Un montant, quel que soit le nombre de zéros affichés après la virgule. */
export const montant = (valeur: string) => {
  const [entier, decimales = ''] = valeur.split('.');
  const utiles = decimales.replace(/0+$/, '');
  return new RegExp(`(^|\\s)${echapper(entier)}${utiles ? `[.,]${utiles}0*` : '([.,]0+)?'}\\s*€`);
};

/** Champ d'une fenêtre : ses intitulés ne sont pas reliés aux champs, d'où l'attribut `name`. */
export const champ = (page: Page, nom: string): Locator => page.locator(`.modal [name="${nom}"]`);

export async function enregistrer(page: Page): Promise<void> {
  await page.locator('.modal').getByRole('button', { name: 'Enregistrer', exact: true }).click();
}

/** Un bien à deux co-propriétaires, chacun avec son apport du 1er janvier 2025. */
export async function bienPartage(api: Appel, apports: [string, string], champs: object = {}) {
  const bien = unique('Villa');
  const noms = [unique('Alice'), unique('Bruno')];
  const { id } = await api('POST', 'biens/', { nom: bien, ...champs });
  const ids: number[] = [];
  for (const [i, nom] of noms.entries()) {
    const p = await api('POST', 'proprietaires/', { nom });
    await api('POST', 'parts-proprietaire/', { bien: id, proprietaire: p.id });
    await api('POST', 'apports-initiaux/', { bien: id, proprietaire: p.id, montant: apports[i], date: '2025-01-01' });
    ids.push(p.id);
  }
  return { id, bien, alice: noms[0], bruno: noms[1], ids };
}

/** Bilan d'un bien. La page charge d'abord le premier bien : l'attendre avant d'en choisir un autre. */
export async function ouvrirBilan(page: Page, bien: string): Promise<void> {
  await ouvrir(page, 'bilan');
  await expect(ligneBilan(page, 'Capital total du bien')).toBeVisible();
  await page.getByLabel('Bien :').selectOption({ label: bien });
  await expect(page.getByRole('heading', { name: bien })).toBeVisible();
}

export const ligneBilan = (page: Page, intitule: string): Locator =>
  page.locator('dt').filter({ hasText: new RegExp(`^\\s*${echapper(intitule)}\\s*$`) }).locator('xpath=following-sibling::dd[1]');

/** Capital et quote-part d'un co-propriétaire dans le grand livre. */
export async function verifierPart(page: Page, nom: string, capital: string, quotePart: string): Promise<void> {
  const cellules = page.getByRole('row').filter({ hasText: nom })
    .filter({ has: page.getByRole('button', { name: '+ Apport' }) }).getByRole('cell');
  await expect(cellules.nth(1)).toHaveText(montant(capital));
  await expect(cellules.nth(2)).toHaveText(quotePart);
}
