from django.urls import path

from . import views

app_name = "conformite"

urlpatterns = [
    path("conformite/droits/", views.droits_recherche, name="droits_recherche"),
    path("conformite/droits/candidats/<int:pk>/", views.droits_candidat, name="droits_candidat"),
    path(
        "conformite/droits/candidats/<int:pk>/export/",
        views.droits_export,
        name="droits_export",
    ),
    path(
        "conformite/droits/candidats/<int:pk>/suppression/",
        views.droits_suppression,
        name="droits_suppression",
    ),
]
