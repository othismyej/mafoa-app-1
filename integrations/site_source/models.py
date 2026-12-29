"""Journal technique de l'intégration du site (KAN-28).

Deux tables, sans aucune donnée personnelle :

- ``WebhookRecu`` : chaque webhook **correctement signé** dans la fenêtre d'horodatage
  (accepté, corps invalide, première tentative de rejeu d'un événement). Sert aussi à l'anti-rejeu : un
  identifiant d'événement accepté est unique (contrainte en base).
- ``RefusWebhookAgrege`` : refus antérieurs à la signature, horodatages hors fenêtre et rejeux
  répétés, comptés par motif et par minute.
- ``ExecutionSynchronisation`` : chaque synchronisation automatique (webhook, rattrapage,
  quotidienne), son mode, son statut et ses compteurs ; ``since`` du rattrapage suivant.

Ni l'identifiant de l'objet côté site (réidentifiable), ni l'adresse IP de l'émetteur, ni le
texte d'une exception ne sont enregistrés. Conservation : ``SITE_SYNC_JOURNAL_JOURS``.
"""

from django.db import models
from django.db.models import Q


class WebhookRecu(models.Model):
    class Statut(models.TextChoices):
        ACCEPTE = "accepte", "Accepté"
        REFUSE = "refuse", "Refusé"

    class Motif(models.TextChoices):
        AUCUN = "", "—"
        TYPE_CONTENU = "type_contenu", "Type de contenu non JSON"
        TAILLE = "taille", "Corps trop gros ou taille absente"
        SIGNATURE_ABSENTE = "signature_absente", "Signature ou horodatage absent"
        HORODATAGE_INVALIDE = "horodatage_invalide", "Horodatage illisible"
        SIGNATURE_INVALIDE = "signature_invalide", "Signature invalide"
        HORS_FENETRE = "horodatage_hors_fenetre", "Horodatage hors de la fenêtre"
        CORPS_INVALIDE = "corps_invalide", "Corps JSON invalide"
        REJEU = "rejeu", "Événement déjà reçu (rejeu)"

    class Secret(models.TextChoices):
        AUCUN = "", "—"
        COURANT = "courant", "Secret courant"
        PRECEDENT = "precedent", "Secret précédent (rotation)"

    recu_le = models.DateTimeField("reçu le", auto_now_add=True, db_index=True)
    statut = models.CharField("statut", max_length=10, choices=Statut.choices)
    motif = models.CharField("motif", max_length=30, choices=Motif.choices, blank=True)
    evenement_id = models.UUIDField("identifiant d'événement", null=True, blank=True)
    type_evenement = models.CharField("type d'événement", max_length=40, blank=True)
    secret_utilise = models.CharField(
        "secret utilisé", max_length=10, choices=Secret.choices, blank=True
    )
    tache_enfilee = models.BooleanField("synchronisation mise en file", default=False)

    class Meta:
        verbose_name = "webhook reçu"
        verbose_name_plural = "webhooks reçus"
        ordering = ["-recu_le", "-id"]
        constraints = [
            # Anti-rejeu : un événement n'est accepté qu'une fois.
            models.UniqueConstraint(
                fields=["evenement_id"],
                condition=Q(statut="accepte"),
                name="webhook_evenement_unique_accepte",
            ),
            # Une seule ligne « rejeu » par événement (les suivants : compteur agrégé).
            models.UniqueConstraint(
                fields=["evenement_id"],
                condition=Q(motif="rejeu"),
                name="webhook_evenement_unique_rejeu",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.recu_le:%Y-%m-%d %H:%M:%S} {self.statut} {self.motif or self.type_evenement}"


class RefusWebhookAgrege(models.Model):
    """Refus **avant** une signature valide (type de contenu, taille, signature absente,
    illisible ou invalide), comptés par motif et par minute : une seule ligne par couple, pour
    que des requêtes anonymes ne puissent pas remplir la base (KAN-28)."""

    minute = models.DateTimeField("minute", db_index=True)
    motif = models.CharField("motif", max_length=30, choices=WebhookRecu.Motif.choices)
    nombre = models.PositiveIntegerField("nombre", default=0)

    class Meta:
        verbose_name = "refus de webhook (agrégé par minute)"
        verbose_name_plural = "refus de webhooks (agrégés par minute)"
        ordering = ["-minute", "motif"]
        constraints = [
            models.UniqueConstraint(fields=["minute", "motif"], name="webhook_refus_minute_motif")
        ]

    def __str__(self) -> str:
        return f"{self.minute:%Y-%m-%d %H:%M} {self.motif} × {self.nombre}"


class ExecutionSynchronisation(models.Model):
    class Declencheur(models.TextChoices):
        WEBHOOK = "webhook", "Webhook du site"
        RATTRAPAGE = "rattrapage", "Rattrapage (15 min)"
        QUOTIDIENNE = "quotidienne", "Complète quotidienne"

    class Mode(models.TextChoices):
        INCREMENTALE = "incrementale", "Incrémentale"
        COMPLETE = "complete", "Complète"

    class Statut(models.TextChoices):
        EN_COURS = "en_cours", "En cours"
        REUSSIE = "reussie", "Réussie"
        ECHEC = "echec", "Échec"
        IGNOREE = "ignoree", "Ignorée (verrou occupé)"

    declencheur = models.CharField("déclencheur", max_length=12, choices=Declencheur.choices)
    mode = models.CharField("mode", max_length=12, choices=Mode.choices)
    source = models.CharField("source", max_length=20)
    debut = models.DateTimeField("début", db_index=True)
    fin = models.DateTimeField("fin", null=True, blank=True)
    depuis = models.DateTimeField("modifications depuis", null=True, blank=True)
    statut = models.CharField("statut", max_length=10, choices=Statut.choices)
    #: Code d'erreur (``verrou_occupe``, ``source_indisponible``, ``erreur_synchronisation``,
    #: ``interrompue`` ou nom de la classe d'exception) : jamais le texte de l'exception.
    erreur = models.CharField("erreur", max_length=80, blank=True)
    #: Compteurs seulement (créés / mis à jour par type d'objet).
    compteurs = models.JSONField("compteurs", default=dict, blank=True)

    class Meta:
        verbose_name = "synchronisation automatique"
        verbose_name_plural = "synchronisations automatiques"
        ordering = ["-debut", "-id"]
        indexes = [models.Index(fields=["statut", "debut"], name="sync_exec_statut_debut_idx")]

    def __str__(self) -> str:
        return f"{self.debut:%Y-%m-%d %H:%M} {self.declencheur} {self.mode} {self.statut}"
