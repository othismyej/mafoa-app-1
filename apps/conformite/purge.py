"""Suppression des données personnelles d'un dossier (KAN-22 / KAN-31).

Point d'entrée unique de suppression, partagé par la purge automatique (durée de conservation)
et par le droit de suppression (à la demande). Il prend le verrou commun avec la
synchronisation (:mod:`apps.conformite.verrous`), verrouille les lignes visées et, pour la
purge, **revalide** chaque candidature sous ce verrou. Ordre imposé par les ``PROTECT`` :

1. notations (``purger_notations`` de KAN-47 : corrections, notes, notations) ;
2. décisions humaines (``PROTECT``) ;
3. traces d'appels IA (entrée pseudonymisée et sortie), analyses d'adéquation, anomalies,
   vérifications d'éligibilité ;
4. extractions (texte extrait et données structurées), pièces (références seulement : les
   fichiers restent dans Spaces, en lecture seule, et ne sont jamais supprimés côté site) ;
5. souhaits d'une spontanée (dont le message libre, KAN-40 règle 11), candidatures ;
6. candidats sans plus aucune candidature (vérifié après verrouillage) ;
7. historique de l'administration Django (libellés nominatifs) et correspondances
   d'identifiants hérités (``IdentifiantHerite``) de ces objets.

Puis : identifiants du site ajoutés à la liste d'exclusion (HMAC seulement), motifs de
résolution des anomalies d'autres dossiers liées à une candidature supprimée masqués, et
entrées du journal d'audit liées au dossier anonymisées (KAN-31) : entrées de l'objet ou citant
ses identifiants internes, rapports de synchronisation citant ses identifiants du site,
recherches dont le terme correspond à l'identité d'un candidat supprimé. Aucun compteur,
aucune trace ne contient de donnée personnelle.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime

from django.conf import settings
from django.contrib.admin.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from ai.models import AppelIA
from apps.adequation.models import AnalyseAdequation
from apps.audit.anonymisation import (
    anonymiser_entrees,
    effacer_citations_sync,
    entrees_du_dossier,
    entrees_recherche,
)
from apps.audit.models import AuditAction, JournalAudit
from apps.audit.services import log
from apps.documents.models import Extraction
from apps.evaluation.models import (
    Anomalie,
    CorrectionNote,
    Decision,
    Score,
    ScoreCritere,
    VerificationEligibilite,
)
from apps.evaluation.notation import purger_notations
from apps.recruitment.models import (
    Candidat,
    Candidature,
    DetailsSpontanee,
    IdentifiantHerite,
    Piece,
)
from apps.recruitment.normalization import (
    normalize_cin,
    normalize_email,
    normalize_name,
    normalize_phone,
)

from . import conservation, exclusions
from .masquage import masquer_motif
from .models import ExclusionSynchronisation
from .verrous import verrouiller_sync_suppression

#: Libellés des compteurs (clé du rapport → libellé du modèle Django).
COMPTEURS = {
    "candidats": "recruitment.Candidat",
    "candidatures": "recruitment.Candidature",
    "details_spontanee": "recruitment.DetailsSpontanee",
    "pieces": "recruitment.Piece",
    "extractions": "documents.Extraction",
    "verifications_eligibilite": "evaluation.VerificationEligibilite",
    "scores": "evaluation.Score",
    "notes_criteres": "evaluation.ScoreCritere",
    "corrections_notes": "evaluation.CorrectionNote",
    "decisions": "evaluation.Decision",
    "anomalies": "evaluation.Anomalie",
    "analyses_adequation": "adequation.AnalyseAdequation",
    "appels_ia": "ai.AppelIA",
    "identifiants_herites": "recruitment.IdentifiantHerite",
}
#: Candidatures par transaction de purge (KAN-22, relecture : point 8).
TAILLE_LOT_PURGE = 200


@dataclass(frozen=True)
class Identite:
    """Clés normalisées d'un candidat supprimé, pour retrouver les recherches qui le visaient."""

    mots_nom: frozenset[str]
    email: str
    telephone: str
    cin: str

    @classmethod
    def de(cls, candidat: Candidat) -> Identite:
        return cls(
            frozenset((candidat.nom_normalise or "").split()),
            candidat.email_normalise or "",
            candidat.telephone_normalise or "",
            candidat.cin_normalise or "",
        )

    def recherchee_par(self, terme: str) -> bool:
        """Vrai si le terme saisi désigne ce candidat : au moins 3 caractères alphanumériques,
        et son **nom complet** normalisé (tous les mots, prénom et nom, dans n'importe quel
        ordre) contenu dans le terme, ou son email (complet, ou partiel s'il contient ``@``),
        son téléphone (6 chiffres au moins) ou sa CIN (4 caractères au moins). Un mot isolé du
        nom ne suffit pas : la recherche d'un homonyme partiel reste intacte."""
        brut = (terme or "").strip()
        if len(re.sub(r"[\W_]", "", brut)) < 3:
            return False
        mots = set(normalize_name(brut).split())
        if self.mots_nom and self.mots_nom <= mots:
            return True
        bas = brut.lower()
        if self.email and (
            self.email in normalize_email(bas)
            or ("@" in bas and normalize_email(bas) in self.email)
        ):
            return True
        chiffres = re.sub(r"\D", "", brut)
        if (
            self.telephone
            and len(chiffres) >= 6
            and (normalize_phone(brut) == self.telephone or chiffres.lstrip("0") in self.telephone)
        ):
            return True
        cin = normalize_cin(brut)
        return bool(self.cin and cin and (self.cin in cin or (len(cin) >= 4 and cin in self.cin)))


@dataclass
class ResultatSuppression:
    compteurs: Counter = field(default_factory=Counter)
    exclusions_ajoutees: int = 0
    entrees_journal_anonymisees: int = 0
    rapports_sync_cites_effaces: int = 0
    historique_admin_supprime: int = 0
    motifs_anomalies_liees_masques: int = 0
    #: Candidatures sélectionnées qui ne sont plus purgeables sous verrou (purge seulement).
    non_revalidees: int = 0

    def metadata(self) -> dict:
        return {
            **{cle: self.compteurs.get(label, 0) for cle, label in COMPTEURS.items()},
            "exclusions_ajoutees": self.exclusions_ajoutees,
            "entrees_journal_anonymisees": self.entrees_journal_anonymisees,
            "rapports_sync_cites_effaces": self.rapports_sync_cites_effaces,
            "historique_admin_supprime": self.historique_admin_supprime,
            "motifs_anomalies_liees_masques": self.motifs_anomalies_liees_masques,
            "non_revalidees": self.non_revalidees,
        }

    def ajouter(self, autre: ResultatSuppression) -> None:
        self.compteurs.update(autre.compteurs)
        for nom in (
            "exclusions_ajoutees",
            "entrees_journal_anonymisees",
            "rapports_sync_cites_effaces",
            "historique_admin_supprime",
            "motifs_anomalies_liees_masques",
            "non_revalidees",
        ):
            setattr(self, nom, getattr(self, nom) + getattr(autre, nom))


def _supprimer(qs, resultat: ResultatSuppression) -> None:
    _total, detail = qs.delete()
    resultat.compteurs.update(detail)


def supprimer_dossiers(
    candidature_ids: Iterable[int],
    candidat_ids: Iterable[int],
    *,
    motif_exclusion: str,
    toutes_candidatures: bool = False,
    revalider: Callable[[list[int]], set[int]] | None = None,
) -> ResultatSuppression:
    """Supprime les candidatures données et tout ce qui s'y rattache, puis les candidats donnés
    à qui il ne reste plus aucune candidature.

    - ``toutes_candidatures`` (droit de suppression) : toutes les candidatures des candidats
      donnés, lues **sous verrou** ; sinon (purge) seulement ``candidature_ids``, jamais une
      autre candidature du même candidat ;
    - ``revalider`` : reçoit les identifiants verrouillés, renvoie ceux qui restent à
      supprimer (purge : règles de conservation recalculées dans la transaction).

    Transaction unique, tout ou rien, sous le verrou commun avec la synchronisation."""
    resultat = ResultatSuppression()
    candidats_vises = sorted(set(candidat_ids))
    with transaction.atomic():
        verrouiller_sync_suppression()
        filtre = Q(pk__in=sorted(set(candidature_ids)))
        if toutes_candidatures:
            filtre |= Q(candidat_id__in=candidats_vises)
        ids = list(
            Candidature.objects.select_for_update()
            .filter(filtre)
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        if revalider is not None and ids:
            gardees = revalider(ids)
            resultat.non_revalidees = sum(1 for i in ids if i not in gardees)
            ids = [i for i in ids if i in gardees]
        # Candidats verrouillés (une insertion de candidature qui les vise attendrait), puis
        # seuls ceux sans plus aucune candidature après suppression sont supprimés.
        list(
            Candidat.objects.select_for_update()
            .filter(pk__in=candidats_vises)
            .order_by("pk")
            .values_list("pk", flat=True)
        )
        restants = set(
            Candidature.objects.filter(candidat_id__in=candidats_vises)
            .exclude(pk__in=ids)
            .values_list("candidat_id", flat=True)
        )
        candidats = [c for c in candidats_vises if c not in restants]

        candidatures = list(Candidature.objects.filter(pk__in=ids).select_related("candidat"))
        pieces = list(Piece.objects.filter(candidature_id__in=ids).values_list("pk", "source_id"))
        piece_ids = [pk for pk, _ in pieces]
        sources_candidatures = [c.source_id for c in candidatures if c.source_id]
        objets_candidats = list(Candidat.objects.filter(pk__in=candidats))
        sources_candidats = [c.source_id for c in objets_candidats if c.source_id]
        sources_pieces = [s for _, s in pieces if s]
        identites = [Identite.de(c) for c in objets_candidats]

        resultat.motifs_anomalies_liees_masques = _masquer_anomalies_liees(candidatures, ids)
        for cid in ids:
            avant = Counter()
            avant["evaluation.CorrectionNote"] = CorrectionNote.objects.filter(
                score_critere__score__candidature_id=cid
            ).count()
            avant["evaluation.ScoreCritere"] = ScoreCritere.objects.filter(
                score__candidature_id=cid
            ).count()
            avant["evaluation.Score"] = Score.objects.filter(candidature_id=cid).count()
            purger_notations(cid)
            resultat.compteurs.update(avant)
        _supprimer(Decision.objects.filter(candidature_id__in=ids), resultat)
        _supprimer(
            AppelIA.objects.filter(Q(candidature_id__in=ids) | Q(piece_id__in=piece_ids)),
            resultat,
        )
        _supprimer(AnalyseAdequation.objects.filter(candidature_id__in=ids), resultat)
        _supprimer(Anomalie.objects.filter(candidature_id__in=ids), resultat)
        _supprimer(VerificationEligibilite.objects.filter(candidature_id__in=ids), resultat)
        _supprimer(Extraction.objects.filter(piece_id__in=piece_ids), resultat)
        _supprimer(Piece.objects.filter(pk__in=piece_ids), resultat)
        _supprimer(DetailsSpontanee.objects.filter(candidature_id__in=ids), resultat)
        _supprimer(Candidature.objects.filter(pk__in=ids), resultat)
        _supprimer(Candidat.objects.filter(pk__in=candidats), resultat)
        _supprimer(
            IdentifiantHerite.objects.filter(
                Q(modele="Candidat", objet_id__in=candidats)
                | Q(modele="Candidature", objet_id__in=ids)
                | Q(modele="Piece", objet_id__in=piece_ids)
            ),
            resultat,
        )

        resultat.historique_admin_supprime = _supprimer_historique_admin(candidats, ids, piece_ids)
        resultat.exclusions_ajoutees = exclusions.exclure(
            ExclusionSynchronisation.TypeObjet.CANDIDATURE, sources_candidatures, motif_exclusion
        ) + exclusions.exclure(
            ExclusionSynchronisation.TypeObjet.CANDIDAT, sources_candidats, motif_exclusion
        )
        (
            resultat.entrees_journal_anonymisees,
            resultat.rapports_sync_cites_effaces,
        ) = _anonymiser_traces(
            candidats,
            ids,
            piece_ids,
            sources_candidats + sources_candidatures + sources_pieces,
            identites,
        )
    return resultat


def _masquer_anomalies_liees(candidatures: list[Candidature], ids: list[int]) -> int:
    """Motif de résolution saisi sur l'anomalie d'un **autre** dossier qui désigne une
    candidature supprimée (doublon : ``candidature_liee``) : nom, email, téléphone et CIN du
    candidat supprimé masqués. Les descriptions générées ne contiennent aucune donnée
    nominative (KAN-42) ; les autres textes libres d'autres dossiers ne sont pas parcourus."""
    candidat_de = {c.pk: c.candidat for c in candidatures}
    nombre = 0
    liees = (
        Anomalie.objects.filter(candidature_liee_id__in=ids)
        .exclude(candidature_id__in=ids)
        .exclude(motif_resolution="")
    )
    for a in liees:
        masque = masquer_motif(a.motif_resolution, candidat_de[a.candidature_liee_id])
        if masque != a.motif_resolution:
            Anomalie.objects.filter(pk=a.pk).update(motif_resolution=masque)
            nombre += 1
    return nombre


def _anonymiser_traces(candidats, ids, piece_ids, sources, identites) -> tuple[int, int]:
    """Entrées du dossier et recherches visant la personne : anonymisées entièrement ;
    rapports de synchronisation : seules les citations de ses identifiants du site sont
    effacées. Renvoie ``(entrées anonymisées, rapports de synchronisation modifiés)``."""
    pks = set(entrees_du_dossier(candidats, ids, piece_ids).values_list("pk", flat=True))
    if identites:
        pks |= set(entrees_recherche(lambda t: any(i.recherchee_par(t) for i in identites)))
    anonymisees = (
        anonymiser_entrees(JournalAudit.objects.filter(pk__in=pks)).anonymisees if pks else 0
    )
    return anonymisees, effacer_citations_sync(sources)


def _supprimer_historique_admin(candidat_ids, candidature_ids, piece_ids) -> int:
    """Historique de l'administration Django (``LogEntry``) : son libellé est nominatif."""
    cts = ContentType.objects.get_for_models(Candidat, Candidature, Piece)
    objets = {Candidat: candidat_ids, Candidature: candidature_ids, Piece: piece_ids}
    filtre = Q(pk__in=[])
    for modele, ct in cts.items():
        if objets[modele]:
            filtre |= Q(content_type=ct, object_id__in=[str(i) for i in objets[modele]])
    nombre, _ = LogEntry.objects.filter(filtre).delete()
    return nombre


# --------------------------------------------------------------------------------------
# Purge automatique (durée de conservation)
# --------------------------------------------------------------------------------------


@dataclass
class RapportPurge:
    simulation: bool
    reference: datetime
    compteurs: dict = field(default_factory=dict)
    ignorees: dict = field(default_factory=dict)
    lots: int = 0
    appels_ia_orphelins: int = 0

    def metadata(self) -> dict:
        return {
            "simulation": self.simulation,
            "reference": self.reference.isoformat(),
            "conservation_jours": settings.CONSERVATION_CANDIDATS_JOURS,
            "delai_recours_jours": settings.DELAI_RECOURS_JOURS,
            "lots": self.lots,
            **self.compteurs,
            "appels_ia_orphelins": self.appels_ia_orphelins,
            "ignorees": self.ignorees,
        }


class _Simulation(Exception):
    """Annule la transaction d'une simulation."""


def decouper_en_lots(
    selection: conservation.Selection, taille: int | None = None
) -> list[tuple[list[int], list[int]]]:
    """Lots ``(candidatures, candidats)`` d'au plus ``taille`` candidatures, puis lots de
    candidats sans candidature. Toujours au moins un lot (éventuellement vide).

    Les candidatures d'un candidat restent dans un même lot quand elles y tiennent ; sinon
    (plus de ``taille`` candidatures) elles sont réparties en lots pleins, et le candidat
    n'est rattaché qu'au lot de sa dernière candidature : il n'est supprimé qu'une fois
    toutes ses candidatures purgées (``supprimer_dossiers`` ne supprime que les candidats
    sans plus aucune candidature). Aucun lot ne dépasse ``taille``."""
    taille = taille or TAILLE_LOT_PURGE
    par_candidat: dict[int, list[int]] = {}
    for cid in selection.candidatures:
        par_candidat.setdefault(selection.candidat_par_candidature[cid], []).append(cid)
    lots: list[tuple[list[int], list[int]]] = []
    courant: tuple[list[int], list[int]] = ([], [])
    for candidat_id in sorted(par_candidat):
        siennes = par_candidat[candidat_id]
        if len(siennes) > taille:
            # Candidat trop volumineux pour un lot : lots pleins sans le candidat, le reste
            # (avec le candidat) suit la règle commune.
            if courant[0]:
                lots.append(courant)
                courant = ([], [])
            reste = len(siennes) % taille or taille
            for i in range(0, len(siennes) - reste, taille):
                lots.append((siennes[i : i + taille], []))
            siennes = siennes[len(siennes) - reste :]
        if courant[0] and len(courant[0]) + len(siennes) > taille:
            lots.append(courant)
            courant = ([], [])
        courant[0].extend(siennes)
        courant[1].append(candidat_id)
    if courant[0]:
        lots.append(courant)
    orphelins = selection.candidats_sans_candidature
    for i in range(0, len(orphelins), taille):
        lots.append(([], orphelins[i : i + taille]))
    return lots or [([], [])]


def _purger_appels_ia_orphelins(reference: datetime) -> int:
    """Traces d'appels IA sans pièce ni candidature (dossier déjà supprimé, appel sans
    rattachement) plus anciennes que la durée de conservation (KAN-22, relecture : point 7)."""
    limite = reference - conservation.duree_conservation()
    nombre, _ = AppelIA.objects.filter(
        candidature__isnull=True, piece__isnull=True, created_at__lt=limite
    ).delete()
    return nombre


def purger_donnees_personnelles(
    *,
    simulation: bool = False,
    acteur=None,
    acteur_repr: str = "",
    reference: datetime | None = None,
    contexte: dict | None = None,
    taille_lot: int | None = None,
) -> RapportPurge:
    """Purge les dossiers dont la durée de conservation est dépassée (KAN-22).

    Lots de ``TAILLE_LOT_PURGE`` candidatures, une transaction et une entrée de journal
    (``purge_conservation_lot``) par lot ; chaque candidature est revalidée sous verrou ; le
    dernier lot purge les traces d'appels IA orphelines et écrit l'entrée récapitulative
    (``purge_conservation``). En simulation, tous les lots sont exécutés dans une seule
    transaction **annulée** : compteurs exacts, aucune écriture conservée, aucune entrée."""
    reference = reference or timezone.now()
    rapport = RapportPurge(simulation=simulation, reference=reference)
    selection = conservation.selection_a_purger(reference)
    lots = decouper_en_lots(selection, taille_lot)
    rapport.lots = len(lots)
    total = ResultatSuppression()

    def revalider(ids: list[int]) -> set[int]:
        return conservation.purgeables(ids, reference)

    def executer(numero: int, candidature_ids: list[int], candidat_ids: list[int]) -> None:
        resultat = supprimer_dossiers(
            candidature_ids,
            candidat_ids,
            motif_exclusion=ExclusionSynchronisation.Motif.PURGE,
            revalider=revalider,
        )
        total.ajouter(resultat)
        dernier = numero == len(lots)
        if dernier:
            rapport.appels_ia_orphelins = _purger_appels_ia_orphelins(reference)
        rapport.compteurs = total.metadata()
        rapport.ignorees = {
            **selection.ignorees,
            "plus_purgeables_sous_verrou": total.non_revalidees,
        }
        if simulation:
            return
        acteur_libelle = acteur_repr or ("" if acteur else "purge automatique")
        log(
            AuditAction.PURGE,
            actor=acteur,
            actor_repr=acteur_libelle,
            object_repr="Données personnelles des candidats",
            metadata={
                "operation": "purge_conservation_lot",
                "lot": numero,
                "lots": len(lots),
                **resultat.metadata(),
            },
        )
        if dernier:
            log(
                AuditAction.PURGE,
                actor=acteur,
                actor_repr=acteur_libelle,
                object_repr="Données personnelles des candidats",
                metadata={
                    "operation": "purge_conservation",
                    **rapport.metadata(),
                    **(contexte or {}),
                },
            )

    if simulation:
        try:
            with transaction.atomic():
                for numero, (candidatures, candidats) in enumerate(lots, start=1):
                    executer(numero, candidatures, candidats)
                raise _Simulation
        except _Simulation:
            pass
        return rapport
    for numero, (candidatures, candidats) in enumerate(lots, start=1):
        with transaction.atomic():
            executer(numero, candidatures, candidats)
    return rapport
