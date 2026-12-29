from django.urls import path

from . import views

app_name = "exports"

_POSTE = "concours/<int:concours_pk>/postes/<int:poste_pk>"

urlpatterns = [
    path(
        f"{_POSTE}/candidatures/export.xlsx",
        views.export_poste,
        name="poste_candidatures_xlsx",
    ),
    path("concours/<int:pk>/export.xlsx", views.export_concours, name="concours_xlsx"),
    # Listes officielles et courriers (KAN-49).
    path(f"{_POSTE}/listes/", views.poste_listes, name="poste_listes"),
    path(f"{_POSTE}/listes/<slug:code>.pdf", views.liste_pdf, name="liste_pdf"),
    path(f"{_POSTE}/listes/<slug:code>.xlsx", views.liste_xlsx, name="liste_xlsx"),
    path(f"{_POSTE}/courriers/<slug:code>/", views.generer_courriers, name="courriers"),
]
