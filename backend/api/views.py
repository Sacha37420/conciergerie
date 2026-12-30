from io import StringIO
from uuid import uuid4

from django.core.management import call_command
from django.db import transaction
from django.http import StreamingHttpResponse
from django.utils import timezone
from django.utils.http import content_disposition_header
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.views import APIView
from rest_framework.response import Response

from . import storage_client
from .models import (
    Proprietaire, Entreprise, Bien, PartProprietaire, Appartement, Reservation,
    Tache, Frais, Remboursement, ApportInitial, VersementRevenu,
)
from .serializers import (
    ProprietaireSerializer, EntrepriseSerializer, BienSerializer,
    PartProprietaireSerializer, AppartementSerializer, ReservationSerializer,
    TacheSerializer, FraisSerializer, RemboursementSerializer,
    ApportInitialSerializer, VersementRevenuSerializer,
)
from .permissions import IsManager, IsManagerOrOwner
from .scoping import is_manager, proprietaire_for, biens_du_proprietaire, reservations_du_proprietaire
from . import bilan as bilan_module


def _filtre_id(request, nom: str) -> str | None:
    """Valeur d'un filtre d'URL portant un identifiant (`?bien=`, `?tache=`…).
    Une valeur non numérique est une requête invalide (400) : passée telle
    quelle à l'ORM, elle levait ValueError, donc une erreur 500."""
    valeur = request.query_params.get(nom)
    if not valeur:
        return None
    if not (valeur.isascii() and valeur.isdigit()):
        raise ValidationError({nom: 'Identifiant numérique attendu.'})
    return valeur


# Types de facture que le navigateur peut afficher sans risque (FraisViewSet.facture).
TYPES_FACTURE_EN_LIGNE = {'application/pdf', 'image/png', 'image/jpeg', 'image/gif', 'image/webp'}


def _upload_facture(bien_id: int, file_obj) -> str:
    """Dépose `file_obj` dans le partage storage du bien, retourne le
    relative_path à conserver dans Frais.facture_path."""
    now = timezone.now()
    relative_path = f'factures/{now:%Y/%m}/{uuid4().hex}-{file_obj.name}'
    result = storage_client.upload(bien_id, relative_path, file_obj, file_obj.name, file_obj.content_type)
    return result['relative_path']


class MeView(APIView):
    """GET /api/me/ — identité + rôle métier de l'utilisateur authentifié."""

    def get(self, request):
        groups = request.user.claims.get('groups', [])
        proprietaire = proprietaire_for(request.user)
        return Response({
            'email': request.user.email,
            'username': request.user.username,
            'groups': groups,
            'is_manager': is_manager(request),
            # Avec la requête : sans elle, le sérialiseur ne sait pas qui lit
            # (et rend `null`). Un co-propriétaire n'y lit pas les notes du
            # gestionnaire, même sur sa propre fiche.
            'proprietaire': (ProprietaireSerializer(proprietaire, context={'request': request}).data
                             if proprietaire else None),
        })


class ProprietaireViewSet(viewsets.ModelViewSet):
    """CRUD réservé au gestionnaire — un propriétaire ne s'auto-déclare pas."""
    queryset = Proprietaire.objects.all()
    serializer_class = ProprietaireSerializer
    permission_classes = [IsAuthenticated, IsManager]

    def perform_update(self, serializer):
        # Un changement d'email déclenche la resynchronisation des
        # ShareMember storage de ce propriétaire (api/signals.py,
        # _resync_on_email_change) : contrairement à une suppression, une
        # simple sauvegarde n'est pas encapsulée dans une transaction par
        # Django — l'atomic() explicite ici garantit qu'un échec storage fait
        # échouer (et annule) la mise à jour plutôt que de laisser le nouvel
        # email en base sans accès storage correspondant.
        with transaction.atomic():
            serializer.save()


class EntrepriseViewSet(viewsets.ModelViewSet):
    queryset = Entreprise.objects.all()
    serializer_class = EntrepriseSerializer
    permission_classes = [IsAuthenticated, IsManager]


class BienViewSet(viewsets.ModelViewSet):
    serializer_class = BienSerializer

    def get_permissions(self):
        # 'bilan' : lecture, ouverte au co-propriétaire comme le bien lui-même
        # (get_queryset le limite à SES biens, la vue à sa seule ligne).
        if self.action in ('list', 'retrieve', 'bilan'):
            return [IsAuthenticated(), IsManagerOrOwner()]
        return [IsAuthenticated(), IsManager()]

    def get_queryset(self):
        qs = Bien.objects.prefetch_related('parts__proprietaire', 'appartements')
        if not is_manager(self.request):
            qs = qs.filter(pk__in=biens_du_proprietaire(self.request.user))
        return qs

    @action(detail=True, methods=['get'])
    def bilan(self, request, pk=None):
        """GET /api/biens/<id>/bilan/ — grand livre de capital rejoué
        (voir api/bilan.py) et P&L du bien. get_object() applique déjà le
        scoping IsManagerOrOwner : un propriétaire ne peut demander le bilan
        que d'un bien qu'il possède."""
        bien = self.get_object()
        data = bilan_module.bilan_bien(bien)
        if not is_manager(request):
            proprietaire = proprietaire_for(request.user)
            data['proprietaires'] = [
                ligne for ligne in data['proprietaires']
                if ligne['proprietaire_id'] == getattr(proprietaire, 'id', None)
            ]
        return Response(data)


class PartProprietaireViewSet(viewsets.ModelViewSet):
    """Quote-parts — écriture réservée au gestionnaire (accord familial
    constaté, pas auto-déclaré). Un propriétaire peut lire les siennes."""
    serializer_class = PartProprietaireSerializer

    def get_permissions(self):
        if self.action in ('list', 'retrieve'):
            return [IsAuthenticated(), IsManagerOrOwner()]
        return [IsAuthenticated(), IsManager()]

    def get_queryset(self):
        qs = PartProprietaire.objects.select_related('bien', 'proprietaire')
        if not is_manager(self.request):
            qs = qs.filter(bien__in=biens_du_proprietaire(self.request.user))
        bien_id = _filtre_id(self.request, 'bien')
        if bien_id:
            qs = qs.filter(bien_id=bien_id)
        return qs

    # Création/modification d'une part déclenche l'ajout/déplacement d'un
    # ShareMember storage réel (api/signals.py) : une simple sauvegarde
    # Django n'est pas encapsulée dans une transaction (contrairement à une
    # suppression, cf. commentaire de signals.py) — l'atomic() explicite ici
    # garantit qu'un échec storage annule la part plutôt que de la laisser
    # en base sans accès storage correspondant.
    def perform_create(self, serializer):
        with transaction.atomic():
            serializer.save()

    def perform_update(self, serializer):
        with transaction.atomic():
            serializer.save()

    # Retirer une part alors que le propriétaire a des écritures sur ce bien
    # les laisserait sans part : elles disparaîtraient des lignes du bilan
    # mais gonfleraient son total (cf. la même règle à la création).
    def perform_destroy(self, instance):
        bien, proprietaire = instance.bien_id, instance.proprietaire_id
        liees = []
        if ApportInitial.objects.filter(bien_id=bien, proprietaire_id=proprietaire).exists():
            liees.append('apports')
        if VersementRevenu.objects.filter(bien_id=bien, proprietaire_id=proprietaire).exists():
            liees.append('versements')
        if (Tache.objects.filter(bien_id=bien, proprietaire_responsable_id=proprietaire).exists()
                or Frais.objects.filter(tache__bien_id=bien, proprietaire_payeur_id=proprietaire).exists()):
            liees.append('travaux ou frais avancés')
        if liees:
            raise ValidationError({'detail': (
                f"Cette part ne peut pas être retirée : le propriétaire a des {', '.join(liees)} "
                "sur ce bien. Supprimez-les ou réattribuez-les d'abord.")})
        super().perform_destroy(instance)


class AppartementViewSet(viewsets.ModelViewSet):
    serializer_class = AppartementSerializer

    def get_permissions(self):
        if self.action in ('list', 'retrieve'):
            return [IsAuthenticated(), IsManagerOrOwner()]
        return [IsAuthenticated(), IsManager()]

    def get_queryset(self):
        qs = Appartement.objects.select_related('bien')
        if not is_manager(self.request):
            qs = qs.filter(bien__in=biens_du_proprietaire(self.request.user))
        bien_id = _filtre_id(self.request, 'bien')
        if bien_id:
            qs = qs.filter(bien_id=bien_id)
        return qs


class ReservationViewSet(viewsets.ModelViewSet):
    """Manuel (`direct`/`autre`) créé/modifié par le gestionnaire ; les
    réservations `airbnb` sont en principe alimentées par le sync iCal mais
    restent modifiables (ex: renseigner `montant_revenu` à la main)."""
    serializer_class = ReservationSerializer

    def get_permissions(self):
        if self.action in ('list', 'retrieve'):
            return [IsAuthenticated(), IsManagerOrOwner()]
        return [IsAuthenticated(), IsManager()]

    def get_queryset(self):
        qs = Reservation.objects.select_related('appartement__bien')
        if not is_manager(self.request):
            qs = reservations_du_proprietaire(self.request.user).select_related('appartement__bien')
        appartement_id = _filtre_id(self.request, 'appartement')
        if appartement_id:
            qs = qs.filter(appartement_id=appartement_id)
        bien_id = _filtre_id(self.request, 'bien')
        if bien_id:
            qs = qs.filter(appartement__bien_id=bien_id)
        return qs


class TacheViewSet(viewsets.ModelViewSet):
    """Écriture (création/édition/suppression de tâches) réservée au
    gestionnaire. Un propriétaire voit toutes les tâches de ses biens, quel
    que soit le responsable (transparence de co-propriété)."""
    serializer_class = TacheSerializer

    def get_permissions(self):
        if self.action in ('list', 'retrieve'):
            return [IsAuthenticated(), IsManagerOrOwner()]
        return [IsAuthenticated(), IsManager()]

    def get_queryset(self):
        qs = Tache.objects.select_related(
            'bien', 'appartement', 'proprietaire_responsable', 'entreprise_responsable',
        ).prefetch_related('frais__remboursements')
        if not is_manager(self.request):
            qs = qs.filter(bien__in=biens_du_proprietaire(self.request.user))
        bien_id = _filtre_id(self.request, 'bien')
        if bien_id:
            qs = qs.filter(bien_id=bien_id)
        appartement_id = _filtre_id(self.request, 'appartement')
        if appartement_id:
            qs = qs.filter(appartement_id=appartement_id)
        statut = self.request.query_params.get('statut')
        if statut:
            qs = qs.filter(statut=statut)
        return qs

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user.email)


class FraisViewSet(viewsets.ModelViewSet):
    """Le gestionnaire a tous les droits. Un propriétaire peut UNIQUEMENT
    déclarer un frais qu'il a payé lui-même (`payeur=proprietaire`,
    `proprietaire_payeur` = sa propre fiche), sur un bien qu'il possède,
    avec la facture jointe — jamais un frais payé par la maison, ni pour un
    autre propriétaire. Lecture : transparence totale sur ses biens."""
    serializer_class = FraisSerializer

    def get_permissions(self):
        return [IsAuthenticated(), IsManagerOrOwner()]

    def get_queryset(self):
        qs = Frais.objects.select_related('tache__bien', 'proprietaire_payeur').prefetch_related('remboursements')
        if not is_manager(self.request):
            qs = qs.filter(tache__bien__in=biens_du_proprietaire(self.request.user))
        tache_id = _filtre_id(self.request, 'tache')
        if tache_id:
            qs = qs.filter(tache_id=tache_id)
        return qs

    def perform_create(self, serializer):
        facture_file = serializer.validated_data.pop('facture_file', None)
        tache = serializer.validated_data.get('tache')

        if not is_manager(self.request):
            proprietaire = proprietaire_for(self.request.user)
            if not proprietaire or tache is None or tache.bien not in biens_du_proprietaire(self.request.user):
                raise PermissionDenied('Vous ne pouvez déclarer un frais que sur un bien que vous possédez.')
            if (
                serializer.validated_data.get('payeur') != 'proprietaire'
                or serializer.validated_data.get('proprietaire_payeur') != proprietaire
            ):
                raise PermissionDenied('Vous ne pouvez déclarer que des frais que vous avez payés vous-même.')

        facture_path = _upload_facture(tache.bien_id, facture_file) if facture_file else None
        serializer.save(created_by=self.request.user.email, facture_path=facture_path)

    def perform_update(self, serializer):
        instance = serializer.instance
        if not is_manager(self.request):
            proprietaire = proprietaire_for(self.request.user)
            if instance.proprietaire_payeur_id != getattr(proprietaire, 'id', None) or instance.est_rembourse:
                raise PermissionDenied(
                    'Vous ne pouvez modifier que vos propres frais non encore remboursés.'
                )
            # Mêmes règles qu'à la création (perform_create), appliquées aux
            # valeurs DEMANDÉES : sans cela un PATCH mettait le frais au nom
            # d'un autre, le déplaçait sur le bien d'autrui, ou le convertissait
            # en frais « maison » daté, entré aussitôt dans le grand livre.
            data = serializer.validated_data
            tache = data.get('tache', instance.tache)
            if tache.bien_id != instance.tache.bien_id:
                raise PermissionDenied('Vous ne pouvez pas déplacer un frais vers un autre bien.')
            if (
                data.get('payeur', instance.payeur) != 'proprietaire'
                or data.get('proprietaire_payeur', instance.proprietaire_payeur) != proprietaire
            ):
                raise PermissionDenied('Vous ne pouvez déclarer que des frais que vous avez payés vous-même.')

        facture_file = serializer.validated_data.pop('facture_file', None)
        if not facture_file:
            serializer.save()
            return

        old_path = instance.facture_path
        new_path = _upload_facture(instance.tache.bien_id, facture_file)
        serializer.save(facture_path=new_path)
        if old_path:
            storage_client.delete(instance.tache.bien_id, old_path)

    def perform_destroy(self, instance):
        if not is_manager(self.request):
            proprietaire = proprietaire_for(self.request.user)
            if instance.proprietaire_payeur_id != getattr(proprietaire, 'id', None) or instance.est_rembourse:
                raise PermissionDenied(
                    'Vous ne pouvez supprimer que vos propres frais non encore remboursés.'
                )
        if instance.facture_path:
            storage_client.delete(instance.tache.bien_id, instance.facture_path)
        instance.delete()

    @action(detail=True, methods=['get'])
    def facture(self, request, pk=None):
        """GET /api/frais/<id>/facture/ — proxie le téléchargement depuis
        storage. self.get_object() réapplique get_queryset() : même
        cloisonnement manager/co-propriétaire que le reste du ViewSet."""
        frais = self.get_object()
        if not frais.facture_path:
            raise NotFound('Aucune facture pour ce frais.')
        try:
            upstream = storage_client.download(frais.tache.bien_id, frais.facture_path)
        except storage_client.StorageClientError:
            # Storage en panne ou fichier absent : message fixe, pas d'erreur 500.
            return Response({'detail': 'Facture indisponible.'}, status=502)
        filename = frais.facture_path.rsplit('/', 1)[-1]
        # Une facture est déposée par un co-propriétaire : seuls les PDF et les
        # images matricielles sont rendus en ligne. Tout autre type (HTML, SVG,
        # XML…) part en téléchargement sous un type neutre — affiché, il
        # s'exécuterait dans l'origine de l'app, chez le gestionnaire.
        content_type = upstream.headers.get('Content-Type', 'application/octet-stream')
        en_ligne = content_type.split(';', 1)[0].strip().lower() in TYPES_FACTURE_EN_LIGNE
        response = StreamingHttpResponse(
            upstream.iter_content(chunk_size=8192),
            content_type=content_type if en_ligne else 'application/octet-stream',
        )
        response['Content-Disposition'] = content_disposition_header(not en_ligne, filename)
        response['X-Content-Type-Options'] = 'nosniff'
        return response


class RemboursementViewSet(viewsets.ModelViewSet):
    """Écriture réservée au gestionnaire (c'est lui qui constate le
    virement). Un propriétaire voit uniquement ses propres remboursements."""
    serializer_class = RemboursementSerializer

    def get_permissions(self):
        if self.action in ('list', 'retrieve'):
            return [IsAuthenticated(), IsManagerOrOwner()]
        return [IsAuthenticated(), IsManager()]

    def get_queryset(self):
        qs = Remboursement.objects.select_related('proprietaire').prefetch_related('frais')
        if not is_manager(self.request):
            proprietaire = proprietaire_for(self.request.user)
            qs = qs.filter(proprietaire=proprietaire) if proprietaire else qs.none()
        proprietaire_id = _filtre_id(self.request, 'proprietaire')
        if proprietaire_id:
            qs = qs.filter(proprietaire_id=proprietaire_id)
        return qs

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user.email)


class ApportInitialViewSet(viewsets.ModelViewSet):
    """Écriture réservée au gestionnaire — un apport initial constate un
    accord familial, il ne s'auto-déclare pas."""
    serializer_class = ApportInitialSerializer

    def get_permissions(self):
        if self.action in ('list', 'retrieve'):
            return [IsAuthenticated(), IsManagerOrOwner()]
        return [IsAuthenticated(), IsManager()]

    def get_queryset(self):
        qs = ApportInitial.objects.select_related('bien', 'proprietaire')
        if not is_manager(self.request):
            qs = qs.filter(bien__in=biens_du_proprietaire(self.request.user))
        bien_id = _filtre_id(self.request, 'bien')
        if bien_id:
            qs = qs.filter(bien_id=bien_id)
        return qs

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user.email)


class VersementRevenuViewSet(viewsets.ModelViewSet):
    """Écriture réservée au gestionnaire. Un propriétaire voit uniquement
    les versements de revenus qui lui ont été faits."""
    serializer_class = VersementRevenuSerializer

    def get_permissions(self):
        if self.action in ('list', 'retrieve'):
            return [IsAuthenticated(), IsManagerOrOwner()]
        return [IsAuthenticated(), IsManager()]

    def get_queryset(self):
        qs = VersementRevenu.objects.select_related('bien', 'proprietaire')
        if not is_manager(self.request):
            proprietaire = proprietaire_for(self.request.user)
            qs = qs.filter(proprietaire=proprietaire) if proprietaire else qs.none()
        bien_id = _filtre_id(self.request, 'bien')
        if bien_id:
            qs = qs.filter(bien_id=bien_id)
        return qs

    def perform_create(self, serializer):
        serializer.save(created_by=self.request.user.email)


class SyncAirbnbView(APIView):
    """POST /api/sync/airbnb/ — lance la synchro iCal de tous les
    appartements configurés, de façon synchrone (volume de données minime)."""
    permission_classes = [IsAuthenticated, IsManager]

    def post(self, request):
        out, err = StringIO(), StringIO()
        call_command('sync_airbnb_calendars', stdout=out, stderr=err)
        return Response({'log': out.getvalue(), 'erreurs': err.getvalue()})
