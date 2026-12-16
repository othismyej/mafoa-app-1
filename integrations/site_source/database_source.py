"""Lecture directe de la base du site, en lecture seule — préparée, non branchée (KAN-46, K).

Contrat de lecture : ``docs/site/database-source.md`` (tables, colonnes, filtres incrémentaux,
conversions et vues ``mafoa_ro`` recommandées au développeur du site).

Déjà prêt et testé sans base :

- ``router.SiteRouter`` : aucune écriture ni migration sur l'alias ``site`` ;
- ``stockage.cle_objet_autorisee`` : liste blanche des préfixes Spaces lisibles ;
- conversions des référentiels et construction des données déclarées (``correspondance``,
  ``referentiels``, ``spontanees``), partagées avec ``FixtureSource`` ;
- suite de tests de contrat paramétrée par source (``tests/test_site_source_contrat.py``).

Quand l'accès arrivera (story suivante) : ``DATABASES["site"]`` (utilisateur ``SELECT`` sur le
seul schéma ``mafoa_ro``), ``inspectdb`` sur les vues, modèles non gérés (``managed = False``,
label ``site_db``), implémentation des requêtes et tâche quotidienne de synchronisation complète.
Jusque-là, ``get_source("database")`` lève ``NotImplementedError``.
"""

from .base import UnavailableSource


class DatabaseSource(UnavailableSource):
    name = "database"
    reason = "accès à la base du site non encore obtenu."
