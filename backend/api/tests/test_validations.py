"""Validations portées par les sérialiseurs (appelées par le gestionnaire)."""
from decimal import Decimal

from django.test import override_settings

from api.models import ApportInitial, Bien, Frais, PartProprietaire, Remboursement, Reservation, Tache, VersementRevenu
from .base import Base


class ValidationTests(Base):

    def setUp(self):
        super().setUp()
        self.monde()

    def refuse(self, resp, fragment):
        self.assertEqual(resp.status_code, 400, resp.content)
        self.assertIn(fragment, str(resp.json()))

    # ── Réservation : revenu et date d'encaissement vont ensemble ────────────

    def _reservation(self, **champs):
        return self.gina.post('/api/reservations/', {
            'appartement': self.appt_maison.pk, 'source': 'direct',
            'date_debut': '2026-05-01', 'date_fin': '2026-05-04', **champs}, format='json')

    def test_reservation_revenu_et_date_d_encaissement_ensemble(self):
        self.refuse(self._reservation(montant_revenu='300.00'), 'renseignés ensemble')
        self.refuse(self._reservation(date_paiement='2026-05-05'), 'renseignés ensemble')
        self.assertEqual(self._reservation().status_code, 201)
        resp = self._reservation(montant_revenu='300.00', date_paiement='2026-05-05')
        self.assertEqual(resp.status_code, 201)
        url = f"/api/reservations/{resp.json()['id']}/"
        # Modification partielle : on ne peut pas retirer l'un sans l'autre.
        self.refuse(self.gina.patch(url, {'date_paiement': None}, format='json'), 'renseignés ensemble')
        self.refuse(self.gina.patch(url, {'montant_revenu': None}, format='json'), 'renseignés ensemble')
        self.assertEqual(self.gina.patch(url, {'montant_revenu': None, 'date_paiement': None},
                                         format='json').status_code, 200)

    def test_reservation_la_fin_ne_precede_pas_le_debut(self):
        self.refuse(self._reservation(date_debut='2026-05-04', date_fin='2026-05-01'), 'précède')
        self.assertEqual(Reservation.objects.count(), 0)
        resp = self._reservation()
        self.assertEqual(resp.status_code, 201)
        url = f"/api/reservations/{resp.json()['id']}/"
        # Modification partielle : l'autre borne est relue en base.
        self.refuse(self.gina.patch(url, {'date_fin': '2026-04-30'}, format='json'), 'précède')
        self.refuse(self.gina.patch(url, {'date_debut': '2026-05-05'}, format='json'), 'précède')
        self.assertEqual(self.gina.patch(url, {'date_fin': '2026-05-01'}, format='json').status_code, 200)

    def test_reservation_l_uid_externe_ne_s_ecrit_pas_par_l_api(self):
        # Clé d'upsert de la synchronisation iCal : l'écrire à la main ferait
        # écraser ou annuler la réservation par le prochain passage.
        resp = self._reservation(uid_externe='abc@airbnb.com')
        self.assertEqual(Reservation.objects.get(pk=resp.json()['id']).uid_externe, '')

    # ── Tâche ───────────────────────────────────────────────────────────────

    def _tache(self, **champs):
        return self.gina.post('/api/taches/', {'bien': self.maison.pk, 'titre': 'T', **champs}, format='json')

    def test_tache_un_seul_responsable(self):
        ent = self.gina.post('/api/entreprises/', {'nom': 'Plombier'}, format='json').json()['id']
        self.refuse(self._tache(proprietaire_responsable=self.p_alice.pk, entreprise_responsable=ent),
                    'pas les deux')
        resp = self._tache(entreprise_responsable=ent)
        self.assertEqual(resp.status_code, 201)
        self.refuse(self.gina.patch(f"/api/taches/{resp.json()['id']}/",
                                    {'proprietaire_responsable': self.p_alice.pk}, format='json'), 'pas les deux')

    def test_tache_l_appartement_doit_etre_dans_le_bien(self):
        self.refuse(self._tache(appartement=self.appt_chalet.pk), 'appartenir au bien')
        self.assertEqual(self._tache(appartement=self.appt_maison.pk).status_code, 201)

    def test_tache_le_temps_d_un_proprietaire_exige_une_date_de_realisation(self):
        self.refuse(self._tache(proprietaire_responsable=self.p_alice.pk, duree_heures='3'),
                    'date de réalisation')
        self.assertEqual(self._tache(proprietaire_responsable=self.p_alice.pk, duree_heures='3',
                                     date_paiement='2026-05-01').status_code, 201)
        # Sans durée, ou pour une entreprise, rien à valoriser : pas de date exigée.
        self.assertEqual(self._tache(proprietaire_responsable=self.p_alice.pk).status_code, 201)
        self.assertEqual(self._tache(duree_heures='3').status_code, 201)

    def test_tache_cout_total_frais_plus_temps_valorise(self):
        tache = Tache.objects.create(bien=self.maison, titre='Peinture', duree_heures=Decimal('4'),
                                     proprietaire_responsable=self.p_alice, date_paiement='2026-05-01')
        Frais.objects.create(tache=tache, libelle='Pots', montant_fixe=Decimal('30'))
        Frais.objects.create(tache=tache, libelle='Location', taux_horaire=Decimal('2.50'))
        donnees = self.gina.get(f'/api/taches/{tache.pk}/').json()
        # frais : 30 + 2,50 × 4 = 40 ; temps : 4 h × 6 €/h = 24.
        self.assertEqual(sorted(Decimal(f['montant_total']) for f in donnees['frais']),
                         [Decimal('10'), Decimal('30')])
        self.assertEqual(Decimal(str(donnees['cout_total'])), Decimal('64'))
        # Une entreprise n'est pas valorisée au tarif propriétaire.
        tache.proprietaire_responsable = None
        tache.save()
        self.assertEqual(Decimal(str(self.gina.get(f'/api/taches/{tache.pk}/').json()['cout_total'])),
                         Decimal('40'))

    # ── Frais ───────────────────────────────────────────────────────────────

    def test_frais_coherence_payeur(self):
        tache = Tache.objects.create(bien=self.maison, titre='T')
        base = {'tache': tache.pk, 'libelle': 'L', 'montant_fixe': '10'}
        self.refuse(self.gina.post('/api/frais/', {**base, 'payeur': 'proprietaire'}, format='json'),
                    'propriétaire payeur est requis')
        self.refuse(self.gina.post('/api/frais/', {**base, 'payeur': 'maison',
                                                   'proprietaire_payeur': self.p_alice.pk}, format='json'),
                    'payé par la maison')
        # payeur omis ⇒ maison : même règle.
        self.refuse(self.gina.post('/api/frais/', {**base, 'proprietaire_payeur': self.p_alice.pk},
                                   format='json'), 'payé par la maison')
        self.assertEqual(Frais.objects.count(), 0)
        self.storage.upload.assert_not_called()

    # ── Remboursement ───────────────────────────────────────────────────────

    def test_remboursement_seulement_des_frais_avances_par_ce_proprietaire(self):
        tache = Tache.objects.create(bien=self.maison, titre='T')
        d_alice = Frais.objects.create(tache=tache, libelle='Avance Alice', montant_fixe=10,
                                       payeur='proprietaire', proprietaire_payeur=self.p_alice)
        d_bob = Frais.objects.create(tache=tache, libelle='Avance Bob', montant_fixe=10,
                                     payeur='proprietaire', proprietaire_payeur=self.p_bob)
        maison = Frais.objects.create(tache=tache, libelle='Payé maison', montant_fixe=10)

        def rembourser(*frais):
            return self.gina.post('/api/remboursements/', {
                'proprietaire': self.p_alice.pk, 'frais': [f.pk for f in frais], 'montant': '10.00',
                'date_versement': '2026-05-01'}, format='json')

        self.refuse(rembourser(d_bob), 'Avance Bob')
        self.refuse(rembourser(maison), 'Payé maison')
        self.refuse(rembourser(d_alice, d_bob), 'Avance Bob')
        self.assertFalse(d_alice.est_rembourse)
        resp = rembourser(d_alice)
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.json()['created_by'], 'gina@ssolab.local')
        self.assertTrue(d_alice.est_rembourse)
        self.assertFalse(d_bob.est_rembourse)

    def test_l_api_dit_si_un_frais_est_rembourse(self):
        # Lu par les pages Remboursements, Accueil et Tâches : absent, un frais remboursé restait réclamé.
        tache = Tache.objects.create(bien=self.maison, titre='T')
        rendu, du = (Frais.objects.create(tache=tache, libelle=nom, montant_fixe=10, payeur='proprietaire',
                                          proprietaire_payeur=self.p_alice) for nom in ('Rendu', 'Dû'))
        self.assertEqual(self.gina.post('/api/remboursements/', {
            'proprietaire': self.p_alice.pk, 'frais': [rendu.pk], 'montant': '10.00',
            'date_versement': '2026-05-01'}, format='json').status_code, 201)
        attendu = {rendu.pk: True, du.pk: False}
        liste = self.gina.get('/api/frais/').json()
        self.assertEqual({f['id']: f['est_rembourse'] for f in liste if f['id'] in attendu}, attendu)
        detail = self.gina.get(f'/api/taches/{tache.pk}/').json()['frais']
        self.assertEqual({f['id']: f['est_rembourse'] for f in detail}, attendu)

    def test_un_frais_n_est_rembourse_qu_une_fois(self):
        # Chaque remboursement retire ses frais du capital du bien : deux
        # remboursements du même frais compteraient la dépense deux fois.
        tache = Tache.objects.create(bien=self.maison, titre='T')
        avance = Frais.objects.create(tache=tache, libelle='Avance Alice', montant_fixe=10,
                                      payeur='proprietaire', proprietaire_payeur=self.p_alice)
        corps = {'proprietaire': self.p_alice.pk, 'frais': [avance.pk], 'montant': '10.00',
                 'date_versement': '2026-05-01'}
        premier = self.gina.post('/api/remboursements/', corps, format='json')
        self.assertEqual(premier.status_code, 201)
        self.refuse(self.gina.post('/api/remboursements/', corps, format='json'), 'déjà remboursé')
        self.assertEqual(Remboursement.objects.count(), 1)
        # Le remboursement existant reste modifiable avec ses propres frais.
        url = f"/api/remboursements/{premier.json()['id']}/"
        self.assertEqual(self.gina.patch(url, {'frais': [avance.pk], 'notes': 'ok'}, format='json').status_code, 200)

    def test_changer_le_beneficiaire_reverifie_les_frais_lies(self):
        tache = Tache.objects.create(bien=self.maison, titre='T')
        avance = Frais.objects.create(tache=tache, libelle='Avance Alice', montant_fixe=10,
                                      payeur='proprietaire', proprietaire_payeur=self.p_alice)
        remb = Remboursement.objects.create(proprietaire=self.p_alice, montant=10, date_versement='2026-05-01')
        remb.frais.add(avance)
        self.refuse(self.gina.patch(f'/api/remboursements/{remb.pk}/', {'proprietaire': self.p_bob.pk},
                                    format='json'), 'Avance Alice')
        remb.refresh_from_db()
        self.assertEqual(remb.proprietaire, self.p_alice)

    def test_apport_et_versement_seulement_pour_un_proprietaire_du_bien(self):
        # Chloé n'a de part que dans le Chalet : son capital dans la Maison
        # n'apparaîtrait sur aucune ligne du bilan, mais gonflerait le total.
        apport = {'bien': self.maison.pk, 'proprietaire': self.p_chloe.pk, 'montant': '500.00', 'date': '2026-05-01'}
        versement = {'bien': self.maison.pk, 'proprietaire': self.p_chloe.pk, 'montant': '50.00',
                     'date_versement': '2026-05-01'}
        self.refuse(self.gina.post('/api/apports-initiaux/', apport, format='json'), "pas de part")
        self.refuse(self.gina.post('/api/versements-revenu/', versement, format='json'), "pas de part")
        self.assertEqual((ApportInitial.objects.count(), VersementRevenu.objects.count()), (0, 0))
        resp = self.gina.post('/api/apports-initiaux/', {**apport, 'proprietaire': self.p_alice.pk}, format='json')
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(self.gina.post('/api/versements-revenu/', {**versement, 'proprietaire': self.p_bob.pk},
                                        format='json').status_code, 201)
        # Déplacer l'apport vers un bien où Alice n'a pas de part : refusé aussi.
        self.refuse(self.gina.patch(f"/api/apports-initiaux/{resp.json()['id']}/", {'bien': self.chalet.pk},
                                    format='json'), "pas de part")

    # ── Parts et biens ──────────────────────────────────────────────────────

    def test_une_seule_part_par_proprietaire_et_par_bien(self):
        resp = self.gina.post('/api/parts-proprietaire/',
                              {'bien': self.maison.pk, 'proprietaire': self.p_alice.pk}, format='json')
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(PartProprietaire.objects.filter(bien=self.maison).count(), 2)
        self.storage.add_member.assert_not_called()

    def test_une_part_portant_des_ecritures_ne_se_retire_pas(self):
        part = PartProprietaire.objects.get(bien=self.maison, proprietaire=self.p_alice)
        url = f'/api/parts-proprietaire/{part.pk}/'
        apport = ApportInitial.objects.create(bien=self.maison, proprietaire=self.p_alice,
                                              montant=Decimal('100'), date='2026-05-01')
        self.refuse(self.gina.delete(url), 'apports')
        apport.delete()
        VersementRevenu.objects.create(bien=self.maison, proprietaire=self.p_alice,
                                       montant=Decimal('10'), date_versement='2026-05-01')
        self.refuse(self.gina.delete(url), 'versements')
        VersementRevenu.objects.all().delete()
        Tache.objects.create(bien=self.maison, titre='Peinture', proprietaire_responsable=self.p_alice)
        self.refuse(self.gina.delete(url), 'travaux')
        self.assertTrue(PartProprietaire.objects.filter(pk=part.pk).exists())
        Tache.objects.all().delete()
        self.assertEqual(self.gina.delete(url).status_code, 204)

    def test_deux_proprietaires_ne_partagent_pas_un_email(self):
        # L'email EST l'identité du portail : un doublon donnerait à un
        # compte les biens d'un autre.
        resp = self.gina.post('/api/proprietaires/', {'nom': 'Faux', 'email': 'alice@ssolab.local'},
                              format='json')
        self.assertEqual(resp.status_code, 400)
        # Plusieurs fiches sans email restent possibles (NULL, pas '').
        for nom in ('A', 'B'):
            self.assertEqual(self.gina.post('/api/proprietaires/', {'nom': nom}, format='json').status_code, 201)

    def test_le_tarif_horaire_d_un_bien_est_fige_a_sa_creation(self):
        # SMIC/2 du moment ; une revalorisation ne réécrit pas les biens existants.
        self.assertEqual(self.maison.valorisation_heure_proprietaire, Decimal('6.00'))
        with override_settings(VALORISATION_HEURE_PROPRIETAIRE=Decimal('7.25')):
            resp = self.gina.post('/api/biens/', {'nom': 'Studio'}, format='json')
            self.assertEqual(Decimal(resp.json()['valorisation_heure_proprietaire']), Decimal('7.25'))
            self.maison.refresh_from_db()
            self.assertEqual(self.maison.valorisation_heure_proprietaire, Decimal('6.00'))
        self.assertEqual(Bien.objects.get(nom='Studio').valorisation_heure_proprietaire, Decimal('7.25'))
