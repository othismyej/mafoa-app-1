from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.serializers.json import DjangoJSONEncoder
from django.db import models
from django.db.models.fields.json import KT
from django.utils.translation import gettext_lazy as _


class AuditAction(models.TextChoices):
    LOGIN = "login", _("Connexion")
    LOGIN_FAILED = "login_failed", _("Échec de connexion")
    LOGOUT = "logout", _("Déconnexion")
    MFA_ACTIVATED = "mfa_activated", _("Double authentification activée")
    MFA_DEACTIVATED = "mfa_deactivated", _("Double authentification désactivée")
    MFA_FAILED = "mfa_failed", _("Code de double authentification refusé")
    MFA_RECOVERY_CODE_USED = "mfa_recovery_code_used", _("Code de récupération utilisé")
    MFA_RECOVERY_CODES_REGENERATED = (
        "mfa_recovery_codes_regenerated",
        _("Codes de récupération régénérés"),
    )
    MFA_RESET = "mfa_reset", _("Double authentification réinitialisée")
    INVITATION_CREATED = "invitation_created", _("Invitation créée")
    INVITATION_ACCEPTED = "invitation_accepted", _("Invitation acceptée")
    VIEW = "view", _("Consultation")
    CREATE = "create", _("Création")
    UPDATE = "update", _("Modification")
    DELETE = "delete", _("Suppression")
    DECISION = "decision", _("Décision")
    SYNC = "sync", _("Synchronisation site")
    EXPORT = "export", _("Export")
    AI_CALL = "ai_call", _("Appel IA")
    ACCESS_DENIED = "access_denied", _("Accès refusé")
    LOT = "lot", _("Action en lot")
    DETECTION = "detection", _("Détection d'anomalies")
    # KAN-22 / KAN-31 : conservation, droits des personnes et anonymisation du journal.
    PURGE = "purge_donnees", _("Purge des données personnelles")
    DROIT_ACCES = "droit_acces", _("Droit d'accès (export des données)")
    DROIT_SUPPRESSION = "droit_suppression", _("Droit de suppression")
    AUDIT_ANONYMISATION = "audit_anonymisation", _("Anonymisation du journal")
    # KAN-26 : vérification des privilèges de l'accès à la base du site (codes de contrôle seuls).
    VERIFICATION_ACCES_SITE = "verification_acces_site", _("Vérification de l'accès au site")


class AppendOnlyError(Exception):
    """Levée lors d'une tentative de modification ou suppression d'une entrée d'audit."""


class JournalAuditQuerySet(models.QuerySet):
    def update(self, **kwargs):
        raise AppendOnlyError("Le journal d'audit est en ajout seul.")

    def delete(self):
        raise AppendOnlyError("Le journal d'audit est en ajout seul.")

    def _anonymiser(self, **valeurs):
        """Mise à jour réservée à ``apps.audit.anonymisation`` (KAN-31) : le trigger ne l'accepte
        que dans la procédure (variable de session ``mafoa.audit_anonymisation``) et seulement
        pour les colonnes anonymisables."""
        return super().update(**valeurs)


class JournalAudit(models.Model):
    """Entrée du journal d'audit.

    En ajout seul, protégé à trois niveaux : ``save``/``delete`` du modèle, admin en
    lecture seule et trigger PostgreSQL qui refuse tout UPDATE, DELETE ou TRUNCATE
    (migrations 0002 et 0008). Seule exception (KAN-31, migrations 0007 et 0008) :
    l'anonymisation contrôlée des données personnelles (``apps.audit.anonymisation``), limitée
    par le trigger à un **effacement monotone** (valeurs remplacées par « [anonymisé] », IP
    tronquée, libellé neutre) ; elle ne touche ni l'action, ni l'objet, ni l'horodatage, ni
    l'acteur, et elle est elle-même journalisée. Aucune suppression.
    """

    timestamp = models.DateTimeField(_("horodatage"), auto_now_add=True, db_index=True)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("acteur"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    actor_repr = models.CharField(_("acteur (libellé)"), max_length=255, blank=True)
    action = models.CharField(
        _("action"), max_length=40, choices=AuditAction.choices, db_index=True
    )
    content_type = models.ForeignKey(
        ContentType, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    object_id = models.CharField(_("identifiant objet"), max_length=64, blank=True, db_index=True)
    object_repr = models.CharField(_("objet"), max_length=255, blank=True)
    before = models.JSONField(_("avant"), null=True, blank=True, encoder=DjangoJSONEncoder)
    after = models.JSONField(_("après"), null=True, blank=True, encoder=DjangoJSONEncoder)
    ip_address = models.GenericIPAddressField(_("adresse IP"), null=True, blank=True)
    user_agent = models.CharField(_("navigateur"), max_length=255, blank=True)
    metadata = models.JSONField(
        _("métadonnées"), default=dict, blank=True, encoder=DjangoJSONEncoder
    )
    #: Date de l'anonymisation contrôlée (KAN-31) ; vide tant que l'entrée est intacte.
    anonymise_le = models.DateTimeField(_("anonymisée le"), null=True, blank=True, editable=False)
    #: Version de l'inventaire des données personnelles appliquée (KAN-31) : une entrée
    #: anonymisée selon une version antérieure est reprise par le passage par ancienneté.
    anonymise_version = models.PositiveSmallIntegerField(
        _("version de l'inventaire appliquée"), null=True, blank=True, editable=False
    )

    objects = JournalAuditQuerySet.as_manager()

    class Meta:
        verbose_name = _("entrée du journal d'audit")
        verbose_name_plural = _("journal d'audit")
        ordering = ["-timestamp", "-id"]
        indexes = [
            models.Index(fields=["content_type", "object_id"]),
            # Filtre « dossier » du journal et panneau des consultations (KAN-14, règle 18).
            models.Index(KT("metadata__candidature_id"), name="audit_meta_candidature_idx"),
            # Filtre « acteur » trié par date (KAN-14, règle 18).
            models.Index(fields=["actor", "timestamp"], name="audit_actor_ts_idx"),
            # Reconstitution d'un lot et contrôle de rejeu (KAN-15, règles 19 et 29).
            models.Index(KT("metadata__lot_id"), name="audit_meta_lot_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.timestamp:%Y-%m-%d %H:%M} {self.actor_repr} {self.action} {self.object_repr}"

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise AppendOnlyError("Le journal d'audit est en ajout seul.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise AppendOnlyError("Le journal d'audit est en ajout seul.")
