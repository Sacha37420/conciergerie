import { test, expect } from '@playwright/test';
import { ouvrirAvecApi } from './api';
import { ouvrir, surveiller, unique } from './outils';
import { champ, enregistrer } from './outils-conciergerie';

test('le gestionnaire enregistre un bien avec son co-propriétaire et son appartement', async ({ page }) => {
  const surveillance = surveiller(page);
  const api = await ouvrirAvecApi(page, 'entreprises');
  const proprietaire = unique('Claire');
  await api('POST', 'proprietaires/', { nom: proprietaire });
  const bien = unique('Maison');
  const appartement = unique('Studio');

  await ouvrir(page, 'biens');
  await page.getByRole('button', { name: '+ Nouveau bien' }).click();
  await champ(page, 'nom').fill(bien);
  await champ(page, 'ville').fill('Annecy');
  await champ(page, 'commission_gestion_pct').fill('12.5');
  await enregistrer(page);
  await expect(page.locator('.modal')).toHaveCount(0);

  const carte = page.locator('.bien-card').filter({ hasText: bien });
  await carte.getByRole('heading', { name: bien }).click();
  await carte.getByRole('button', { name: '+ Co-propriétaire' }).click();
  await champ(page, 'proprietaire').selectOption({ label: proprietaire });
  await enregistrer(page);
  await expect(carte.getByRole('row').filter({ hasText: proprietaire })).toBeVisible();

  await carte.getByRole('button', { name: '+ Appartement' }).click();
  await champ(page, 'nom').fill(appartement);
  await champ(page, 'capacite').fill('4');
  await enregistrer(page);
  await expect(carte.getByText('1 appartement(s)')).toBeVisible();

  await page.reload();
  await carte.getByRole('heading', { name: bien }).click();
  await expect(carte).toContainText('Annecy');
  await expect(carte.getByRole('row').filter({ hasText: proprietaire })).toBeVisible();
  const ligne = carte.getByRole('row').filter({ hasText: appartement });
  await expect(ligne.getByRole('cell').nth(1)).toHaveText('4');
  await expect(ligne).toContainText('Non configuré');
  await carte.getByRole('button', { name: 'Modifier' }).first().click();
  await expect(champ(page, 'commission_gestion_pct')).toHaveValue('12.50');
  surveillance.verifier();
});
