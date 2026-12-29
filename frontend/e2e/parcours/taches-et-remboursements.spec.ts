import { test, expect } from '@playwright/test';
import { ouvrirAvecApi } from './api';
import { ouvrir, surveiller, unique } from './outils';
import { bienPartage, champ, enregistrer, ligneBilan, montant, ouvrirBilan } from './outils-conciergerie';

test('une tâche sans date prévue s’enregistre : seuls le titre et le bien sont obligatoires', async ({ page }) => {
  const surveillance = surveiller(page);
  const api = await ouvrirAvecApi(page, 'entreprises');
  const bien = unique('Chalet');
  await api('POST', 'biens/', { nom: bien });
  const titre = unique('Ramonage');

  await ouvrir(page, 'taches');
  await page.getByRole('button', { name: '+ Nouvelle tâche' }).click();
  await champ(page, 'titre').fill(titre);
  await champ(page, 'bien').selectOption({ label: bien });
  await enregistrer(page);
  await expect(page.locator('.modal')).toHaveCount(0);

  await page.reload();
  const tache = page.locator('.bien-card').filter({ hasText: titre });
  await expect(tache).toContainText(bien);
  await expect(tache).toContainText('À faire');
  surveillance.verifier();
});

test('un frais avancé par un co-propriétaire lui est remboursé et n’est plus réclamé', async ({ page }) => {
  const surveillance = surveiller(page);
  const api = await ouvrirAvecApi(page, 'entreprises');
  const b = await bienPartage(api, ['600.00', '400.00']);
  const tache = await api('POST', 'taches/', { bien: b.id, titre: unique('Plomberie') });
  await api('POST', 'frais/', {
    tache: tache.id, libelle: 'Joints et robinet', montant_fixe: '80.50', payeur: 'proprietaire',
    proprietaire_payeur: b.ids[0], date_paiement: '2025-02-01',
  });

  await ouvrir(page, 'remboursements');
  const enAttente = page.locator('.card').filter({ hasText: b.alice })
    .filter({ has: page.getByRole('button', { name: 'Enregistrer un remboursement' }) });
  await expect(enAttente.getByRole('heading')).toContainText('80.50 €');
  await enAttente.getByRole('button', { name: 'Enregistrer un remboursement' }).click();
  await expect(champ(page, 'montant')).toHaveValue('80.5');
  await enregistrer(page);
  await expect(page.locator('.modal')).toHaveCount(0);

  await page.reload();
  const versement = page.getByRole('row').filter({ hasText: b.alice });
  await expect(versement).toContainText('80.50 €');
  await expect(versement).toContainText('virement');
  await expect(enAttente).toHaveCount(0);

  // La maison a rendu l'argent : le capital du bien baisse d'autant.
  await ouvrirBilan(page, b.bien);
  await expect(ligneBilan(page, 'Capital total du bien')).toHaveText(montant('919.50'));
  surveillance.verifier();
});
