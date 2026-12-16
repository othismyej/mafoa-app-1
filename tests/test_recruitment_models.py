from datetime import UTC, datetime

import pytest
from django.db import IntegrityError, transaction

from apps.recruitment.models import Candidat, Candidature, PosteConcours
from integrations.site_source.identifiants import identifiant_fixture

pytestmark = pytest.mark.django_db
NOW = datetime(2026, 10, 1, tzinfo=UTC)

NORD = identifiant_fixture("C-NORD-2026")
SUD = identifiant_fixture("C-SUD-2026")


def test_plusieurs_postes_d_un_concours_meme_poste_refuse(synced):
    """KAN-46, règle 30 : deux postes d'un même concours sont permis (anomalie, pas
    contrainte) ; deux candidatures au même poste restent refusées."""
    poste_a, poste_b = PosteConcours.objects.filter(concours__source_id=NORD)[:2]
    cand = Candidat.objects.create(nom="Test", prenom="Unique")
    Candidature.objects.create(candidat=cand, poste_concours=poste_a, date_candidature=NOW)
    Candidature.objects.create(candidat=cand, poste_concours=poste_b, date_candidature=NOW)
    with pytest.raises(IntegrityError), transaction.atomic():
        Candidature.objects.create(candidat=cand, poste_concours=poste_a, date_candidature=NOW)


def test_postes_de_concours_differents_autorises(synced):
    nord = PosteConcours.objects.filter(concours__source_id=NORD).first()
    sud = PosteConcours.objects.filter(concours__source_id=SUD).first()
    cand = Candidat.objects.create(nom="Test", prenom="Deux")
    Candidature.objects.create(candidat=cand, poste_concours=nord, date_candidature=NOW)
    c2 = Candidature.objects.create(candidat=cand, poste_concours=sud, date_candidature=NOW)
    assert c2.concours == sud.concours


def test_candidature_vise_un_poste_ou_une_offre(synced):
    cand = Candidat.objects.create(nom="Test", prenom="Vide")
    with pytest.raises(IntegrityError), transaction.atomic():
        Candidature.objects.create(candidat=cand, date_candidature=NOW)


def test_concours_derive_suit_le_poste_avec_update_or_create(synced):
    nord = PosteConcours.objects.filter(concours__source_id=NORD).first()
    sud = PosteConcours.objects.filter(concours__source_id=SUD).first()
    cand = Candidat.objects.create(nom="Test", prenom="Resync")
    Candidature.objects.create(
        candidat=cand, poste_concours=nord, date_candidature=NOW, source_id="A-RESYNC"
    )
    # Comme la synchronisation : update_or_create enregistre avec update_fields.
    Candidature.objects.update_or_create(source_id="A-RESYNC", defaults={"poste_concours": sud})
    assert Candidature.objects.get(source_id="A-RESYNC").concours == sud.concours
