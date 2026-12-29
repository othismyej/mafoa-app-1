from django.conf import settings
from django.db import models
from django.db.models import Q
from django.utils import timezone

from apps.recruitment.models import Candidature, Concours, OffreEmploi, Piece, PosteConcours


class Verdict(models.TextChoices):
    ELIGIBLE = "eligible", "Éligible"
    NON_ELIGIBLE = "non_eligible", "Non éligible"
    A_VERIFIER = "a_verifier", "À vérifier"


#: Sources attendues d'un critère (KAN-47, règles 6 et 11) : liste **fermée**. L'identité, les
#: contacts, la photo et les champs ``sexe`` / ``region`` ne sont jamais une source possible.
class SourceAttendue(models.TextChoices):
    CV = "cv", "CV"
    DIPLOME = "diplome", "Diplôme"
    ATTESTATION = "attestation", "Attestation de travail"
    DONNEES_DECLAREES = "donnees_declarees", "Données déclarées"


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
        MODELE = "modele", "Modèle du concours"
        BROUILLON = "brouillon", "Brouillon"
        ACTIVE = "active", "Active"
        ARCHIVEE = "archivee", "Archivée"

    nom = models.CharField("nom", max_length=255)
    concours = models.ForeignKey(
        Concours, null=True, blank=True, on_delete=models.CASCADE, related_name="grilles"
    )
    poste_concours = models.ForeignKey(
        PosteConcours, null=True, blank=True, on_delete=models.CASCADE, related_name="grilles"
    )
    offre = models.ForeignKey(
        OffreEmploi, null=True, blank=True, on_delete=models.CASCADE, related_name="grilles"
    )
    version = models.PositiveIntegerField("version", default=1)
    statut = models.CharField(
        "statut", max_length=20, choices=Statut.choices, default=Statut.BROUILLON
    )
    # Contrôle de concurrence (règle 21) : incrémentée à chaque écriture.
    revision = models.PositiveIntegerField("révision", default=1)
    modele_source = models.ForeignKey(
        "self",
        verbose_name="modèle copié",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="copies",
    )
    version_modele = models.PositiveIntegerField("version du modèle copiée", null=True, blank=True)
    figee_le = models.DateTimeField(
        "figée le",
        null=True,
        blank=True,
        help_text="Renseigné à la création du premier score qui référence cette version.",
    )
    cree_par = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="créée par",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    activee_par = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name="activée par",
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
    )
    activee_le = models.DateTimeField("activée le", null=True, blank=True)
    created_at = models.DateTimeField("créée le", auto_now_add=True)
    modifiee_le = models.DateTimeField("modifiée le", auto_now=True)

    class Meta:
        verbose_name = "grille d'évaluation"
        verbose_name_plural = "grilles d'évaluation"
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
        GrilleEvaluation, verbose_name="grille", on_delete=models.CASCADE, related_name="criteres"
    )
    # Identifiant technique stable (« k1 », « k2 »…), conservé lors d'une copie (règle 6).
    code = models.CharField("code", max_length=10)
    libelle = models.CharField("libellé", max_length=255)
    description = models.TextField("description", blank=True)
    ponderation = models.DecimalField("pondération", max_digits=5, decimal_places=2, default=1)
    bareme_max = models.DecimalField("note maximale", max_digits=5, decimal_places=2, default=20)
    echelle = models.JSONField(
        "échelle",
        default=echelle_par_defaut,
        help_text="Liste ordonnée {niveau, libelle, descripteur} (2 à 6 niveaux).",
    )
    sources_attendues = models.JSONField(
        "sources attendues",
        default=list,
        help_text="Codes parmi cv, diplome, attestation, donnees_declarees.",
    )
    consignes_ia = models.TextField("consignes pour l'IA", blank=True)
    ordre = models.PositiveIntegerField("ordre", default=0)

    class Meta:
        verbose_name = "critère"
        verbose_name_plural = "critères"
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
    resultat = models.CharField("résultat", max_length=20, choices=Verdict.choices)
    details = models.JSONField(
        "détail par critère",
        default=list,
        help_text="Liste de {critere, verdict, raison, attendu, constate}.",
    )
    justification = models.TextField("justification", blank=True)
    sources = models.JSONField("sources", default=list, blank=True)
    moteur_version = models.CharField("version du moteur", max_length=20)
    created_at = models.DateTimeField("date", auto_now_add=True)

    class Meta:
        verbose_name = "vérification d'éligibilité"
        verbose_name_plural = "vérifications d'éligibilité"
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
        IA = "ia", "Proposition IA"
        HUMAIN = "humain", "Saisie humaine"

    class Statut(models.TextChoices):
        EN_ATTENTE = "en_attente", "En attente"
        EN_COURS = "en_cours", "En cours"
        TERMINEE = "terminee", "Terminée"
        ECHEC = "echec", "Échec"
        #: Sortie écartée par le contrôle de conformité (règle 33) : aucune note n'est utilisée.
        ECARTEE = "ecartee", "Écartée (contrôle de conformité)"

    #: Statuts d'une notation active (au plus une par candidature, règle 25).
    STATUTS_ACTIFS = (Statut.EN_ATTENTE, Statut.EN_COURS)

    candidature = models.ForeignKey(Candidature, on_delete=models.CASCADE, related_name="scores")
    grille = models.ForeignKey(GrilleEvaluation, on_delete=models.PROTECT, related_name="scores")
    statut = models.CharField(
        "statut", max_length=20, choices=Statut.choices, default=Statut.EN_ATTENTE
    )
    #: Code du motif d'échec (``apps.evaluation.notation.MOTIFS``) ; jamais de contenu du dossier.
    motif_echec = models.CharField("motif d'échec", max_length=60, blank=True)
    #: En attente de la lecture des pièces par l'IA (KAN-41) avant de s'exécuter (règle 27).
    attente_lecture = models.BooleanField("en attente de la lecture du dossier", default=False)
    #: Note IA sur 100 (une décimale) : calculée par le code à partir des niveaux proposés.
    note_globale = models.DecimalField(
        "note IA (/100)", max_digits=6, decimal_places=2, null=True, blank=True
    )
    couverture = models.PositiveSmallIntegerField("couverture IA (%)", null=True, blank=True)
    #: Valeurs dérivées (règle 39) : recalculées à chaque correction humaine.
    note_retenue = models.DecimalField(
        "note retenue (/100)", max_digits=6, decimal_places=2, null=True, blank=True
    )
    couverture_retenue = models.PositiveSmallIntegerField(
        "couverture retenue (%)", null=True, blank=True
    )
    nb_corrections = models.PositiveIntegerField("notes corrigées", default=0)
    nb_extraits_ecartes = models.PositiveSmallIntegerField(
        "extraits écartés faute de source vérifiable", default=0
    )
    mentions = models.JSONField("mentions", default=list, blank=True)
    empreinte_dossier = models.CharField("empreinte du dossier", max_length=64, blank=True)
    documents = models.JSONField(
        "documents utilisés",
        default=list,
        blank=True,
        help_text="Pièces, extractions et pages envoyées (références neutres D1, D2…, DD).",
    )
    origine = models.CharField("origine", max_length=10, choices=Origine.choices)
    appel_ia = models.ForeignKey(
        "ai.AppelIA",
        verbose_name="appel IA",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    modele = models.CharField("modèle IA", max_length=100, blank=True)
    prompt_version = models.CharField("version du prompt", max_length=20, blank=True)
    #: Version des lexiques de retrait et de contrôle de sortie (KAN-43) en vigueur.
    lexiques_version = models.CharField("version des lexiques", max_length=20, blank=True)
    #: Version du contrôle de conformité des critères rejoué au lancement (règle 12).
    conformite_version = models.CharField(
        "version du contrôle de conformité", max_length=20, blank=True
    )
    calcul_version = models.CharField("version du calcul", max_length=20, blank=True)
    #: Lancé par (règle 50) : l'utilisateur au nom duquel la notation s'exécute.
    auteur = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    lot_id = models.UUIDField("lot", null=True, blank=True, editable=False, db_index=True)
    created_at = models.DateTimeField("date", auto_now_add=True)
    demarree_le = models.DateTimeField("démarrée le", null=True, blank=True)
    terminee_le = models.DateTimeField("terminée le", null=True, blank=True)

    objects = ScoreQuerySet.as_manager()

    class Meta:
        verbose_name = "score"
        verbose_name_plural = "scores"
        ordering = ["-created_at", "-id"]
        constraints = [
            # Une seule notation active par candidature, garanti en base (règle 25, CA35).
            models.UniqueConstraint(
                fields=["candidature"],
                condition=Q(statut__in=["en_attente", "en_cours"]),
                name="score_une_active_par_candidature",
                violation_error_message="Une notation est déjà en cours pour cette candidature.",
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

    EVALUE = "evalue", "Évalué"
    NON_EVALUABLE = "non_evaluable", "Non évaluable"
    A_VERIFIER = "a_verifier", "À vérifier"
    #: Notation manuelle (règle 34) : aucune proposition, note à saisir par une correction.
    NON_EVALUE = "non_evalue", "Non évalué"


class ScoreCritere(models.Model):
    score = models.ForeignKey(Score, on_delete=models.CASCADE, related_name="notes")
    critere = models.ForeignKey(Critere, on_delete=models.PROTECT, related_name="+")
    #: Proposition IA : état, raison, niveau de l'échelle et note calculée (``note``).
    etat_ia = models.CharField(
        "état (IA)", max_length=20, choices=EtatNote.choices, default=EtatNote.A_VERIFIER
    )
    raison = models.CharField("raison", max_length=200, blank=True)
    niveau_ia = models.PositiveSmallIntegerField("niveau proposé", null=True, blank=True)
    note = models.DecimalField("note IA", max_digits=5, decimal_places=2, null=True, blank=True)
    justification = models.TextField("justification", blank=True)
    #: Citations vérifiées : {citation, document, piece_id, pages, source}.
    extraits = models.JSONField("extraits cités vérifiés", default=list, blank=True)
    #: Première citation vérifiée (compatibilité).
    extrait = models.TextField("extrait cité du dossier", blank=True)
    piece = models.ForeignKey(
        Piece, null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    mentions = models.JSONField("mentions", default=list, blank=True)
    #: Valeurs retenues (règle 39) : dernière correction humaine, sinon proposition IA.
    note_retenue = models.DecimalField(
        "note retenue", max_digits=5, decimal_places=2, null=True, blank=True
    )
    etat_retenu = models.CharField(
        "état retenu", max_length=20, choices=EtatNote.choices, default=EtatNote.A_VERIFIER
    )

    class Meta:
        verbose_name = "note par critère"
        verbose_name_plural = "notes par critère"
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
        verbose_name="note corrigée",
        on_delete=models.PROTECT,
        related_name="corrections",
    )
    auteur = models.ForeignKey(
        settings.AUTH_USER_MODEL, verbose_name="auteur", on_delete=models.PROTECT, related_name="+"
    )
    note_avant = models.DecimalField(
        "note avant", max_digits=5, decimal_places=2, null=True, blank=True
    )
    etat_avant = models.CharField("état avant", max_length=20, choices=EtatNote.choices)
    note_apres = models.DecimalField(
        "note après", max_digits=5, decimal_places=2, null=True, blank=True
    )
    etat_apres = models.CharField("état après", max_length=20, choices=EtatNote.choices)
    motif = models.TextField("motif")
    created_at = models.DateTimeField("date", auto_now_add=True)

    objects = CorrectionNoteQuerySet.as_manager()

    class Meta:
        verbose_name = "correction de note"
        verbose_name_plural = "corrections de notes"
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
        PIECE_MANQUANTE = "piece_manquante", "Pièce manquante"
        DOUBLON_CANDIDAT = "doublon_candidat", "Doublon de candidat"
        DOUBLON_PIECE = "doublon_piece", "Pièce en double"
        INCOHERENCE_DATES = "incoherence_dates", "Incohérence de dates"
        INCOHERENCE_NOM = "incoherence_nom", "Incohérence de nom"
        EMPREINTE_DIFFERENTE = "empreinte_differente", "Empreinte de pièce différente"
        # KAN-42, Q1.
        PLUSIEURS_POSTES_CONCOURS = (
            "plusieurs_postes_concours",
            "Plusieurs candidatures dans un même concours",
        )
        ECART_DECLARATION = "ecart_declaration", "Écart entre déclaration et pièce"
        # KAN-42 × KAN-41 : lecture automatique non aboutie (format, taille, pages non lues).
        PIECE_NON_LUE = "piece_non_lue", "Pièce non lue automatiquement"
        # KAN-46, règle 46 : dossier modifié sur le site (superutilisateur) après son dépôt.
        DOSSIER_MODIFIE_SOURCE = (
            "dossier_modifie_source",
            "Dossier modifié sur le site après son dépôt",
        )
        # KAN-27 : pièce présente sur le site, mais sa clé de stockage est refusée à la lecture
        # (préfixe hors liste blanche, caractère refusé…) : non importée, à vérifier.
        PIECE_EMPLACEMENT_NON_AUTORISE = (
            "piece_emplacement_non_autorise",
            "Pièce présente mais illisible (emplacement non autorisé)",
        )
        AUTRE = "autre", "Autre"

    class Gravite(models.TextChoices):
        INFO = "info", "Information"
        MOYENNE = "moyenne", "Moyenne"
        HAUTE = "haute", "Haute"

    class Issue(models.TextChoices):
        """Issue d'une résolution humaine (KAN-42, règle 25)."""

        CONFIRMEE = "confirmee", "Vérifiée : anomalie confirmée et traitée"
        FAUX_POSITIF = "faux_positif", "Vérifiée : pas une anomalie"
        CAUSE_DISPARUE = "cause_disparue", "Cause disparue, confirmée"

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
        help_text="Pour un doublon : l'autre candidature concernée.",
    )
    type = models.CharField("type", max_length=30, choices=Type.choices)
    gravite = models.CharField("gravité", max_length=10, choices=Gravite.choices)
    description = models.TextField("description")
    resolue = models.BooleanField("résolue", default=False)
    resolue_par = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    resolue_le = models.DateTimeField("résolue le", null=True, blank=True)
    created_at = models.DateTimeField("détectée le", auto_now_add=True)
    # Détection automatique (KAN-42, règles 3, 17 et 20) : vides pour les anomalies antérieures
    # ou créées par un autre contrôle (KAN-12), que le détecteur ne touche jamais.
    code = models.CharField("code", max_length=40, blank=True)
    cle = models.CharField(
        "clé d'idempotence",
        max_length=200,
        blank=True,
        help_text="Clé stable et non nominative du constat (une anomalie par clé et candidature).",
    )
    details = models.JSONField("détails", default=dict, blank=True)
    detecteur_version = models.CharField("version du détecteur", max_length=20, blank=True)
    cause_disparue_le = models.DateTimeField(
        "cause disparue le",
        null=True,
        blank=True,
        help_text="Cause non constatée lors d'une détection : à confirmer par un humain.",
    )
    issue_resolution = models.CharField(
        "issue de la résolution", max_length=20, choices=Issue.choices, blank=True
    )
    motif_resolution = models.TextField("motif de la résolution", blank=True)

    class Meta:
        verbose_name = "anomalie"
        verbose_name_plural = "anomalies"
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
        verbose_name="auteur",
        on_delete=models.PROTECT,
        related_name="decisions",
    )
    decision = models.CharField("décision", max_length=20, choices=Candidature.Statut.choices)
    motif = models.TextField("motif")
    # Identifiant du lot (KAN-15) : nul pour une décision prise depuis la fiche.
    lot_id = models.UUIDField("lot", null=True, blank=True, editable=False, db_index=True)
    created_at = models.DateTimeField("date", auto_now_add=True)

    class Meta:
        verbose_name = "décision"
        verbose_name_plural = "décisions"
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
