import { test, expect } from '@playwright/test';
import { ouvrirAvecApi } from './api';
import { ouvrir, surveiller, unique } from './outils';
import { bienPartage, champ, enregistrer, ligneBilan, montant, ouvrirBilan, verifierPart } from './outils-conciergerie';

test('un séjour encaissé enrichit chacun selon sa part, et un versement réduit celle de qui le reçoit', async ({ page }) => {
  const surveillance = surveiller(page);
  const api = await ouvrirAvecApi(page, 'entreprises');
  const b = await bienPartage(api, ['3000.00', '1000.00'], { commission_gestion_pct: '10' });
  await api('POST', 'appartements/', { bien: b.id, nom: 'Studio' });

  await ouvrir(page, 'reservations');
  await page.getByRole('button', { name: '+ Réservation manuelle' }).click();
  await champ(page, 'appartement').selectOption({ label: `${b.bien} — Studio` });
  await champ(page, 'date_debut').fill('2025-02-10');
  await champ(page, 'date_fin').fill('2025-02-17');
  await champ(page, 'montant_revenu').fill('1000');
  await enregistrer(page);
  // Garde-fou : un revenu sans date d'encaissement n'aurait pas sa place dans le grand livre.
  await expect(page.getByRole('alert')).toContainText('doivent être renseignés ensemble');
  await champ(page, 'date_paiement').fill('2025-02-20');
  await enregistrer(page);
  await expect(page.locator('.modal')).toHaveCount(0);
  const sejour = page.getByRole('row').filter({ hasText: b.bien });
  await expect(sejour).toContainText('2025-02-10');
  await expect(sejour).toContainText('Confirmée');

  // 1 000 € moins 10 % de commission = 900 €, répartis 75 % / 25 % comme les apports.
  await ouvrirBilan(page, b.bien);
  await expect(ligneBilan(page, 'Revenus (séjours renseignés)')).toHaveText(montant('1000'));
  await expect(ligneBilan(page, 'Capital total du bien')).toHaveText(montant('4900'));
  await verifierPart(page, b.alice, '3675', '75 %');
  await verifierPart(page, b.bruno, '1225', '25 %');

  // Alice retire 1 225 € : son capital seul baisse, les parts deviennent 2/3 et 1/3.
  await page.getByRole('row').filter({ hasText: b.alice }).getByRole('button', { name: '+ Versement' }).click();
  await champ(page, 'montant').fill('1225');
  await enregistrer(page);
  await expect(page.locator('.modal')).toHaveCount(0);
  await verifierPart(page, b.alice, '2450', '66,7 %');
  await ouvrirBilan(page, b.bien);
  await expect(ligneBilan(page, 'Capital total du bien')).toHaveText(montant('3675'));
  await verifierPart(page, b.alice, '2450', '66,7 %');
  await verifierPart(page, b.bruno, '1225', '33,3 %');
  surveillance.verifier();
});

test('les heures d’un co-propriétaire augmentent sa part, une dépense de la maison pèse sur tous', async ({ page }) => {
  const surveillance = surveiller(page);
  const api = await ouvrirAvecApi(page, 'entreprises');
  const b = await bienPartage(api, ['500.00', '500.00'], { valorisation_heure_proprietaire: '10' });
  const titre = unique('Peinture');

  await ouvrir(page, 'taches');
  await page.getByRole('button', { name: '+ Nouvelle tâche' }).click();
  await champ(page, 'titre').fill(titre);
  await champ(page, 'bien').selectOption({ label: b.bien });
  await champ(page, 'date_prevue').fill('2025-02-01');
  await champ(page, 'duree_heures').fill('10');
  await page.getByRole('radio', { name: 'Un propriétaire' }).check();
  await champ(page, 'proprietaire_responsable').selectOption({ label: b.alice });
  await enregistrer(page);
  await expect(page.getByRole('alert')).toContainText('La date de réalisation est requise');
  await champ(page, 'date_paiement').fill('2025-02-03');
  await enregistrer(page);
  await expect(page.locator('.modal')).toHaveCount(0);

  const tache = page.locator('.bien-card').filter({ hasText: titre });
  await expect(tache.locator('.badge-orange')).toHaveText(montant('100'));
  await tache.getByRole('heading', { name: titre }).click();
  await tache.getByRole('button', { name: '+ Frais' }).click();
  await champ(page, 'libelle').fill('Pots de peinture');
  await champ(page, 'montant_fixe').fill('200');
  await champ(page, 'date_paiement').fill('2025-03-01');
  await enregistrer(page);
  await expect(tache.getByRole('row').filter({ hasText: 'Pots de peinture' })).toContainText('Maison');

  // 10 h à 10 € : +100 pour Alice, payés par tous (54,55 / 45,45) ; puis 200 € de dépense au prorata.
  await ouvrirBilan(page, b.bien);
  await expect(ligneBilan(page, 'Total des frais (tous payeurs + travail valorisé)')).toHaveText(montant('300'));
  await expect(ligneBilan(page, 'Capital total du bien')).toHaveText(montant('800'));
  await verifierPart(page, b.alice, '436.36', '54,5 %');
  await verifierPart(page, b.bruno, '363.64', '45,5 %');
  surveillance.verifier();
});
