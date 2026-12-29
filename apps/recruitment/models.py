from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _
from django.utils.translation import pgettext_lazy

from apps.evaluation.eligibility import referentiels
from apps.evaluation.eligibility.levels import NiveauEtudes

from .normalization import (
    identity_key,
    nom_de_reference,
    normalize_cin,
    normalize_email,
    normalize_name,
    normalize_phone,
)


class TimeStampedModel(models.Model):
    created_at = models.DateTimeField(_("créé le"), auto_now_add=True)
    updated_at = models.DateTimeField(_("modifié le"), auto_now=True)

    class Meta:
        abstract = True


class SourceRefMixin(models.Model):
    """Référence vers l'objet d'origine sur le site (identifiant + dernière synchronisation)."""

    source_id = models.CharField(_("identifiant site"), max_length=100, blank=True, db_index=True)
    source_synced_at = models.DateTimeField(_("synchronisé le"), null=True, blank=True)

    class Meta:
        abstract = True

    @classmethod
    def unique_source_constraint(cls, name: str) -> models.UniqueConstraint:
        return models.UniqueConstraint(fields=["source_id"], condition=~Q(source_id=""), name=name)


class Fonction(models.TextChoices):
    DIRECTEUR = "directeur", _("Directeur")
    CHEF_DEPARTEMENT = "chef_departement", _("Chef de département")
    CHEF_DIVISION = "chef_division", _("Chef de division")
    CHEF_SERVICE = "chef_service", _("Chef de service")
    RESPONSABLE = "responsable", _("Responsable")
    INGENIEUR = "ingenieur", _("Ingénieur")
    ARCHITECTE = "architecte", _("Architecte")
    TECHNICIEN = "technicien", _("Technicien")
    AGENT = "agent", _("Agent")
    OUVRIER = "ouvrier", _("Ouvrier")
    INGENIEUR_CADRE = "ingenieur_cadre", _("Ingénieur / Cadre")
    # KAN-46, règle 16 : fonctions hiérarchiques du site (ids 47 et 48, à confirmer).
    CADRE = "cadre", _("Cadre")
    EMPLOYE = "employe", _("Employé")


#: Fuseau des dates et heures limites saisies sur le site : UTC+1 **fixe** (réglage du site
#: ``Etc/GMT-1``), jamais ``Africa/Casablanca`` (KAN-46, règle 22).
FUSEAU_SITE = ZoneInfo("Etc/GMT-1")
#: Heure de clôture d'un poste sans heure limite.
HEURE_LIMITE_PAR_DEFAUT = time(23, 59, 59)


class ModeTravail(models.TextChoices):
    PRESENTIEL = "presentiel", _("Présentiel")
    HYBRIDE = "hybride", _("Hybride")
    TELETRAVAIL = "teletravail", _("Télétravail")


def valider_pieces_obligatoires(value) -> None:
    """Pièces obligatoires (KAN-42, règle 14) : liste de types de ``Piece.Type`` hors « autre »."""
    if value is None:
        return
    if not isinstance(value, list):
        raise ValidationError(
            _('Liste de types de pièce attendue (ex. ["cv", "diplome"]).'), code="invalid"
        )
    permis = set(Piece.TYPES_OBLIGATOIRES)
    refuses = [v for v in value if not isinstance(v, str) or v not in permis]
    if refuses:
        raise ValidationError(
            _("Type de pièce non permis : %(v)s. Valeurs possibles : %(p)s."),
            code="invalid",
            params={"v": ", ".join(map(str, refuses)), "p": ", ".join(Piece.TYPES_OBLIGATOIRES)},
        )
    if len(set(value)) != len(value):
        raise ValidationError(_("Un type de pièce est répété."), code="invalid")


class PiecesObligatoiresMixin(models.Model):
    """Pièces obligatoires d'un concours, d'un poste ou d'une offre (KAN-42, règle 14).

    ``None`` = valeur par défaut (héritée du concours pour un poste, puis paramètre
    ``PIECES_OBLIGATOIRES_DEFAUT``) ; ``[]`` = aucune pièce obligatoire.
    """

    pieces_obligatoires = models.JSONField(
        _("pièces obligatoires"),
        null=True,
        blank=True,
        default=None,
        validators=[valider_pieces_obligatoires],
        help_text=(
            _(
                'Liste de types de pièce, ex. ["cv", "diplome", "attestation_travail"]. '
                "Vide : valeur par défaut. [] : aucune pièce obligatoire."
            )
        ),
    )

    class Meta:
        abstract = True


class Organisation(SourceRefMixin, TimeStampedModel):
    class Type(models.TextChoices):
        PUBLIC = "public", _("Entité publique")
        PRIVE = "prive", _("Entreprise privée")

    nom = models.CharField(_("nom"), max_length=255)
    type = models.CharField(_("type"), max_length=10, choices=Type.choices)
    ville = models.CharField(_("ville"), max_length=100, blank=True)

    class Meta:
        verbose_name = _("organisation")
        verbose_name_plural = _("organisations")
        ordering = ["nom"]
        constraints = [SourceRefMixin.unique_source_constraint("uniq_organisation_source")]

    def __str__(self) -> str:
        return self.nom


class ReferentielsSiteMixin(models.Model):
    """Identifiants et libellés des référentiels du site (KAN-46, règles 16 et 17)."""

    secteur_id_site = models.BigIntegerField(_("id du secteur (site)"), null=True, blank=True)
    fonction_id_site = models.BigIntegerField(_("id de la fonction (site)"), null=True, blank=True)
    fonction_libelle_site = models.CharField(
        _("fonction (libellé du site)"),
        max_length=150,
        blank=True,
        help_text=_("Conservé même quand il ne correspond à aucune fonction (famille de métiers)."),
    )

    class Meta:
        abstract = True

    @property
    def fonction_affichee(self) -> str:
        """Fonction connue, sinon libellé du site (famille de métiers), sinon vide."""
        if self.fonction:
            return self.get_fonction_display()
        return self.fonction_libelle_site


class Concours(SourceRefMixin, PiecesObligatoiresMixin, TimeStampedModel):
    class Statut(models.TextChoices):
        BROUILLON = "brouillon", _("Brouillon")
        OUVERT = "ouvert", _("Postulation ouverte")
        CLOTURE = "cloture", _("Postulation terminée")
        EN_EVALUATION = "en_evaluation", _("En évaluation")
        TERMINE = "termine", _("Terminé")

    organisation = models.ForeignKey(
        Organisation,
        verbose_name=_("organisation"),
        on_delete=models.PROTECT,
        related_name="concours",
    )
    intitule = models.CharField(_("intitulé"), max_length=255)
    slug = models.SlugField(_("slug"), max_length=255, blank=True)
    description = models.TextField(_("description"), blank=True)
    date_publication = models.DateField(_("date de publication"), null=True, blank=True)
    date_limite = models.DateField(_("date limite"), null=True, blank=True)
    statut = models.CharField(
        _("statut"), max_length=20, choices=Statut.choices, default=Statut.OUVERT
    )
    # Réglages du site (KAN-46, règle 26).
    plusieurs_postes_autorises = models.BooleanField(
        _("plusieurs postes autorisés par candidat"), default=False
    )
    formulaire_simplifie = models.BooleanField(_("formulaire simplifié"), default=True)
    nombre_postes_annonce = models.PositiveIntegerField(
        _("nombre de postes annoncé"), null=True, blank=True, help_text=_("Saisi sur le site.")
    )
    archive_site = models.BooleanField(
        _("archivé sur le site"),
        default=False,
        help_text=_("Informatif : ne termine jamais un concours (KAN-46, règle 25)."),
    )

    #: Statuts posés par la synchronisation ; « En évaluation » et « Terminé » (Mafoa) ne sont
    #: jamais écrasés (règle 25).
    STATUTS_SYNCHRONISES = ("brouillon", "ouvert", "cloture")

    class Meta:
        verbose_name = _("concours")
        verbose_name_plural = _("concours")
        ordering = ["-date_limite", "intitule"]
        constraints = [SourceRefMixin.unique_source_constraint("uniq_concours_source")]

    def __str__(self) -> str:
        return self.intitule

    @property
    def nombre_postes_total(self) -> int:
        return sum(self.postes.values_list("nombre_postes", flat=True))


class CriteresEligibiliteMixin(models.Model):
    """Critères d'éligibilité structurés, interprétés par le moteur déterministe."""

    niveau_etudes_min = models.SmallIntegerField(
        _("niveau d'études minimum"), choices=NiveauEtudes.choices(), null=True, blank=True
    )
    niveau_etudes_code_site = models.CharField(
        _("niveau d'études (code du site)"),
        max_length=40,
        blank=True,
        help_text=_("Code tel que saisi sur le site (« NIVEAU_BAC+2 »…), pour l'affichage."),
    )
    specialites_acceptees = models.JSONField(
        _("spécialités acceptées"),
        default=list,
        blank=True,
        help_text=_("Liste de libellés. Vide : toute spécialité acceptée."),
    )
    experience_min_annees = models.DecimalField(
        _("expérience minimale (années)"), max_digits=4, decimal_places=1, null=True, blank=True
    )
    experience_max_annees = models.DecimalField(
        _("expérience maximale (années)"), max_digits=4, decimal_places=1, null=True, blank=True
    )
    autres_criteres = models.TextField(
        _("autres critères"),
        blank=True,
        help_text=_("Critères non automatisés : vérification humaine."),
    )

    class Meta:
        abstract = True

    @property
    def niveau_etudes_affiche(self) -> str:
        """Libellé du site (« Niveau Bac+2 ») s'il est connu, sinon le niveau de l'application."""
        if self.niveau_etudes_code_site:
            return referentiels.libelle_niveau_site(self.niveau_etudes_code_site)
        return self.get_niveau_etudes_min_display() if self.niveau_etudes_min is not None else ""


class PosteConcours(
    SourceRefMixin,
    CriteresEligibiliteMixin,
    PiecesObligatoiresMixin,
    ReferentielsSiteMixin,
    TimeStampedModel,
):
    concours = models.ForeignKey(
        Concours, verbose_name=_("concours"), on_delete=models.CASCADE, related_name="postes"
    )
    intitule = models.CharField(_("intitulé"), max_length=255)
    reference = models.CharField(_("référence"), max_length=50, blank=True)
    slug = models.SlugField(_("slug"), max_length=255, blank=True)
    secteur = models.CharField(_("secteur"), max_length=150, blank=True)
    fonction = models.CharField(_("fonction"), max_length=30, choices=Fonction.choices, blank=True)
    nombre_postes = models.PositiveIntegerField(_("nombre de postes"), default=1)
    mode_travail = models.CharField(
        _("mode de travail"),
        max_length=20,
        choices=ModeTravail.choices,
        default=ModeTravail.PRESENTIEL,
    )
    ville = models.CharField(_("ville"), max_length=100, blank=True)
    description = models.TextField(_("description"), blank=True)
    missions = models.TextField(_("missions"), blank=True)
    date_publication = models.DateField(_("date de publication"), null=True, blank=True)
    date_limite = models.DateField(_("date limite"), null=True, blank=True)
    heure_limite = models.TimeField(
        _("heure limite (site, UTC+1)"),
        null=True,
        blank=True,
        help_text=_("Heure saisie sur le site, sans fuseau : UTC+1 fixe."),
    )
    etapes = models.JSONField(
        _("étapes"),
        default=list,
        blank=True,
        help_text=_("Liste ordonnée {rang, libelle, date} importée du site (lecture seule)."),
    )
    types_diplome_acceptes = models.JSONField(
        _("types de diplôme acceptés (indicatif)"),
        default=list,
        blank=True,
        help_text=_("Critère indicatif, non interprété par le moteur d'éligibilité."),
    )
    # KAN-46, règle 47 : ``allow_documents`` du site ; faux = candidature sans document.
    documents_demandes = models.BooleanField(
        _("documents demandés"),
        default=True,
        help_text=_("Faux : le site ne demande aucun document (aucune pièce obligatoire)."),
    )

    class Meta:
        verbose_name = _("poste de concours")
        verbose_name_plural = _("postes de concours")
        ordering = ["concours", "reference", "intitule"]
        constraints = [SourceRefMixin.unique_source_constraint("uniq_posteconcours_source")]

    def __str__(self) -> str:
        return f"{self.reference} — {self.intitule}" if self.reference else self.intitule

    @property
    def date_reference(self):
        """Date à laquelle l'expérience est calculée : date limite du poste, sinon du concours."""
        return self.date_limite or self.concours.date_limite

    @property
    def cloture_le(self) -> datetime | None:
        """Instant de clôture (KAN-46, règle 22) : date limite + heure limite (23:59:59 sans
        heure), interprétées en UTC+1 fixe. Sans date propre : date limite du concours."""
        if self.date_limite is not None:
            jour, heure = self.date_limite, self.heure_limite or HEURE_LIMITE_PAR_DEFAUT
        elif self.concours.date_limite is not None:
            jour, heure = self.concours.date_limite, HEURE_LIMITE_PAR_DEFAUT
        else:
            return None
        return datetime.combine(jour, heure, tzinfo=FUSEAU_SITE)

    def est_clos(self, maintenant: datetime | None = None) -> bool:
        """« Postulation terminée » dès que ``maintenant ≥ cloture_le`` (règle 24)."""
        cloture = self.cloture_le
        return cloture is not None and (maintenant or timezone.now()) >= cloture

    @property
    def statut_postulation(self) -> str:
        if self.cloture_le is None:
            return ""
        return str(
            Concours.Statut.CLOTURE.label if self.est_clos() else Concours.Statut.OUVERT.label
        )

    @property
    def cloture_affichee(self) -> dict | None:
        """Clôture dans le fuseau de l'application (règle 23) et, si l'heure locale diffère de
        l'heure saisie sur le site (Maroc à UTC+0), l'heure du site."""
        cloture = self.cloture_le
        if cloture is None:
            return None
        local = cloture.astimezone(ZoneInfo(settings.TIME_ZONE))
        texte = f"{local:%d/%m/%Y} à {local:%H:%M}"
        heure_site = ""
        if local.utcoffset() != cloture.utcoffset():
            heure_site = f"{cloture:%H:%M}"
        return {"texte": texte, "heure_site": heure_site}

    @property
    def etapes_affichees(self) -> list[dict]:
        """Étapes ordonnées avec la marque de l'étape courante (règle 27)."""
        etapes = sorted(
            (e for e in (self.etapes or []) if isinstance(e, dict) and e.get("libelle")),
            key=lambda e: e.get("rang") or 0,
        )
        courante = self.etape_courante()
        result = []
        for e in etapes:
            result.append(
                {
                    "rang": e.get("rang"),
                    "libelle": e["libelle"],
                    "date": _date_iso(e.get("date")),
                    "courante": courante is not None and e is courante,
                }
            )
        return result

    def etape_courante(self, aujourd_hui=None) -> dict | None:
        """Dernière étape dont la date est atteinte (date locale ``Africa/Casablanca``)."""
        aujourd_hui = aujourd_hui or timezone.localdate()
        courante = None
        for e in sorted(
            (e for e in (self.etapes or []) if isinstance(e, dict) and e.get("libelle")),
            key=lambda e: e.get("rang") or 0,
        ):
            jour = _date_iso(e.get("date"))
            if jour is None:
                continue
            if jour > aujourd_hui:
                break
            courante = e
        return courante


def _date_iso(valeur):
    if isinstance(valeur, date):
        return valeur
    try:
        return date.fromisoformat(str(valeur)) if valeur else None
    except ValueError:
        return None


class OffreEmploi(
    SourceRefMixin,
    CriteresEligibiliteMixin,
    PiecesObligatoiresMixin,
    ReferentielsSiteMixin,
    TimeStampedModel,
):
    class Statut(models.TextChoices):
        OUVERTE = "ouverte", _("Ouverte")
        FERMEE = "fermee", _("Fermée")
        POURVUE = "pourvue", _("Pourvue")

    organisation = models.ForeignKey(
        Organisation,
        verbose_name=_("organisation"),
        on_delete=models.PROTECT,
        related_name="offres",
    )
    entreprise_confidentielle = models.BooleanField(
        _("entreprise confidentielle"),
        default=False,
        help_text=(
            _(
                "Affichée « Entreprise confidentielle » : le nom de l’organisation n’est jamais montré."
            )
        ),
    )
    intitule = models.CharField(_("intitulé"), max_length=255)
    slug = models.SlugField(_("slug"), max_length=255, blank=True)
    ville = models.CharField(_("ville"), max_length=100, blank=True)
    type_contrat = models.CharField(_("type de contrat"), max_length=30, blank=True)
    mode_travail = models.CharField(
        _("mode de travail"),
        max_length=20,
        choices=ModeTravail.choices,
        default=ModeTravail.PRESENTIEL,
    )
    secteur = models.CharField(_("secteur"), max_length=150, blank=True)
    fonction = models.CharField(_("fonction"), max_length=30, choices=Fonction.choices, blank=True)
    nombre_postes = models.PositiveIntegerField(_("nombre de postes"), default=1)
    salaire = models.CharField(_("salaire"), max_length=100, blank=True)
    fiche_de_poste = models.TextField(_("fiche de poste"), blank=True)
    competences = models.JSONField(_("compétences attendues"), default=list, blank=True)
    date_publication = models.DateField(_("date de publication"), null=True, blank=True)
    date_limite = models.DateField(_("date limite"), null=True, blank=True)
    statut = models.CharField(
        _("statut"), max_length=20, choices=Statut.choices, default=Statut.OUVERTE
    )
    # Exigence d'expérience du site (KAN-46, règle 13), conservée pour l'affichage.
    experience_tranche = models.CharField(
        _("tranche d'expérience (site)"), max_length=10, blank=True
    )
    experience_libre = models.CharField(
        _("niveaux d'expérience libres (site)"), max_length=255, blank=True
    )

    class Meta:
        verbose_name = _("offre d'emploi")
        verbose_name_plural = _("offres d'emploi")
        ordering = ["-date_publication", "intitule"]
        constraints = [SourceRefMixin.unique_source_constraint("uniq_offreemploi_source")]

    def __str__(self) -> str:
        return self.intitule

    @property
    def date_reference(self):
        return self.date_limite

    @property
    def experience_site_affichee(self) -> str:
        """Exigence telle que saisie sur le site (tranche ou texte libre), pour l'affichage."""
        if self.experience_tranche:
            return referentiels.libelle_tranche(self.experience_tranche)
        return self.experience_libre


class Candidat(SourceRefMixin, TimeStampedModel):
    """Identité et contacts d'un candidat.

    ``nom_complet`` est la source de vérité (KAN-46, règle 35) : le site n'a qu'un champ « nom
    complet », saisi librement. ``nom`` et ``prenom`` ne sont renseignés que si la source les
    fournit séparément de façon fiable (jamais le site) ; aucun découpage automatique.

    ``sexe`` et ``region`` ne doivent JAMAIS servir de critère d'évaluation. Réservés au contrôle
    des écarts (biais) prévu en vague 2, ils ne sont plus alimentés par la synchronisation
    (KAN-46, règle 38).
    """

    class Sexe(models.TextChoices):
        FEMME = "F", _("Femme")
        HOMME = "M", _("Homme")

    nom_complet = models.CharField(
        _("nom complet"),
        max_length=255,
        blank=True,
        help_text=_("Nom complet tel que saisi sur le site (source de vérité)."),
    )
    nom = models.CharField(
        _("nom"),
        max_length=150,
        blank=True,
        help_text=_("Seulement si fourni séparément et fiable."),
    )
    prenom = models.CharField(
        _("prénom"),
        max_length=150,
        blank=True,
        help_text=_("Seulement si fourni séparément et fiable."),
    )
    email = models.EmailField(_("email"), blank=True)
    telephone = models.CharField(_("téléphone"), max_length=30, blank=True)
    date_naissance = models.DateField(_("date de naissance"), null=True, blank=True)
    cin = models.CharField(_("CIN"), max_length=20, blank=True)
    ville = models.CharField(_("ville"), max_length=100, blank=True)
    region = models.CharField(
        _("région (contrôle des biais uniquement)"), max_length=100, blank=True
    )
    sexe = models.CharField(
        _("sexe (contrôle des biais uniquement)"), max_length=1, choices=Sexe.choices, blank=True
    )

    # Clés de rapprochement pour la détection des doublons (calculées).
    email_normalise = models.CharField(max_length=255, blank=True, db_index=True, editable=False)
    telephone_normalise = models.CharField(max_length=30, blank=True, db_index=True, editable=False)
    nom_normalise = models.CharField(max_length=300, blank=True, db_index=True, editable=False)
    cle_identite = models.CharField(max_length=320, blank=True, db_index=True, editable=False)
    # KAN-42, Q3 bis révisée : la CIN est une clé de rapprochement (jamais affichée ni
    # journalisée par la détection).
    cin_normalise = models.CharField(max_length=20, blank=True, db_index=True, editable=False)
    # KAN-46, règle 67 : compte supprimé ou désactivé sur le site (marques posées par la
    # synchronisation complète, levées si le compte réapparaît ; jamais de suppression).
    compte_absent_le = models.DateTimeField(
        _("compte supprimé du site le"), null=True, blank=True, editable=False
    )
    compte_desactive_le = models.DateTimeField(
        _("compte désactivé sur le site le"), null=True, blank=True, editable=False
    )

    class Meta:
        verbose_name = _("candidat")
        verbose_name_plural = _("candidats")
        ordering = ["nom_normalise", "id"]
        constraints = [SourceRefMixin.unique_source_constraint("uniq_candidat_source")]

    def __str__(self) -> str:
        return self.nom_affiche

    def save(self, *args, **kwargs):
        self.nom_complet = (self.nom_complet or "").strip()
        if not self.nom_complet and (self.nom or self.prenom):
            # Source qui fournit nom et prénom séparés : le nom complet les reprend.
            self.nom_complet = f"{self.prenom or ''} {self.nom or ''}".strip()
        reference = nom_de_reference(self.nom_complet, self.nom, self.prenom)
        self.email_normalise = normalize_email(self.email)
        self.telephone_normalise = normalize_phone(self.telephone)
        self.nom_normalise = normalize_name(reference)
        self.cle_identite = identity_key(reference, "", self.date_naissance)
        self.cin_normalise = normalize_cin(self.cin)
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            kwargs["update_fields"] = set(update_fields) | {
                "nom_complet",
                "email_normalise",
                "telephone_normalise",
                "nom_normalise",
                "cle_identite",
                "cin_normalise",
            }
        super().save(*args, **kwargs)

    @property
    def noms_fiables(self) -> bool:
        return bool((self.nom or "").strip() and (self.prenom or "").strip())

    @property
    def nom_affiche(self) -> str:
        """« NOM Prénom » si nom et prénom sont fiables, sinon le nom complet tel que saisi,
        sinon « Candidat #<id> » (règle 36)."""
        if self.noms_fiables:
            return f"{self.nom.strip().upper()} {self.prenom.strip()}"
        if (self.nom_complet or "").strip():
            return self.nom_complet.strip()
        return f"Candidat #{self.pk}" if self.pk else "Candidat"

    @property
    def initiales(self) -> str:
        """Deux premières lettres des deux premiers mots du nom affiché (avatar)."""
        if self.noms_fiables:
            mots = [self.prenom.strip(), self.nom.strip()]
        else:
            mots = (self.nom_complet or "").split()
        return "".join(m[0] for m in mots[:2] if m).upper()

    @property
    def mots_du_nom(self) -> list[str]:
        """Textes du nom à masquer ou pseudonymiser (KAN-46, règle 40) : nom complet, nom et
        prénom s'ils existent."""
        return [v for v in (self.nom_complet, self.nom, self.prenom) if (v or "").strip()]


class CandidatureQuerySet(models.QuerySet):
    def bulk_create(self, objs, *args, **kwargs):
        # Même commodité que ``Candidature.save()`` (règle 3) : jamais « spontanée » par défaut.
        objs = list(objs)
        for obj in objs:
            obj.renseigner_type()
        return super().bulk_create(objs, *args, **kwargs)


class Candidature(SourceRefMixin, TimeStampedModel):
    class Statut(models.TextChoices):
        RECUE = "recue", _("Reçue")
        EN_ANALYSE = "en_analyse", _("En analyse")
        ELIGIBLE = "eligible", _("Éligible")
        NON_ELIGIBLE = "non_eligible", _("Non éligible")
        A_VERIFIER = "a_verifier", _("À vérifier")
        PRESELECTIONNEE = "preselectionnee", _("Présélectionnée")
        CONVOQUEE = "convoquee", _("Convoquée")
        RETENUE = "retenue", _("Retenue")
        REJETEE = "rejetee", _("Rejetée")
        # Candidatures spontanées uniquement (KAN-39, règle 4).
        VIVIER = "vivier", _("Conservée au vivier")

    class Type(models.TextChoices):
        """Nature de la candidature (KAN-39, règle 1) : explicite, jamais déduite « spontanée »."""

        CONCOURS = "concours", _("Concours")
        OFFRE = "offre", _("Offre d’emploi")
        SPONTANEE = "spontanee", _("Candidature spontanée")

    class MotifAbsence(models.TextChoices):
        """Pourquoi une candidature n'est plus présente sur le site (KAN-46, règle 67)."""

        SUPPRIMEE = "supprimee", _("Retirée du site")
        COMPTE_SUPPRIME = "compte_supprime", _("Compte supprimé")
        COMPTE_DESACTIVE = "compte_desactive", _("Compte désactivé")

    class MotifHorsPerimetre(models.TextChoices):
        """Sortie du périmètre des candidatures spontanées (KAN-46, règles 56 et 57)."""

        A_POSTULE = "a_postule", _("A postulé depuis à un poste ou une offre")
        CV_RETIRE = "cv_retire", _("CV retiré du site")

    #: Statuts permis pour une candidature spontanée (règle 5) ; les autres types n'ont jamais
    #: le statut « vivier ».
    STATUTS_SPONTANEE = ("recue", "en_analyse", "vivier", "rejetee")

    candidat = models.ForeignKey(
        Candidat, verbose_name=_("candidat"), on_delete=models.PROTECT, related_name="candidatures"
    )
    poste_concours = models.ForeignKey(
        PosteConcours,
        verbose_name=_("poste de concours"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="candidatures",
    )
    offre = models.ForeignKey(
        OffreEmploi,
        verbose_name=_("offre d'emploi"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="candidatures",
    )
    # Dénormalisé depuis poste_concours (filtres, détection « plusieurs postes », KAN-46).
    concours = models.ForeignKey(
        Concours,
        verbose_name=_("concours"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="candidatures",
        editable=False,
    )
    # Renseigné à la création, jamais modifié ensuite (règle 14) ; ``save()`` ne déduit que
    # « concours » ou « offre », jamais « spontanée » (règle 3).
    type = models.CharField(_("type"), max_length=10, choices=Type.choices, db_index=True)
    date_candidature = models.DateTimeField(_("date de candidature"))
    statut = models.CharField(
        _("statut"), max_length=20, choices=Statut.choices, default=Statut.RECUE
    )
    donnees_declarees = models.JSONField(
        _("données déclarées"),
        default=dict,
        blank=True,
        help_text=_("Formation et expériences saisies par le candidat sur le site."),
    )
    # Dernière exécution complète du détecteur d'anomalies pour ce dossier (KAN-42, règle 20).
    anomalies_verifiees_le = models.DateTimeField(
        _("anomalies vérifiées le"), null=True, blank=True, editable=False
    )
    # KAN-46, règle 46 : empreinte des champs sources (diplôme, snapshot filtré, nom du fichier
    # « Documents ») et dernière modification constatée à la source après le premier import.
    empreinte_source = models.CharField(
        _("empreinte des données sources"), max_length=64, blank=True, editable=False
    )
    modifiee_source_le = models.DateTimeField(
        _("modifiée sur le site le"),
        null=True,
        blank=True,
        editable=False,
        help_text=_("Dernière modification du dossier constatée sur le site après son dépôt."),
    )
    modifiee_source_apres_decision = models.BooleanField(
        _("modifiée après une décision humaine"), default=False, editable=False
    )
    # KAN-46, règles 67 à 70 : candidature absente du site (supprimée, compte supprimé ou
    # désactivé). Marque posée par la synchronisation complète, levée à la réapparition ; la
    # candidature, son statut, ses décisions et ses pièces sont toujours conservés.
    absente_du_site_le = models.DateTimeField(
        _("absente du site le"), null=True, blank=True, editable=False
    )
    motif_absence = models.CharField(
        _("motif de l'absence"),
        max_length=20,
        choices=MotifAbsence.choices,
        blank=True,
        editable=False,
    )
    # Dernière synchronisation complète ayant vu la candidature dans les identifiants du site
    # (KAN-46, règle 68) : ``None`` tant que la présence n'a jamais pu être vérifiée (source sans
    # ``list_identifiants``) ; l'export et le filtre affichent alors « Non vérifiée ».
    presence_verifiee_le = models.DateTimeField(
        _("présence vérifiée le"), null=True, blank=True, editable=False
    )
    # KAN-46, règles 56 et 57 : candidature spontanée sortie du périmètre (le compte a postulé :
    # sortie définitive ; CV retiré : réintégration si un CV est de nouveau déposé). Dossier figé,
    # plus de décision possible, jamais supprimé.
    hors_perimetre_le = models.DateTimeField(
        _("hors périmètre depuis le"), null=True, blank=True, editable=False
    )
    motif_hors_perimetre = models.CharField(
        _("motif de la sortie du périmètre"),
        max_length=20,
        choices=MotifHorsPerimetre.choices,
        blank=True,
        editable=False,
    )

    objects = CandidatureQuerySet.as_manager()

    class Meta:
        verbose_name = _("candidature")
        verbose_name_plural = _("candidatures")
        ordering = ["-date_candidature"]
        constraints = [
            SourceRefMixin.unique_source_constraint("uniq_candidature_source"),
            # Remplace « candidature_poste_xor_offre » (KAN-39, règle 2).
            models.CheckConstraint(
                condition=(
                    Q(type="concours", poste_concours__isnull=False, offre__isnull=True)
                    | Q(type="offre", offre__isnull=False, poste_concours__isnull=True)
                    | Q(
                        type="spontanee",
                        poste_concours__isnull=True,
                        offre__isnull=True,
                        concours__isnull=True,
                    )
                ),
                name="candidature_type_cible",
                violation_error_message=_(
                    "Type et cible incohérents : un poste pour un concours, une offre pour une "
                    "offre d'emploi, ni l'un ni l'autre pour une candidature spontanée."
                ),
            ),
            models.CheckConstraint(
                condition=(
                    Q(type="spontanee", statut__in=["recue", "en_analyse", "vivier", "rejetee"])
                    | (~Q(type="spontanee") & ~Q(statut="vivier"))
                ),
                name="candidature_statut_selon_type",
                violation_error_message=_("Statut non permis pour ce type de candidature."),
            ),
            # KAN-46, règle 30 : un dépôt par poste (``unique_together`` du site). Plusieurs
            # postes d'un même concours sont permis : signalés par une anomalie (règle 32).
            models.UniqueConstraint(
                fields=["candidat", "poste_concours"],
                condition=Q(poste_concours__isnull=False),
                name="uniq_candidature_par_poste",
                violation_error_message=_("Ce candidat a déjà postulé à ce poste."),
            ),
            models.UniqueConstraint(
                fields=["candidat", "offre"],
                condition=Q(offre__isnull=False),
                name="uniq_candidature_par_offre",
            ),
        ]
        indexes = [
            models.Index(fields=["type", "date_candidature"], name="candidature_type_date_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.candidat} → {self.cible_libelle}"

    def save(self, *args, **kwargs):
        self.renseigner_type()
        self.concours_id = self.poste_concours.concours_id if self.poste_concours_id else None
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            # Ex. update_or_create : le concours dérivé doit suivre le poste.
            kwargs["update_fields"] = set(update_fields) | {"concours"}
        super().save(*args, **kwargs)

    @property
    def est_absente_du_site(self) -> bool:
        return self.absente_du_site_le is not None

    @property
    def est_hors_perimetre(self) -> bool:
        return self.hors_perimetre_le is not None

    def renseigner_type(self) -> None:
        """Commodité (règle 3) : type vide → « concours » si poste, « offre » si offre ; jamais
        « spontanée ». Sans cible ni type, la contrainte de base refuse l'enregistrement."""
        if not self.type:
            if self.poste_concours_id:
                self.type = self.Type.CONCOURS
            elif self.offre_id:
                self.type = self.Type.OFFRE

    @property
    def cible(self):
        return self.poste_concours or self.offre

    @property
    def est_spontanee(self) -> bool:
        return self.type == self.Type.SPONTANEE

    @property
    def cible_libelle(self) -> str:
        """Cible en texte : poste, offre ou « Candidature spontanée » (règle 9)."""
        cible = self.cible
        if cible is None and self.est_spontanee:
            return str(self.Type.SPONTANEE.label)
        return str(cible)

    @classmethod
    def statut_choices_avec_cible(cls) -> list[tuple[str, str]]:
        """Statuts possibles d'une candidature de concours ou d'offre (sans « vivier »)."""
        return [(v, label) for v, label in cls.Statut.choices if v != cls.Statut.VIVIER]

    @classmethod
    def statut_choices_spontanee(cls) -> list[tuple[str, str]]:
        return [(v, cls.Statut(v).label) for v in cls.STATUTS_SPONTANEE]


class DetailsSpontanee(TimeStampedModel):
    """Souhaits d'une candidature spontanée (KAN-39, règle 7), un-à-un avec la candidature.

    Structure à confirmer avec le code source du site (QS2). Aucun champ sur le sexe, l'âge,
    la situation familiale ou la photo.
    """

    MESSAGE_MAX = 5000

    candidature = models.OneToOneField(
        Candidature,
        verbose_name=_("candidature"),
        on_delete=models.CASCADE,
        related_name="details_spontanee",
    )
    fonction_souhaitee = models.CharField(
        _("fonction souhaitée"), max_length=30, choices=Fonction.choices, blank=True
    )
    fonction_souhaitee_brute = models.CharField(
        _("fonction souhaitée (libellé du site)"),
        max_length=150,
        blank=True,
        help_text=_("Libellé d'origine quand il ne correspond à aucune fonction connue."),
    )
    secteur_souhaite = models.CharField(_("secteur souhaité"), max_length=150, blank=True)
    lieu_souhaite = models.CharField(
        _("lieu de travail souhaité"),
        max_length=100,
        blank=True,
        help_text=_("Préférence de mobilité déclarée, distincte de la ville de résidence."),
    )
    disponibilite = models.CharField(_("disponibilité"), max_length=100, blank=True)
    message = models.TextField(_("message du candidat"), blank=True)
    message_tronque = models.BooleanField(_("message tronqué"), default=False)
    consentement_vivier = models.BooleanField(
        _("consentement au vivier"), null=True, blank=True, help_text=_("Vide : non renseigné.")
    )
    consentement_le = models.DateTimeField(_("consentement le"), null=True, blank=True)
    mise_a_jour_source_le = models.DateTimeField(
        _("dernière mise à jour à la source"),
        null=True,
        blank=True,
        help_text=(
            _(
                "Point de départ de la conservation : date de mise à jour du profil, ou date de la "
                "synchronisation qui a constaté un changement du profil (KAN-46, règle 63)."
            )
        ),
    )
    # Situation actuelle et pays de recherche du profil CVthèque (KAN-46, règle 60). Les
    # souhaits ci-dessus restent vides pour une spontanée importée du site (règle 59).
    poste_actuel = models.CharField(_("poste actuel"), max_length=150, blank=True)
    fonction_actuelle = models.CharField(
        _("fonction actuelle"), max_length=30, choices=Fonction.choices, blank=True
    )
    fonction_actuelle_brute = models.CharField(
        _("fonction actuelle (libellé du site)"),
        max_length=150,
        blank=True,
        help_text=_(
            "Libellé du site quand il ne correspond à aucune fonction (famille de métiers)."
        ),
    )
    secteur_actuel = models.CharField(_("secteur actuel"), max_length=150, blank=True)
    pays_recherche = models.CharField(_("pays de recherche d'emploi"), max_length=100, blank=True)
    experience_declaree = models.CharField(
        _("tranche d'expérience déclarée"), max_length=10, blank=True
    )
    niveau_declare = models.CharField(_("niveau d'études déclaré"), max_length=30, blank=True)

    class Meta:
        verbose_name = _("souhaits d'une candidature spontanée")
        verbose_name_plural = _("souhaits des candidatures spontanées")
        indexes = [
            models.Index(fields=["fonction_souhaitee"], name="spontanee_fonction_idx"),
            models.Index(fields=["secteur_souhaite"], name="spontanee_secteur_idx"),
            models.Index(fields=["lieu_souhaite"], name="spontanee_lieu_idx"),
            models.Index(fields=["fonction_actuelle"], name="spontanee_fonction_act_idx"),
            models.Index(fields=["secteur_actuel"], name="spontanee_secteur_act_idx"),
            models.Index(fields=["pays_recherche"], name="spontanee_pays_idx"),
        ]

    def __str__(self) -> str:
        return f"Souhaits — Candidature #{self.candidature_id}"

    def save(self, *args, **kwargs):
        if self.candidature.type != Candidature.Type.SPONTANEE:
            raise ValueError("Les souhaits ne concernent que les candidatures spontanées.")
        super().save(*args, **kwargs)


class PieceQuerySet(models.QuerySet):
    def courantes(self):
        """Pièces courantes (KAN-46, règle 49) : ni remplacées ni absentes du site."""
        return self.filter(remplacee_le__isnull=True, absente_du_site_le__isnull=True)


class Piece(SourceRefMixin, TimeStampedModel):
    """Pièce jointe. Le fichier reste dans Spaces : seule la référence est stockée.

    ``nom_fichier`` est un nom **générique** (« Dossier de candidature.pdf », « CV.pdf ») : le
    nom du fichier sur le site peut contenir la CIN, il n'est ni conservé ni affiché (KAN-46,
    règles 47 et 48).
    """

    class Type(models.TextChoices):
        CV = "cv", _("CV")
        DIPLOME = "diplome", _("Diplôme")
        ATTESTATION_TRAVAIL = "attestation_travail", _("Attestation de travail")
        LETTRE = "lettre", _("Lettre de motivation")
        # Champ « Documents » unique d'une candidature du site : PDF combiné (CV, diplôme,
        # attestations…), découpé par l'IA en segments (KAN-41, règle 1 bis).
        DOSSIER = "dossier", _("Dossier combiné (plusieurs documents)")
        AUTRE = "autre", _("Autre")

    #: Types pouvant être exigés (KAN-42, règle 14) : « autre » ne remplace jamais une pièce.
    TYPES_OBLIGATOIRES = ("cv", "diplome", "attestation_travail", "lettre")

    candidature = models.ForeignKey(
        Candidature, verbose_name=_("candidature"), on_delete=models.CASCADE, related_name="pieces"
    )
    type = models.CharField(_("type"), max_length=30, choices=Type.choices)
    nom_fichier = models.CharField(_("nom du fichier"), max_length=255)
    storage_key = models.CharField(
        _("référence du fichier"), max_length=500, help_text=_("Clé Spaces (ou fixture://…).")
    )
    content_type = models.CharField(_("type MIME"), max_length=100, blank=True)
    taille = models.PositiveIntegerField(_("taille (octets)"), null=True, blank=True)
    sha256 = models.CharField(_("empreinte SHA-256"), max_length=64, blank=True, db_index=True)
    recue_le = models.DateTimeField(_("reçue le"), null=True, blank=True)
    # KAN-46, règles 48, 49 et 67 : une pièce remplacée ou absente du site n'est plus courante
    # (jamais supprimée : ses extractions et analyses restent consultables).
    remplacee_le = models.DateTimeField(
        _("remplacée sur le site le"),
        null=True,
        blank=True,
        help_text=_("Version remplacée par une nouvelle version sur le site (CV)."),
    )
    absente_du_site_le = models.DateTimeField(_("absente du site le"), null=True, blank=True)

    objects = PieceQuerySet.as_manager()

    class Meta:
        verbose_name = _("pièce")
        verbose_name_plural = _("pièces")
        ordering = ["candidature", "type"]
        constraints = [SourceRefMixin.unique_source_constraint("uniq_piece_source")]

    def __str__(self) -> str:
        return f"{self.get_type_display()} — {self.nom_fichier}"

    @property
    def est_courante(self) -> bool:
        return self.remplacee_le is None and self.absente_du_site_le is None


class ReferentielSite(models.Model):
    """Valeur d'un référentiel du site (KAN-46, règle 18), relu en entier à chaque
    synchronisation. Une valeur disparue est désactivée, jamais supprimée."""

    class Type(models.TextChoices):
        SECTEUR = "secteur", _("Secteur")
        FONCTION = "fonction", _("Fonction")
        TYPE_DIPLOME = "type_diplome", _("Type de diplôme")
        DOMAINE_EDUCATION = "domaine_education", _("Domaine d'éducation")

    type = models.CharField(_("type"), max_length=20, choices=Type.choices)
    id_site = models.BigIntegerField(_("id sur le site"))
    libelle = models.CharField(_("libellé"), max_length=255)
    actif = models.BooleanField(_("présent sur le site"), default=True)
    source_synced_at = models.DateTimeField(_("synchronisé le"), null=True, blank=True)

    class Meta:
        verbose_name = _("valeur de référentiel du site")
        verbose_name_plural = _("référentiels du site")
        ordering = ["type", "libelle"]
        constraints = [
            models.UniqueConstraint(fields=["type", "id_site"], name="uniq_referentiel_site")
        ]

    def __str__(self) -> str:
        return f"{self.get_type_display()} #{self.id_site} — {self.libelle}"


class PublicationPoste(SourceRefMixin, TimeStampedModel):
    """Publication d'un poste sur le site (KAN-46, règle 28) : titre et date seulement, jamais
    le contenu ni le fichier joint (listes nominatives possibles)."""

    class Nature(models.TextChoices):
        RESULTATS = "resultats", _("Résultats")
        ACTUALITE = "actualite", _("Actualité")

    poste = models.ForeignKey(
        PosteConcours,
        verbose_name=_("poste de concours"),
        on_delete=models.CASCADE,
        related_name="publications",
    )
    nature = models.CharField(_("nature"), max_length=20, choices=Nature.choices)
    titre = models.CharField(_("titre"), max_length=255)
    date_publication = models.DateTimeField(_("date de publication"), null=True, blank=True)
    retiree_du_site_le = models.DateTimeField(
        _("retirée du site le"),
        null=True,
        blank=True,
        help_text=_("Dépubliée ou supprimée sur le site : conservée, plus affichée."),
    )

    class Meta:
        verbose_name = _("publication d'un poste")
        verbose_name_plural = _("publications des postes")
        ordering = ["poste", "-date_publication", "id"]
        constraints = [SourceRefMixin.unique_source_constraint("uniq_publicationposte_source")]

    def __str__(self) -> str:
        return self.titre


class IdentifiantHerite(models.Model):
    """Correspondance des identifiants réécrits par la migration KAN-46 (règle 4).

    Écrite par la migration seule ; sert à l'annuler à l'identique. Aucune donnée personnelle :
    uniquement des identifiants techniques de la fixture.
    """

    modele = models.CharField(pgettext_lazy("modèle de données", "modèle"), max_length=50)
    objet_id = models.BigIntegerField(_("identifiant de l'objet"))
    ancien = models.CharField(_("ancien identifiant"), max_length=100)
    nouveau = models.CharField(_("nouvel identifiant"), max_length=100)

    class Meta:
        verbose_name = _("identifiant hérité")
        verbose_name_plural = _("identifiants hérités")
        constraints = [
            models.UniqueConstraint(fields=["modele", "objet_id"], name="uniq_identifiant_herite")
        ]

    def __str__(self) -> str:
        return f"{self.modele} #{self.objet_id} : {self.ancien} → {self.nouveau}"
