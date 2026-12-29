from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from apps.recruitment.models import Candidature, Concours, OffreEmploi, Piece, PosteConcours


class Verdict(models.TextChoices):
    ELIGIBLE = "eligible", _("Éligible")
    NON_ELIGIBLE = "non_eligible", _("Non éligible")
    A_VERIFIER = "a_verifier", _("À vérifier")


#: Sources attendues d'un critère (KAN-47, règles 6 et 11) : liste **fermée**. L'identité, les
#: contacts, la photo et les champs ``sexe`` / ``region`` ne sont jamais une source possible.
class SourceAttendue(models.TextChoices):
    CV = "cv", _("CV")
    DIPLOME = "diplome", _("Diplôme")
    ATTESTATION = "attestation", _("Attestation de travail")
    DONNEES_DECLAREES = "donnees_declarees", _("Données déclarées")


#: Échelle par défaut d'un critère (KAN-47, règle 7) : 0..4, descripteurs génériques modifiables.
ECHELLE_PAR_DEFAUT = (
    ("Aucun élément probant", "Le dossier ne contient aucun élément sur ce critère."),
    ("Insuffisant", "Les éléments du dossier répondent faiblement au critère."),
    ("Partiel", "Les éléments du dossier répondent en partie au critère."),
    ("Satisfaisant", "Les éléments du dossier répondent au critère."),
    ("Excellent", "Les éléments du dossier dépassent nettement les attentes du critère."),
)


def echelle_par_defaut() -> list[dict]:
    return [
        {"niveau": k, "libelle": libelle, "descripteur": descripteur}
        for k, (libelle, descripteur) in enumerate(ECHELLE_PAR_DEFAUT)
    ]


class GrilleEvaluation(models.Model):
    """Grille de notation d'un concours (KAN-47, règle 5).

    - **modèle du concours** (statut ``modele``) : rattaché au concours, sans poste ; au plus un
      par concours ; jamais utilisé pour noter ;
    - **grille d'un poste** : versions successives (``brouillon`` → ``active`` → ``archivee``)
      rattachées au poste et à son concours ; au plus une active et un brouillon par poste.

    Toute écriture passe par ``apps.evaluation.grilles`` (l'admin Django est en lecture seule).
    Le champ ``offre`` n'est jamais rempli (Q7, contrainte en base).
    """

    class Statut(models.TextChoices):
        MODELE = "modele", _("Modèle du concours")
        BROUILLON = "brouillon", _("Brouillon")
        ACTIVE = "active", _("Active")
        ARCHIVEE = "archivee", _("Archivée")

    nom = models.CharField(_("nom"), max_length=255)
    concours = models.ForeignKey(
        Concours, null=True, blank=True, on_delete=models.CASCADE, related_name="grilles"
    )
    poste_concours = models.ForeignKey(
        PosteConcours, null=True, blank=True, on_delete=models.CASCADE, related_name="grilles"
    )
    offre = models.ForeignKey(
        OffreEmploi, null=True, blank=True, on_delete=models.CASCADE, related_name="grilles"
    )
    version = models.PositiveIntegerField(_("version"), default=1)
    statut = models.CharField(
        _("statut"), max_length=20, choices=Statut.choices, default=Statut.BROUILLON
    )
    # Contrôle de concurrence (règle 21) : incrémentée à chaque écriture.
    revision = models.PositiveIntegerField(_("révision"), default=1)
    modele_source = models.ForeignKey(
        "self",
        verbose_name=_("modèle copié"),
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="copies",
    )
    version_modele = models.PositiveIntegerField(
        _("version du modèle copiée"), null=True, blank=True
    )
    figee_le = models.DateTimeField(
        _("figée le"),
        null=True,
        blank=True,
        help_text=_("Renseigné à la création du premier score qui référence cette version."),
    )
    cree_par = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("créée par"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    activee_par = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("activée par"),
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    activee_le = models.DateTimeField(_("activée le"), null=True, blank=True)
    created_at = models.DateTimeField(_("créée le"), auto_now_add=True)
    modifiee_le = models.DateTimeField(_("modifiée le"), auto_now=True)

    class Meta:
        verbose_name = _("grille d'évaluation")
        verbose_name_plural = _("grilles d'évaluation")
        ordering = ["nom", "-version"]
        constraints = [
            # Modèle ⇔ concours renseigné et poste vide (règle 50).
            models.CheckConstraint(
                condition=(
                    Q(statut="modele", concours__isnull=False, poste_concours__isnull=True)
                    | (~Q(statut="modele") & Q(poste_concours__isnull=False))
                ),
                name="grille_modele_ou_poste",
            ),
            models.CheckConstraint(condition=Q(offre__isnull=True), name="grille_sans_offre"),
            models.CheckConstraint(
                condition=Q(statut__in=["modele", "brouillon", "active", "archivee"]),
                name="grille_statut_valide",
            ),
            models.UniqueConstraint(
                fields=["concours"], condition=Q(statut="modele"), name="uniq_grille_modele"
            ),
            models.UniqueConstraint(
                fields=["poste_concours"],
                condition=Q(statut="active"),
                name="uniq_grille_poste_active",
            ),
            models.UniqueConstraint(
                fields=["poste_concours"],
                condition=Q(statut="brouillon"),
                name="uniq_grille_poste_brouillon",
            ),
            models.UniqueConstraint(
                fields=["poste_concours", "version"],
                condition=Q(poste_concours__isnull=False),
                name="uniq_grille_poste_version",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.nom} (v{self.version})"

    @property
    def est_modele(self) -> bool:
        return self.statut == self.Statut.MODELE

    @property
    def est_figee(self) -> bool:
        """Version figée (règle 19) : un score la référence. Un modèle n'est jamais figé."""
        return not self.est_modele and self.figee_le is not None


class Critere(models.Model):
    grille = models.ForeignKey(
        GrilleEvaluation,
        verbose_name=_("grille"),
        on_delete=models.CASCADE,
        related_name="criteres",
    )
    # Identifiant technique stable (« k1 », « k2 »…), conservé lors d'une copie (règle 6).
    code = models.CharField(_("code"), max_length=10)
    libelle = models.CharField(_("libellé"), max_length=255)
    description = models.TextField(_("description"), blank=True)
    ponderation = models.DecimalField(_("pondération"), max_digits=5, decimal_places=2, default=1)
    bareme_max = models.DecimalField(_("note maximale"), max_digits=5, decimal_places=2, default=20)
    echelle = models.JSONField(
        _("échelle"),
        default=echelle_par_defaut,
        help_text=_("Liste ordonnée {niveau, libelle, descripteur} (2 à 6 niveaux)."),
    )
    sources_attendues = models.JSONField(
        _("sources attendues"),
        default=list,
        help_text=_("Codes parmi cv, diplome, attestation, donnees_declarees."),
    )
    consignes_ia = models.TextField(_("consignes pour l'IA"), blank=True)
    ordre = models.PositiveIntegerField(_("ordre"), default=0)

    class Meta:
        verbose_name = _("critère")
        verbose_name_plural = _("critères")
        ordering = ["grille", "ordre", "id"]
        constraints = [
            models.CheckConstraint(condition=Q(ponderation__gt=0), name="critere_ponderation_pos"),
            models.CheckConstraint(condition=Q(bareme_max__gt=0), name="critere_bareme_pos"),
            models.UniqueConstraint(fields=["grille", "code"], name="uniq_critere_grille_code"),
        ]

    def __str__(self) -> str:
        return self.libelle

    @property
    def niveau_max(self) -> int:
        return max(len(self.echelle or []) - 1, 0)

    def sources_affichees(self) -> list[str]:
        libelles = dict(SourceAttendue.choices)
        return [str(libelles.get(s, s)) for s in (self.sources_attendues or [])]


class VerificationEligibilite(models.Model):
    """Résultat du moteur d'éligibilité (déterministe), avec le détail critère par critère."""

    candidature = models.ForeignKey(
        Candidature, on_delete=models.CASCADE, related_name="verifications_eligibilite"
    )
    resultat = models.CharField(_("résultat"), max_length=20, choices=Verdict.choices)
    details = models.JSONField(
        _("détail par critère"),
        default=list,
        help_text=_("Liste de {critere, verdict, raison, attendu, constate}."),
    )
    justification = models.TextField(_("justification"), blank=True)
    sources = models.JSONField(_("sources"), default=list, blank=True)
    moteur_version = models.CharField(_("version du moteur"), max_length=20)
    created_at = models.DateTimeField(_("date"), auto_now_add=True)

    class Meta:
        verbose_name = _("vérification d'éligibilité")
        verbose_name_plural = _("vérifications d'éligibilité")
        ordering = ["-created_at"]
        indexes = [
            # Dernière vérification d'une candidature (listes et fiches concours).
            models.Index(
                fields=["candidature", "-created_at", "-id"], name="verif_cand_dernier_idx"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.candidature} : {self.get_resultat_display()}"


class ScoreQuerySet(models.QuerySet):
    def bulk_create(self, objs, *args, **kwargs):
        """Défense en profondeur (KAN-47, règle 19) : une insertion groupée fige aussi les
        versions de grille référencées (``figee_le`` renseigné explicitement)."""
        objs = list(objs)
        created = super().bulk_create(objs, *args, **kwargs)
        grilles = {o.grille_id for o in objs if o.grille_id}
        if grilles:
            GrilleEvaluation.objects.filter(pk__in=grilles, figee_le__isnull=True).update(
                figee_le=timezone.now()
            )
        return created


class Score(models.Model):
    """Notation d'une candidature sur la version de grille active de son poste (KAN-47, lot 2).

    Aide à la décision seulement : ne crée jamais de ``Decision`` et ne modifie jamais le statut
    de la candidature. En ajout seul : une relance crée une nouvelle notation (historique) ;
    seule la notation en cours d'exécution est complétée. Une notation close n'est jamais
    modifiée, sauf ses valeurs dérivées « retenues » recalculées à chaque correction humaine.
    Toute écriture passe par ``apps.evaluation.notation`` (admin en lecture seule).
    """

    class Origine(models.TextChoices):
        IA = "ia", _("Proposition IA")
        HUMAIN = "humain", _("Saisie humaine")

    class Statut(models.TextChoices):
        EN_ATTENTE = "en_attente", _("En attente")
        EN_COURS = "en_cours", _("En cours")
        TERMINEE = "terminee", _("Terminée")
        ECHEC = "echec", _("Échec")
        #: Sortie écartée par le contrôle de conformité (règle 33) : aucune note n'est utilisée.
        ECARTEE = "ecartee", _("Écartée (contrôle de conformité)")

    #: Statuts d'une notation active (au plus une par candidature, règle 25).
    STATUTS_ACTIFS = (Statut.EN_ATTENTE, Statut.EN_COURS)

    candidature = models.ForeignKey(Candidature, on_delete=models.CASCADE, related_name="scores")
    grille = models.ForeignKey(GrilleEvaluation, on_delete=models.PROTECT, related_name="scores")
    statut = models.CharField(
        _("statut"), max_length=20, choices=Statut.choices, default=Statut.EN_ATTENTE
    )
    #: Code du motif d'échec (``apps.evaluation.notation.MOTIFS``) ; jamais de contenu du dossier.
    motif_echec = models.CharField(_("motif d'échec"), max_length=60, blank=True)
    #: En attente de la lecture des pièces par l'IA (KAN-41) avant de s'exécuter (règle 27).
    attente_lecture = models.BooleanField(_("en attente de la lecture du dossier"), default=False)
    #: Note IA sur 100 (une décimale) : calculée par le code à partir des niveaux proposés.
    note_globale = models.DecimalField(
        _("note IA (/100)"), max_digits=6, decimal_places=2, null=True, blank=True
    )
    couverture = models.PositiveSmallIntegerField(_("couverture IA (%)"), null=True, blank=True)
    #: Valeurs dérivées (règle 39) : recalculées à chaque correction humaine.
    note_retenue = models.DecimalField(
        _("note retenue (/100)"), max_digits=6, decimal_places=2, null=True, blank=True
    )
    couverture_retenue = models.PositiveSmallIntegerField(
        _("couverture retenue (%)"), null=True, blank=True
    )
    nb_corrections = models.PositiveIntegerField(_("notes corrigées"), default=0)
    nb_extraits_ecartes = models.PositiveSmallIntegerField(
        _("extraits écartés faute de source vérifiable"), default=0
    )
    mentions = models.JSONField(_("mentions"), default=list, blank=True)
    empreinte_dossier = models.CharField(_("empreinte du dossier"), max_length=64, blank=True)
    documents = models.JSONField(
        _("documents utilisés"),
        default=list,
        blank=True,
        help_text=_("Pièces, extractions et pages envoyées (références neutres D1, D2…, DD)."),
    )
    origine = models.CharField(_("origine"), max_length=10, choices=Origine.choices)
    appel_ia = models.ForeignKey(
        "ai.AppelIA",
        verbose_name=_("appel IA"),
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    modele = models.CharField(_("modèle IA"), max_length=100, blank=True)
    prompt_version = models.CharField(_("version du prompt"), max_length=20, blank=True)
    #: Version des lexiques de retrait et de contrôle de sortie (KAN-43) en vigueur.
    lexiques_version = models.CharField(_("version des lexiques"), max_length=20, blank=True)
    #: Version du contrôle de conformité des critères rejoué au lancement (règle 12).
    conformite_version = models.CharField(
        _("version du contrôle de conformité"), max_length=20, blank=True
    )
    calcul_version = models.CharField(_("version du calcul"), max_length=20, blank=True)
    #: Lancé par (règle 50) : l'utilisateur au nom duquel la notation s'exécute.
    auteur = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    lot_id = models.UUIDField(_("lot"), null=True, blank=True, editable=False, db_index=True)
    created_at = models.DateTimeField(_("date"), auto_now_add=True)
    demarree_le = models.DateTimeField(_("démarrée le"), null=True, blank=True)
    terminee_le = models.DateTimeField(_("terminée le"), null=True, blank=True)

    objects = ScoreQuerySet.as_manager()

    class Meta:
        verbose_name = _("score")
        verbose_name_plural = _("scores")
        ordering = ["-created_at", "-id"]
        constraints = [
            # Une seule notation active par candidature, garanti en base (règle 25, CA35).
            models.UniqueConstraint(
                fields=["candidature"],
                condition=Q(statut__in=["en_attente", "en_cours"]),
                name="score_une_active_par_candidature",
                violation_error_message=_("Une notation est déjà en cours pour cette candidature."),
            ),
            models.CheckConstraint(
                condition=Q(statut__in=["en_attente", "en_cours", "terminee", "echec", "ecartee"]),
                name="score_statut_valide",
            ),
            models.CheckConstraint(
                condition=(
                    Q(note_globale__isnull=True) | Q(note_globale__gte=0, note_globale__lte=100)
                )
                & (Q(note_retenue__isnull=True) | Q(note_retenue__gte=0, note_retenue__lte=100)),
                name="score_notes_bornees",
            ),
        ]
        indexes = [
            models.Index(
                fields=["candidature", "-created_at", "-id"], name="score_cand_dernier_idx"
            ),
        ]

    def __str__(self) -> str:
        return f"Notation #{self.pk} (Candidature #{self.candidature_id})"

    def save(self, *args, **kwargs):
        creation = self._state.adding
        super().save(*args, **kwargs)
        if creation:
            # KAN-47, règle 19 : la version de grille est figée dès qu'un score la référence.
            GrilleEvaluation.objects.filter(pk=self.grille_id, figee_le__isnull=True).update(
                figee_le=timezone.now()
            )

    @property
    def active(self) -> bool:
        return self.statut in self.STATUTS_ACTIFS


class EtatNote(models.TextChoices):
    """État d'une note de critère (règles 30, 34 et 38)."""

    EVALUE = "evalue", _("Évalué")
    NON_EVALUABLE = "non_evaluable", _("Non évaluable")
    A_VERIFIER = "a_verifier", _("À vérifier")
    #: Notation manuelle (règle 34) : aucune proposition, note à saisir par une correction.
    NON_EVALUE = "non_evalue", _("Non évalué")


class ScoreCritere(models.Model):
    score = models.ForeignKey(Score, on_delete=models.CASCADE, related_name="notes")
    critere = models.ForeignKey(Critere, on_delete=models.PROTECT, related_name="+")
    #: Proposition IA : état, raison, niveau de l'échelle et note calculée (``note``).
    etat_ia = models.CharField(
        _("état (IA)"), max_length=20, choices=EtatNote.choices, default=EtatNote.A_VERIFIER
    )
    raison = models.CharField(_("raison"), max_length=200, blank=True)
    niveau_ia = models.PositiveSmallIntegerField(_("niveau proposé"), null=True, blank=True)
    note = models.DecimalField(_("note IA"), max_digits=5, decimal_places=2, null=True, blank=True)
    justification = models.TextField(_("justification"), blank=True)
    #: Citations vérifiées : {citation, document, piece_id, pages, source}.
    extraits = models.JSONField(_("extraits cités vérifiés"), default=list, blank=True)
    #: Première citation vérifiée (compatibilité).
    extrait = models.TextField(_("extrait cité du dossier"), blank=True)
    piece = models.ForeignKey(
        Piece, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    mentions = models.JSONField(_("mentions"), default=list, blank=True)
    #: Valeurs retenues (règle 39) : dernière correction humaine, sinon proposition IA.
    note_retenue = models.DecimalField(
        _("note retenue"), max_digits=5, decimal_places=2, null=True, blank=True
    )
    etat_retenu = models.CharField(
        _("état retenu"), max_length=20, choices=EtatNote.choices, default=EtatNote.A_VERIFIER
    )

    class Meta:
        verbose_name = _("note par critère")
        verbose_name_plural = _("notes par critère")
        constraints = [
            models.UniqueConstraint(fields=["score", "critere"], name="uniq_score_critere"),
        ]

    def __str__(self) -> str:
        return f"{self.critere} : {self.note_retenue}"


class CorrectionNoteQuerySet(models.QuerySet):
    """En ajout seul : modification ou suppression groupée refusée (règle 38)."""

    def update(self, **kwargs):
        raise ValueError("Une correction de note ne se modifie pas.")

    def delete(self):
        raise ValueError("Une correction de note ne se supprime pas.")

    def _purger(self):
        """Purge des données personnelles (KAN-31) seulement, avec la candidature."""
        return super().delete()


class CorrectionNote(models.Model):
    """Correction humaine d'une note de critère (KAN-47, règle 38), en ajout seul : jamais
    modifiée ni supprimée ; une nouvelle correction remplace la précédente pour l'affichage."""

    score_critere = models.ForeignKey(
        ScoreCritere,
        verbose_name=_("note corrigée"),
        on_delete=models.PROTECT,
        related_name="corrections",
    )
    auteur = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("auteur"),
        on_delete=models.PROTECT,
        related_name="+",
    )
    note_avant = models.DecimalField(
        _("note avant"), max_digits=5, decimal_places=2, null=True, blank=True
    )
    etat_avant = models.CharField(_("état avant"), max_length=20, choices=EtatNote.choices)
    note_apres = models.DecimalField(
        _("note après"), max_digits=5, decimal_places=2, null=True, blank=True
    )
    etat_apres = models.CharField(_("état après"), max_length=20, choices=EtatNote.choices)
    motif = models.TextField(_("motif"))
    created_at = models.DateTimeField(_("date"), auto_now_add=True)

    objects = CorrectionNoteQuerySet.as_manager()

    class Meta:
        verbose_name = _("correction de note")
        verbose_name_plural = _("corrections de notes")
        ordering = ["-created_at", "-id"]
        constraints = [
            models.CheckConstraint(
                condition=~Q(motif__regex=r"^\s*$"), name="correction_motif_obligatoire"
            ),
            models.CheckConstraint(
                condition=Q(etat_apres__in=["evalue", "non_evaluable"]),
                name="correction_etat_apres_valide",
            ),
        ]

    def __str__(self) -> str:
        return f"Correction #{self.pk} (note #{self.score_critere_id})"

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValueError(
                "Une correction de note ne se modifie pas : enregistrez-en une nouvelle."
            )
        if not (self.motif or "").strip():
            raise ValueError("Le motif de la correction est obligatoire.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("Une correction de note ne se supprime pas.")


class Anomalie(models.Model):
    class Type(models.TextChoices):
        PIECE_MANQUANTE = "piece_manquante", _("Pièce manquante")
        DOUBLON_CANDIDAT = "doublon_candidat", _("Doublon de candidat")
        DOUBLON_PIECE = "doublon_piece", _("Pièce en double")
        INCOHERENCE_DATES = "incoherence_dates", _("Incohérence de dates")
        INCOHERENCE_NOM = "incoherence_nom", _("Incohérence de nom")
        EMPREINTE_DIFFERENTE = "empreinte_differente", _("Empreinte de pièce différente")
        # KAN-42, Q1.
        PLUSIEURS_POSTES_CONCOURS = (
            "plusieurs_postes_concours",
            _("Plusieurs candidatures dans un même concours"),
        )
        ECART_DECLARATION = "ecart_declaration", _("Écart entre déclaration et pièce")
        # KAN-42 × KAN-41 : lecture automatique non aboutie (format, taille, pages non lues).
        PIECE_NON_LUE = "piece_non_lue", _("Pièce non lue automatiquement")
        # KAN-46, règle 46 : dossier modifié sur le site (superutilisateur) après son dépôt.
        DOSSIER_MODIFIE_SOURCE = (
            "dossier_modifie_source",
            _("Dossier modifié sur le site après son dépôt"),
        )
        # KAN-27 : pièce présente sur le site, mais sa clé de stockage est refusée à la lecture
        # (préfixe hors liste blanche, caractère refusé…) : non importée, à vérifier.
        PIECE_EMPLACEMENT_NON_AUTORISE = (
            "piece_emplacement_non_autorise",
            _("Pièce présente mais illisible (emplacement non autorisé)"),
        )
        AUTRE = "autre", _("Autre")

    class Gravite(models.TextChoices):
        INFO = "info", _("Information")
        MOYENNE = "moyenne", _("Moyenne")
        HAUTE = "haute", _("Haute")

    class Issue(models.TextChoices):
        """Issue d'une résolution humaine (KAN-42, règle 25)."""

        CONFIRMEE = "confirmee", _("Vérifiée : anomalie confirmée et traitée")
        FAUX_POSITIF = "faux_positif", _("Vérifiée : pas une anomalie")
        CAUSE_DISPARUE = "cause_disparue", _("Cause disparue, confirmée")

    candidature = models.ForeignKey(Candidature, on_delete=models.CASCADE, related_name="anomalies")
    piece = models.ForeignKey(
        Piece, null=True, blank=True, on_delete=models.SET_NULL, related_name="anomalies"
    )
    candidature_liee = models.ForeignKey(
        Candidature,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        help_text=_("Pour un doublon : l'autre candidature concernée."),
    )
    type = models.CharField(_("type"), max_length=30, choices=Type.choices)
    gravite = models.CharField(_("gravité"), max_length=10, choices=Gravite.choices)
    description = models.TextField(_("description"))
    resolue = models.BooleanField(_("résolue"), default=False)
    resolue_par = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    resolue_le = models.DateTimeField(_("résolue le"), null=True, blank=True)
    created_at = models.DateTimeField(_("détectée le"), auto_now_add=True)
    # Détection automatique (KAN-42, règles 3, 17 et 20) : vides pour les anomalies antérieures
    # ou créées par un autre contrôle (KAN-12), que le détecteur ne touche jamais.
    code = models.CharField(_("code"), max_length=40, blank=True)
    cle = models.CharField(
        _("clé d'idempotence"),
        max_length=200,
        blank=True,
        help_text=_(
            "Clé stable et non nominative du constat (une anomalie par clé et candidature)."
        ),
    )
    details = models.JSONField(_("détails"), default=dict, blank=True)
    detecteur_version = models.CharField(_("version du détecteur"), max_length=20, blank=True)
    cause_disparue_le = models.DateTimeField(
        _("cause disparue le"),
        null=True,
        blank=True,
        help_text=_("Cause non constatée lors d'une détection : à confirmer par un humain."),
    )
    issue_resolution = models.CharField(
        _("issue de la résolution"), max_length=20, choices=Issue.choices, blank=True
    )
    motif_resolution = models.TextField(_("motif de la résolution"), blank=True)

    class Meta:
        verbose_name = _("anomalie")
        verbose_name_plural = _("anomalies")
        ordering = ["resolue", "-created_at"]
        indexes = [
            models.Index(fields=["candidature", "resolue"], name="anomalie_cand_resolue_idx"),
        ]
        constraints = [
            # KAN-42, règle 17 : jamais deux anomalies de même clé sur une candidature.
            models.UniqueConstraint(
                fields=["candidature", "cle"],
                condition=~Q(cle=""),
                name="uniq_anomalie_candidature_cle",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.get_type_display()} — {self.candidature}"


class Decision(models.Model):
    """Décision sur une candidature. Toujours prise par un humain, motif obligatoire.

    Une décision n'est jamais modifiée : une nouvelle décision remplace la précédente.
    """

    candidature = models.ForeignKey(Candidature, on_delete=models.PROTECT, related_name="decisions")
    auteur = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("auteur"),
        on_delete=models.PROTECT,
        related_name="decisions",
    )
    decision = models.CharField(_("décision"), max_length=20, choices=Candidature.Statut.choices)
    motif = models.TextField(_("motif"))
    # Identifiant du lot (KAN-15) : nul pour une décision prise depuis la fiche.
    lot_id = models.UUIDField(_("lot"), null=True, blank=True, editable=False, db_index=True)
    created_at = models.DateTimeField(_("date"), auto_now_add=True)

    class Meta:
        verbose_name = _("décision")
        verbose_name_plural = _("décisions")
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=~Q(motif__regex=r"^\s*$"), name="decision_motif_obligatoire"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.candidature} : {self.get_decision_display()} ({self.auteur})"

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValueError("Une décision ne se modifie pas : enregistrez une nouvelle décision.")
        if not (self.motif or "").strip():
            raise ValueError("Le motif de la décision est obligatoire.")
        super().save(*args, **kwargs)
