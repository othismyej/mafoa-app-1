from django.urls import path

from apps.adequation import views as adequation_views

from . import (
    anomalie_views,
    grille_views,
    lecture_views,
    lot_views,
    offre_views,
    spontanee_views,
    views,
)

app_name = "recruitment"

urlpatterns = [
    path("concours/<int:pk>/", views.concours_detail, name="concours_detail"),
    # Grilles d'évaluation (KAN-47, lot 1).
    path(
        "concours/<int:concours_pk>/grille/",
        grille_views.grille_modele,
        name="grille_modele",
    ),
    path(
        "concours/<int:concours_pk>/grille/enregistrer/",
        grille_views.grille_modele_enregistrer,
        name="grille_modele_enregistrer",
    ),
    path(
        "concours/<int:concours_pk>/grille/somme/",
        grille_views.grille_somme,
        name="grille_somme",
    ),
    path(
        "concours/<int:concours_pk>/grilles/initialiser/",
        grille_views.grilles_initialiser,
        name="grilles_initialiser",
    ),
    path(
        "concours/<int:concours_pk>/postes/<int:poste_pk>/grille/",
        grille_views.grille_poste,
        name="grille_poste",
    ),
    path(
        "concours/<int:concours_pk>/postes/<int:poste_pk>/grille/initialiser/",
        grille_views.grille_poste_initialiser,
        name="grille_poste_initialiser",
    ),
    path(
        "concours/<int:concours_pk>/postes/<int:poste_pk>/grille/nouvelle-version/",
        grille_views.grille_poste_nouvelle_version,
        name="grille_poste_nouvelle_version",
    ),
    path(
        "concours/<int:concours_pk>/postes/<int:poste_pk>/grille/<int:grille_pk>/enregistrer/",
        grille_views.grille_poste_enregistrer,
        name="grille_poste_enregistrer",
    ),
    path(
        "concours/<int:concours_pk>/postes/<int:poste_pk>/grille/<int:grille_pk>/activer/",
        grille_views.grille_poste_activer,
        name="grille_poste_activer",
    ),
    path(
        "concours/<int:concours_pk>/postes/<int:poste_pk>/candidatures/",
        views.poste_candidatures,
        name="poste_candidatures",
    ),
    path(
        "concours/<int:concours_pk>/postes/<int:poste_pk>/candidatures/lot/",
        lot_views.lot_recapitulatif,
        name="lot_recapitulatif",
    ),
    path(
        "concours/<int:concours_pk>/postes/<int:poste_pk>/candidatures/lot/executer/",
        lot_views.lot_executer,
        name="lot_executer",
    ),
    path("offres/", offre_views.offres_liste, name="offres_liste"),
    path("offres/<int:pk>/", offre_views.offre_detail, name="offre_detail"),
    path(
        "offres/<int:pk>/adequation/",
        adequation_views.lancer_offre,
        name="adequation_lancer_offre",
    ),
    path("a-verifier/", offre_views.a_verifier, name="a_verifier"),
    path(
        "candidatures-spontanees/",
        spontanee_views.spontanees_liste,
        name="spontanees_liste",
    ),
    path("candidatures/<int:pk>/", views.candidature_detail, name="candidature_detail"),
    path(
        "candidatures/<int:pk>/pieces/<int:piece_pk>/",
        views.piece_visionneuse,
        name="piece_visionneuse",
    ),
    path(
        "candidatures/<int:pk>/pieces/<int:piece_pk>/contenu/",
        views.piece_contenu,
        name="piece_contenu",
    ),
    path(
        "candidatures/<int:pk>/pieces/lecture/",
        lecture_views.lecture_lancer,
        name="lecture_pieces_lancer",
    ),
    path(
        "candidatures/<int:pk>/pieces/lecture/etat/",
        lecture_views.lecture_etat,
        name="lecture_pieces_etat",
    ),
    path(
        "candidatures/<int:pk>/adequation/",
        adequation_views.lancer,
        name="adequation_lancer",
    ),
    path(
        "candidatures/<int:pk>/adequation/etat/",
        adequation_views.etat,
        name="adequation_etat",
    ),
    path(
        "candidatures/<int:pk>/decision/",
        views.decision_enregistrer,
        name="decision_enregistrer",
    ),
    path(
        "candidatures/<int:pk>/anomalies/detecter/",
        anomalie_views.anomalies_detecter,
        name="anomalies_detecter",
    ),
    path(
        "candidatures/<int:pk>/anomalies/<int:anomalie_pk>/resoudre/",
        anomalie_views.anomalie_resoudre,
        name="anomalie_resoudre",
    ),
    path(
        "candidatures/<int:pk>/anomalies/<int:anomalie_pk>/rouvrir/",
        anomalie_views.anomalie_rouvrir,
        name="anomalie_rouvrir",
    ),
    path(
        "candidatures/<int:pk>/anomalies/<int:anomalie_pk>/accepter-empreinte/",
        anomalie_views.anomalie_accepter_empreinte,
        name="anomalie_accepter_empreinte",
    ),
]
