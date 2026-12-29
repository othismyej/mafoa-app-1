"""Lecture des pièces par l'IA (spec KAN-41, règles 1 à 19 et 25).

- :func:`mettre_en_file` : crée une extraction « en attente » par pièce à lire et met une tâche
  Celery en file par pièce, après validation de la transaction ;
- :func:`executer_lecture` : exécutée par la tâche ; lit la pièce via ``SiteSource``, choisit la
  méthode (PDF texte ou vision), appelle l'IA (sortie validée par schéma, appel journalisé dans
  ``AppelIA``), complète l'extraction, journalise, puis relance l'éligibilité quand la dernière
  lecture de la candidature est terminée.

Le contenu des pièces n'est jamais écrit sur disque ni en cache ; seul le texte extrait et les
données structurées sont conservés.
"""

from __future__ import annotations

import io
import logging
import re
import warnings
from dataclasses import dataclass, field
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from ai.client import AIClient, AIError, PieceJointe, ia_configuree
from ai.prompts import Prompt, load_prompt
from ai.schemas import (
    LectureAttestation,
    LectureCV,
    LectureDiplome,
    LectureDossier,
)
from apps.audit.models import AuditAction
from apps.audit.services import log
from apps.langue import en_langue_de_stockage
from apps.recruitment import pieces as pieces_service
from apps.recruitment.models import Candidature, Piece

from .models import Extraction
from .services import SCHEMAS, TYPES_LUS

logger = logging.getLogger(__name__)

#: Prompt versionné de chaque type de pièce (règle 7). Changer de version = relire (règle 13).
PROMPTS: dict[str, tuple[str, str]] = {
    Piece.Type.CV: ("lecture_cv", "1"),
    Piece.Type.DIPLOME: ("lecture_diplome", "1"),
    Piece.Type.ATTESTATION_TRAVAIL: ("lecture_attestation", "1"),
    Piece.Type.DOSSIER: ("lecture_dossier", "1"),
}
#: En dessous, une page d'un PDF est considérée sans couche texte (page numérisée).
PAGE_TEXTE_MIN_CARACTERES = 20
#: Limite de l'API pour une image (règle 6).
IMAGE_MAX_BYTES = 5 * 1024 * 1024
#: Dimensions maximales d'une page TIFF, contrôlées avant toute conversion (bombe d'image).
IMAGE_MAX_DIMENSION = 8000

ACTEUR_SYNC = "système (lecture après synchronisation)"
ACTEUR_TACHE = "système (lecture des pièces)"

# Motifs d'échec ou de lecture ignorée, affichés sur la fiche.
MOTIFS = {
    "ia_non_configuree": _("IA non configurée"),
    "refus": _("Lecture refusée par l’IA"),
    "sortie_invalide": _("Réponse de l’IA invalide"),
    "ia_indisponible": _("IA momentanément indisponible"),
    "erreur_ia": _("Erreur lors de l’appel à l’IA"),
    "introuvable": _("Fichier introuvable à la source"),
    "cle_non_autorisee": _("Emplacement du fichier non autorisé à la lecture"),
    "source_indisponible": _("Source des pièces momentanément indisponible"),
    "vide": _("Le fichier reçu est vide"),
    "trop_volumineuse": _("Pièce trop volumineuse pour la lecture IA : vérification humaine"),
    "image_trop_volumineuse": _("Image de plus de 5 Mo : vérification humaine"),
    "trop_de_pages": _("PDF trop long pour la lecture IA : vérification humaine"),
    "texte_trop_long": _("Texte trop long pour la lecture IA : vérification humaine"),
    "format_non_lu": _("Format non lu automatiquement : à traiter par un humain"),
    "docx_illisible": _(
        "Document Word illisible (endommagé ou trop volumineux une fois décompressé)"
    ),
    "image_illisible": _("Image illisible"),
    "image_trop_grande": _(
        "Image aux dimensions excessives (plus de 8000 × 8000 pixels) : vérification humaine"
    ),
    "pdf_illisible": _("PDF illisible (protégé ou endommagé)"),
    "vision_non_autorisee": _(
        "Scan : lecture IA désactivée (pseudonymisation impossible) — vérification humaine"
    ),
    "empreinte_differente": _(
        "Contenu modifié à la source (empreinte différente) : anomalie enregistrée"
    ),
    "file_indisponible": _("File de traitement indisponible"),
    "lecture_interrompue": _("Lecture interrompue (délai dépassé)"),
    "spontanee": _("Lecture des pièces non disponible pour une candidature spontanée."),
}


class LectureIndisponible(Exception):
    """La lecture ne peut pas être lancée (IA non configurée, candidature spontanée)."""

    def __init__(self, code: str, message):
        super().__init__(str(message))
        self.code = code
        self.message = message


def get_client() -> AIClient:
    """Client IA de la lecture (remplacé par un client simulé dans les tests)."""
    return AIClient()


def prompt_pour(piece_type: str) -> Prompt:
    name, version = PROMPTS[piece_type]
    return load_prompt(name, version)


def lisible(piece: Piece) -> bool:
    return piece.type in TYPES_LUS


# --------------------------------------------------------------------------------------
# Mise en file (règles 12, 13, 17, 18, 19)
# --------------------------------------------------------------------------------------


@dataclass
class RapportMiseEnFile:
    en_file: list[int] = field(default_factory=list)  # identifiants des pièces
    deja_lues: list[int] = field(default_factory=list)
    en_cours: list[int] = field(default_factory=list)

    def as_metadata(self) -> dict:
        return {
            "pieces_en_file": self.en_file,
            "pieces_deja_lues": self.deja_lues,
            "pieces_en_cours": self.en_cours,
        }


def _limite_attente():
    return timezone.now() - timedelta(minutes=settings.AI_LECTURE_ATTENTE_MAX_MINUTES)


def _deja_lue(piece: Piece, prompt: Prompt) -> bool:
    """Lecture terminée pour l'empreinte enregistrée et la version de prompt courante."""
    sha = (piece.sha256 or "").strip().lower()
    return (
        bool(sha)
        and piece.extractions.filter(
            statut=Extraction.Statut.TERMINEE,
            empreinte=sha,
            prompt_nom=prompt.name,
            prompt_version=prompt.version,
        ).exists()
    )


def _envoyer(extraction_ids: list[int]) -> None:
    from .tasks import lire_piece

    for pk in extraction_ids:
        try:
            lire_piece.delay(pk)
        except Exception:  # noqa: BLE001 — broker indisponible : échec visible (règle 19)
            logger.exception("Extraction #%s : mise en file impossible", pk)
            Extraction.objects.filter(pk=pk, statut=Extraction.Statut.EN_ATTENTE).update(
                statut=Extraction.Statut.ECHEC,
                code="file_indisponible",
                terminee_le=timezone.now(),
            )


def mettre_en_file(
    pieces: list[Piece],
    *,
    force: bool = False,
    user=None,
    origine: str = Extraction.Origine.FICHE,
) -> RapportMiseEnFile:
    """Met en file la lecture des pièces lisibles (une tâche par pièce).

    Sans ``force``, une pièce déjà lue (même empreinte, même version de prompt) n'est pas remise
    en file ; une pièce dont la lecture est en cours (moins de 30 min) ne l'est jamais. Les tâches
    partent après validation de la transaction courante.
    """
    if not ia_configuree():
        raise LectureIndisponible("ia_non_configuree", MOTIFS["ia_non_configuree"])
    rapport = RapportMiseEnFile()
    nouvelles: list[int] = []
    limite = _limite_attente()
    for piece in pieces:
        if not lisible(piece):
            continue
        prompt = prompt_pour(piece.type)
        with transaction.atomic():
            Piece.objects.select_for_update().only("pk").get(pk=piece.pk)
            attente = piece.extractions.filter(statut__in=Extraction.STATUTS_OUVERTS)
            if attente.filter(created_at__gte=limite).exists():
                rapport.en_cours.append(piece.pk)
                continue
            # Lecture « en attente » trop ancienne : considérée comme perdue (règle 12).
            attente.update(
                statut=Extraction.Statut.ECHEC,
                code="lecture_interrompue",
                terminee_le=timezone.now(),
            )
            if not force and _deja_lue(piece, prompt):
                rapport.deja_lues.append(piece.pk)
                continue
            extraction = Extraction.objects.create(
                piece=piece,
                type_piece=piece.type,
                prompt_nom=prompt.name,
                prompt_version=prompt.version,
                forcee=force,
                origine=origine,
                declenchee_par=user if getattr(user, "is_authenticated", False) else None,
            )
        nouvelles.append(extraction.pk)
        rapport.en_file.append(piece.pk)
    if nouvelles:
        transaction.on_commit(lambda: _envoyer(nouvelles))
    return rapport


def lancer_pour_candidature(candidature: Candidature, *, force: bool, user) -> RapportMiseEnFile:
    """Bouton « Lire les pièces » / « Relire » de la fiche (règle 17)."""
    if candidature.est_spontanee:
        raise LectureIndisponible("spontanee", MOTIFS["spontanee"])
    # Pièces courantes seulement (KAN-46, règle 49) : une version remplacée n'est pas relue.
    pieces = list(candidature.pieces.filter(type__in=TYPES_LUS).courantes().order_by("type", "id"))
    return mettre_en_file(pieces, force=force, user=user)


def lancer_apres_synchronisation(piece_ids: list[int], *, actor=None) -> RapportMiseEnFile | None:
    """Lecture des pièces créées ou modifiées par une synchronisation (règle 18)."""
    if not (piece_ids and settings.AI_LECTURE_APRES_SYNC and ia_configuree()):
        return None
    pieces = list(
        Piece.objects.filter(pk__in=piece_ids, type__in=TYPES_LUS)
        .courantes()
        .exclude(candidature__type=Candidature.Type.SPONTANEE)
        .order_by("pk")
    )
    return mettre_en_file(pieces, user=actor, origine=Extraction.Origine.SYNCHRONISATION)


# --------------------------------------------------------------------------------------
# Exécution d'une lecture (règles 2 à 11, 13 à 15, 25)
# --------------------------------------------------------------------------------------


class _Arret(Exception):
    """Fin anticipée d'une lecture : ``statut`` (échec ou ignorée) et motif."""

    def __init__(self, statut: str, code: str, erreur: str = ""):
        super().__init__(code)
        self.statut = statut
        self.code = code
        self.erreur = erreur


def _ignoree(code: str, detail: str = "") -> _Arret:
    return _Arret(Extraction.Statut.IGNOREE, code, detail)


def _echec(code: str, erreur: str = "") -> _Arret:
    return _Arret(Extraction.Statut.ECHEC, code, erreur)


_BLANCS = re.compile(r"\s+")


@dataclass
class TextePdf:
    pages: list[str]

    @property
    def nb_pages(self) -> int:
        return len(self.pages)

    @property
    def brut(self) -> str:
        return "\n".join(self.pages).strip()

    @property
    def balise(self) -> str:
        """Texte avec un repère par page, pour que l'IA cite la page source."""
        return "\n".join(
            f"=== Page {i} ===\n{retirer_reperes(t).strip()}" for i, t in enumerate(self.pages, 1)
        )

    @property
    def pages_sans_texte(self) -> list[int]:
        return [
            i
            for i, t in enumerate(self.pages, 1)
            if len(_BLANCS.sub("", t)) < PAGE_TEXTE_MIN_CARACTERES
        ]


def texte_pdf(content: bytes) -> TextePdf:
    """Texte extrait de chaque page d'un PDF (``pypdf``).

    Le nombre de pages est contrôlé (``AI_PDF_MAX_PAGES``) **avant** toute extraction de texte,
    quelle que soit la méthode qui suivra (règle 6)."""
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(content))
        if reader.is_encrypted and not reader.decrypt(""):
            raise _echec("pdf_illisible")
        if len(reader.pages) > settings.AI_PDF_MAX_PAGES:
            raise _ignoree("trop_de_pages")
        pages = [(page.extract_text() or "") for page in reader.pages]
    except _Arret:
        raise
    except (PdfReadError, ValueError, KeyError, TypeError, OSError) as exc:
        raise _echec("pdf_illisible", type(exc).__name__) from exc
    return TextePdf(pages)


def _noms_connus(piece: Piece) -> tuple[list[str], dict[str, list[str]]]:
    """Noms et date de naissance du candidat, masqués avant envoi (pseudonymisation)."""
    return noms_connus_candidat(piece.candidature.candidat)


def noms_connus_candidat(cand) -> tuple[list[str], dict[str, list[str]]]:
    """Noms et identifiants connus d'un candidat, pour la pseudonymisation (KAN-41, KAN-47)."""
    # KAN-46, règle 40 : nom et prénom s'ils sont fiables, sinon le nom complet saisi ; puis
    # chacun des mots (plus de 2 lettres) du nom complet, du nom et du prénom. Un mot de 2
    # lettres ou moins (« El », « Ba ») n'est masqué qu'à l'intérieur du nom complet (ou du nom),
    # jamais seul : il ferait disparaître des mots courants du document. Casse et accents
    # ignorés (« Saadi » masque « SAÂDI »).
    noms = [cand.nom, cand.prenom] if cand.noms_fiables else [cand.nom_complet]
    noms += [m for n in cand.mots_du_nom for m in re.split(r"[\s-]+", n or "") if len(m) > 2]
    valeurs: dict[str, list[str]] = {}
    # Identifiants connus du candidat, masqués même sous une forme que les motifs ne
    # reconnaissent pas (casse, séparateurs).
    for kind, value in (("CIN", cand.cin), ("EMAIL", cand.email), ("TEL", cand.telephone)):
        if value and value.strip():
            valeurs.setdefault(kind, []).append(value.strip())
    if cand.date_naissance:
        d = cand.date_naissance
        valeurs["NAISSANCE"] = [
            f"{d:%d/%m/%Y}",
            f"{d:%d-%m-%Y}",
            f"{d:%d.%m.%Y}",
            d.isoformat(),
        ]
    return noms, valeurs


def _lire_contenu(piece: Piece) -> bytes:
    from integrations.site_source.base import (
        CleNonAutorisee,
        PieceTooLarge,
        get_source,
        lire_piece,
    )

    max_bytes = settings.AI_PIECE_MAX_BYTES
    if piece.taille is not None and piece.taille > max_bytes:
        raise _ignoree("trop_volumineuse")
    try:
        content = lire_piece(
            get_source(),
            piece.storage_key,
            max_bytes=max_bytes,
            timeout=settings.PIECE_SOURCE_TIMEOUT,
        )
    except CleNonAutorisee as exc:
        raise _echec("cle_non_autorisee") from exc
    except PieceTooLarge as exc:  # lecture bornée par la source (KAN-36)
        raise _ignoree("trop_volumineuse") from exc
    except FileNotFoundError as exc:
        raise _echec("introuvable") from exc
    except Exception as exc:  # noqa: BLE001 — toute erreur de la source
        raise _echec("source_indisponible", type(exc).__name__) from exc
    if not content:
        raise _echec("vide")
    if len(content) > max_bytes:
        raise _ignoree("trop_volumineuse")
    return content


def _vision_autorisee() -> bool:
    return not settings.AI_PSEUDONYMIZE or settings.AI_VISION_NON_PSEUDONYMISEE


CONSIGNE_TEXTE = (
    "Voici le texte extrait de la pièce (type : {type}). Extrais les informations demandées.\n"
    "<document>\n{texte}\n</document>"
)
#: Balise de délimitation (ouvrante ou fermante, toute casse, espaces, attributs, forme
#: échappée HTML) : neutralisée dans le texte de la pièce pour qu'un document ne puisse pas
#: « fermer » le bloc et glisser des consignes (injection de prompt).
#: Sans borne de longueur ni d'arrêt en fin de ligne (« </document\n> », attributs longs) ; une
#: balise jamais refermée est neutralisée sur son ouverture seule. L'analyse s'arrête au
#: chevron suivant : coût linéaire, même sur un texte hostile.
_BALISE_DOCUMENT = re.compile(
    r"(?:<|&lt;|＜|‹)\s*(/?)\s*document\b(?:[^<>＜＞‹›]*?(?:>|&gt;|＞|›))?", re.IGNORECASE
)
#: Repère de page forgé dans le contenu d'une page (« === Page 3 === », variantes) : neutralisé
#: avant l'ajout des vrais repères, pour qu'un document ne puisse pas déplacer une citation.
REPERE_PAGE = re.compile(
    r"^[ \t]*[=＝]{2,}[ \t]*page[ \t]*\d+[ \t]*[=＝]{2,}[ \t]*$", re.IGNORECASE | re.MULTILINE
)
REPERE_RETIRE = "[repère de page retiré]"


def retirer_reperes(texte: str) -> str:
    return REPERE_PAGE.sub(REPERE_RETIRE, texte or "")


#: Vrai repère de page posé par la lecture (``=== Page N ===``).
_PAGE = re.compile(r"^=== Page (\d+) ===$", re.MULTILINE)


def _reperes_retenus(texte: str) -> list[re.Match]:
    """Vrais repères ``=== Page N ===`` (1, 2, 3… dans l'ordre). Un repère forgé dans le
    contenu d'une page annonce une page suivante **avant** son vrai repère : pour chaque
    numéro, le dernier repère compatible avec l'ordre des suivants est retenu."""
    par_numero: dict[int, list[re.Match]] = {}
    for m in _PAGE.finditer(texte):
        par_numero.setdefault(int(m.group(1)), []).append(m)
    n = 0
    while n + 1 in par_numero:
        n += 1
    retenus: list[re.Match] = []
    limite = len(texte) + 1
    for numero in range(n, 0, -1):
        avant = [m for m in par_numero[numero] if m.start() < limite]
        if not avant:  # ordre incohérent : premier repère de chaque page, dans l’ordre
            retenus = []
            for m in _PAGE.finditer(texte):
                if int(m.group(1)) == len(retenus) + 1:
                    retenus.append(m)
            return retenus
        retenus.append(avant[-1])
        limite = avant[-1].start()
    return retenus[::-1]


def pages_de(texte: str) -> dict[int, str]:
    """Pages d'un texte lu (repères ``=== Page N ===``) ; tout autre repère du contenu est
    neutralisé (repère forgé)."""
    texte = texte or ""
    coupes = _reperes_retenus(texte)
    pages = {}
    for i, m in enumerate(coupes):
        fin = coupes[i + 1].start() if i + 1 < len(coupes) else len(texte)
        pages[i + 1] = retirer_reperes(texte[m.end() : fin]).strip()
    return pages


def texte_segment(texte: str, pages: tuple[int, int] | None) -> str:
    """Texte d'un document : tout le texte d'une pièce simple, les pages du segment pour un
    dossier combiné. Les repères de page sont reconstruits ; ceux du contenu sont neutralisés."""
    par_page = pages_de(texte)
    if not par_page:
        return retirer_reperes(texte)
    a, b = pages or (1, max(par_page))
    return "\n".join(f"=== Page {p} ===\n{par_page[p]}" for p in range(a, b + 1) if p in par_page)


def neutraliser_balises(texte: str) -> str:
    """Remplace toute balise ``<document>`` / ``</document>`` (et variantes) par un repère
    inerte ``[balise document retirée]``."""
    return _BALISE_DOCUMENT.sub("[balise document retirée]", texte)


def consigne_texte(libelle: str, texte: str) -> str:
    return CONSIGNE_TEXTE.format(type=libelle, texte=neutraliser_balises(texte))


CONSIGNE_VISION = (
    "La pièce jointe (type : {type}) est un document numérisé ou une image. Si plusieurs images "
    "sont jointes, ce sont les pages du document, dans l'ordre (page 1, page 2…). "
    "Extrais les informations demandées."
)


# --------------------------------------------------------------------------------------
# Formats (règle 4 bis) : type réel détecté sur les octets, jamais sur l'extension
# --------------------------------------------------------------------------------------

DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
TIFF = "image/tiff"
#: Libellés des formats non lus automatiquement (archives, anciens formats, HEIC…).
FORMATS_NON_LUS = {
    "zip": "archive ZIP",
    "rar": "archive RAR",
    "7z": "archive 7z",
    "gzip": "archive GZIP",
    "doc": "Word 97-2003 (.doc)",
    "heic": "image HEIC",
    "inconnu": "format inconnu",
}
#: Taille décompressée maximale lue d'un DOCX (protection contre les bombes de décompression).
DOCX_MAX_DECOMPRESSE = 20 * 1024 * 1024
DOCX_RATIO_MAX = 100


def detecter_format(content: bytes) -> str:
    """``pdf``, ``png``, ``jpeg``, ``tiff``, ``docx`` ou une clé de :data:`FORMATS_NON_LUS`.

    Un ZIP n'est jamais décompressé ici : seul son répertoire central est lu pour reconnaître un
    document Word (``word/document.xml``)."""
    type_detecte = pieces_service.detect_type(content)
    if type_detecte == pieces_service.PDF:
        return "pdf"
    if type_detecte == pieces_service.PNG:
        return "png"
    if type_detecte == pieces_service.JPEG:
        return "jpeg"
    if content[:4] in (b"II*\x00", b"MM\x00*"):
        return "tiff"
    if content[4:8] == b"ftyp" and content[8:12] in (b"heic", b"heix", b"mif1", b"msf1", b"heif"):
        return "heic"
    if content.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
        return "doc"
    if content.startswith(b"Rar!\x1a\x07"):
        return "rar"
    if content.startswith(b"7z\xbc\xaf\x27\x1c"):
        return "7z"
    if content.startswith(b"\x1f\x8b"):
        return "gzip"
    if content.startswith(b"PK\x03\x04"):
        import zipfile

        try:
            noms = zipfile.ZipFile(io.BytesIO(content)).namelist()
        except zipfile.BadZipFile:
            return "zip"
        return "docx" if "word/document.xml" in noms else "zip"
    return "inconnu"


def texte_docx(content: bytes) -> str:
    """Texte d'un DOCX (paragraphes et tableaux), lu localement par ``python-docx``, après
    contrôle des tailles décompressées annoncées."""
    import zipfile

    import docx

    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
        total = sum(i.file_size for i in archive.infolist())
        compresse = sum(i.compress_size for i in archive.infolist()) or 1
        if total > DOCX_MAX_DECOMPRESSE or total / compresse > DOCX_RATIO_MAX:
            raise _echec("docx_illisible", "taille décompressée excessive")
        document = docx.Document(io.BytesIO(content))
    except _Arret:
        raise
    except Exception as exc:  # noqa: BLE001 — fichier Word endommagé
        raise _echec("docx_illisible", type(exc).__name__) from exc
    lignes = [p.text for p in document.paragraphs]
    for table in document.tables:
        for row in table.rows:
            lignes.append(" | ".join(cell.text for cell in row.cells))
    return "\n".join(ligne for ligne in lignes if ligne.strip())


def pages_tiff(content: bytes) -> list[bytes]:
    """Pages d'un TIFF converties en PNG (Pillow, local), pour la vision.

    Protection contre les bombes d'image : nombre de pages et dimensions de **chaque** page
    contrôlés sur l'en-tête, avant tout décodage ni conversion (``IMAGE_MAX_DIMENSION``) ; un
    avertissement ``DecompressionBombWarning`` de Pillow est traité comme une erreur."""
    from PIL import Image, UnidentifiedImageError

    pages = []
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(content)) as img:
                nb = getattr(img, "n_frames", 1)
                if nb > settings.AI_PDF_MAX_PAGES:
                    raise _ignoree("trop_de_pages")
                for i in range(nb):  # en-têtes seulement : aucun pixel décodé
                    img.seek(i)
                    largeur, hauteur = img.size
                    if largeur > IMAGE_MAX_DIMENSION or hauteur > IMAGE_MAX_DIMENSION:
                        raise _ignoree("image_trop_grande", f"page {i + 1} : {largeur}×{hauteur}")
                for i in range(nb):
                    img.seek(i)
                    buf = io.BytesIO()
                    img.convert("RGB").save(buf, format="PNG")
                    pages.append(buf.getvalue())
    except _Arret:
        raise
    except Image.DecompressionBombWarning as exc:
        raise _ignoree("image_trop_grande", type(exc).__name__) from exc
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise _echec("image_illisible", type(exc).__name__) from exc
    return pages


def _texte_a_envoyer(texte: str, libelle: str, extraction: Extraction):
    if len(_BLANCS.sub("", texte)) < settings.AI_TEXTE_MIN_CARACTERES:
        return None
    if len(texte) > settings.AI_TEXTE_MAX_CARACTERES:
        raise _ignoree("texte_trop_long")
    extraction.methode = Extraction.Methode.PDF_TEXTE
    extraction.texte = texte
    return consigne_texte(libelle, texte)


# KAN-50 : entrée de l'IA toujours en français (libellés de choix compris).
@en_langue_de_stockage
def _preparer(piece: Piece, content: bytes, extraction: Extraction):
    """Méthode, texte à envoyer et pièces jointes (règles 4 à 6) ; renvoie aussi le nombre de
    pages du document (contrôle des segments d'un dossier combiné) et, en mode texte, le texte
    de la pièce tel qu'envoyé (avant pseudonymisation), pour le contrôle des extraits cités."""
    fmt = detecter_format(content)
    libelle = piece.get_type_display()
    jointes: list[PieceJointe]
    if fmt == "pdf":
        pdf = texte_pdf(content)
        nb_pages = pdf.nb_pages
        sans_texte = pdf.pages_sans_texte
        assez = len(_BLANCS.sub("", pdf.brut)) >= settings.AI_TEXTE_MIN_CARACTERES
        # Dossier combiné mêlant pages texte et pages numérisées : la vision lit tout, si elle
        # est permise ; sinon seules les pages texte sont lues et les autres signalées.
        vision_possible = (
            bool(sans_texte) and _vision_autorisee() and nb_pages <= settings.AI_PDF_MAX_PAGES
        )
        if assez and not vision_possible:
            if len(pdf.brut) > settings.AI_TEXTE_MAX_CARACTERES:
                raise _ignoree("texte_trop_long")
            extraction.methode = Extraction.Methode.PDF_TEXTE
            extraction.texte = pdf.balise
            extraction.pages_non_lues = sans_texte
            texte = neutraliser_balises(pdf.balise)
            return consigne_texte(libelle, pdf.balise), None, nb_pages, texte
        jointes = [{"media_type": pieces_service.PDF, "data": content}]
    elif fmt == "docx":
        # Word : texte extrait localement (aucun appel réseau), une seule « page » logique.
        texte = _texte_a_envoyer(texte_docx(content), libelle, extraction)
        if texte is None:
            raise _ignoree("format_non_lu", "document Word sans texte (images seules)")
        extraction.methode = Extraction.Methode.DOCX_TEXTE
        return texte, None, 1, neutraliser_balises(extraction.texte)
    elif fmt in ("png", "jpeg"):
        nb_pages = 1
        if len(content) > IMAGE_MAX_BYTES:
            raise _ignoree("image_trop_volumineuse")
        jointes = [{"media_type": f"image/{fmt}", "data": content}]
    elif fmt == "tiff":
        pages = pages_tiff(content)
        nb_pages = len(pages)
        if any(len(p) > IMAGE_MAX_BYTES for p in pages):
            raise _ignoree("image_trop_volumineuse")
        jointes = [{"media_type": pieces_service.PNG, "data": p} for p in pages]
    else:
        # Archives, .doc, HEIC, inconnu : jamais décompressés ni convertis ici (règle 4 bis).
        raise _ignoree("format_non_lu", FORMATS_NON_LUS.get(fmt, fmt))
    extraction.methode = Extraction.Methode.VISION
    if not _vision_autorisee():
        raise _ignoree("vision_non_autorisee")
    return CONSIGNE_VISION.format(type=libelle), jointes, nb_pages, None


def controler_segments(data, nb_pages: int, pages_non_lues=()) -> list[str]:
    """Contrôle déterministe du découpage d'un dossier combiné (règle 9 bis) : pages dans le
    document, sans chevauchement, blocs conformes au type, et **toutes les pages couvertes** (par
    un segment, ou signalées non lues) — un découpage vide ou partiel est rejeté."""
    if not isinstance(data, LectureDossier):
        return []
    erreurs = []
    if not data.segments:
        erreurs.append("aucun segment")
    blocs = {"cv": "cv", "diplome": "diplome", "attestation_travail": "attestation"}
    fin_precedente = 0
    for seg in sorted(data.segments, key=lambda x: x.page_debut):
        if not 1 <= seg.page_debut <= seg.page_fin <= nb_pages:
            erreurs.append(
                f"pages {seg.page_debut}-{seg.page_fin} hors du document ({nb_pages} p.)"
            )
        if seg.page_debut <= fin_precedente:
            erreurs.append(f"segments qui se chevauchent (page {seg.page_debut})")
        fin_precedente = max(fin_precedente, seg.page_fin)
        attendu = blocs.get(seg.type_document)
        for bloc in blocs.values():
            rempli = getattr(seg, bloc) is not None
            if rempli != (bloc == attendu):
                erreurs.append(
                    f"bloc « {bloc} » incohérent avec un segment « {seg.type_document} »"
                )
    couvertes = {p for seg in data.segments for p in range(seg.page_debut, seg.page_fin + 1)}
    manquantes = sorted(set(range(1, nb_pages + 1)) - couvertes - set(pages_non_lues or ()))
    if data.segments and manquantes:
        erreurs.append("pages non classées : " + ", ".join(str(p) for p in manquantes))
    return erreurs


# --------------------------------------------------------------------------------------
# Extraits cités (règle 9 ter) : contrôle déterministe en mode texte
# --------------------------------------------------------------------------------------

_PREFIXE_PAGE = re.compile(r"^\s*p(?:age|\.)?\s*\d+(?:\s*[-–]\s*\d+)?\s*[:–—-]\s*", re.I)
_ELLIPSE = re.compile(r"…|\.{3}|\[\.\.\.\]|\[…\]")
_ANNEE = re.compile(r"^\s*(\d{4})-")


def _normaliser(texte: str) -> str:
    return _BLANCS.sub(" ", texte or "").strip().casefold()


def extrait_source(extrait: str, texte_norm: str, valeurs_dates=()) -> bool:
    """L'extrait (normalisé : blancs et casse) figure-t-il dans le texte envoyé ? Un repère de
    page initial (« p. 3 : ») est ignoré ; une ellipse (« … ») sépare des fragments qui doivent
    tous y figurer. L'année de chaque date ISO de ``valeurs_dates`` doit figurer dans l'extrait.
    Un extrait vide n'est jamais sourcé."""
    extrait = _PREFIXE_PAGE.sub("", extrait or "")
    fragments = [_normaliser(f) for f in _ELLIPSE.split(extrait)]
    fragments = [f for f in fragments if f]
    if not fragments or not all(f in texte_norm for f in fragments):
        return False
    norm = _normaliser(extrait)
    for valeur in valeurs_dates:
        m = _ANNEE.match(valeur or "")
        if m and m.group(1) not in norm:
            return False
    return True


def _non_sources_document(data, texte_norm: str, prefixe: str = "") -> list[str]:
    out = []
    if isinstance(data, LectureCV):
        for i, f in enumerate(data.formations):
            if not extrait_source(f.extrait, texte_norm):
                out.append(f"{prefixe}formations.{i}")
        for i, x in enumerate(data.experiences):
            if not extrait_source(x.extrait, texte_norm, (x.debut, x.fin)):
                out.append(f"{prefixe}experiences.{i}")
    elif isinstance(data, LectureDiplome):
        if (data.intitule or data.niveau) and not extrait_source(data.extrait, texte_norm):
            out.append(f"{prefixe}extrait")
    elif isinstance(data, LectureAttestation):
        for i, x in enumerate(data.periodes):
            if not extrait_source(x.extrait, texte_norm, (x.debut, x.fin)):
                out.append(f"{prefixe}periodes.{i}")
    return out


def verifier_extraits(data, texte_envoye: str) -> list[str]:
    """Chemins (dans ``donnees``) des éléments dont l'extrait cité est introuvable dans le texte
    envoyé : une valeur non sourcée ne peut fonder aucun verdict favorable (règle 9 ter)."""
    texte_norm = _normaliser(texte_envoye)
    if isinstance(data, LectureDossier):
        out = []
        for i, seg in enumerate(data.segments):
            for bloc in ("cv", "diplome", "attestation"):
                contenu = getattr(seg, bloc)
                if contenu is not None:
                    out += _non_sources_document(contenu, texte_norm, f"segments.{i}.{bloc}.")
        return out
    return _non_sources_document(data, texte_norm)


def _journaliser(extraction: Extraction, piece: Piece) -> None:
    user = extraction.declenchee_par
    if user is not None:
        actor_repr = ""
    elif extraction.origine == Extraction.Origine.SYNCHRONISATION:
        actor_repr = ACTEUR_SYNC
    else:
        actor_repr = ACTEUR_TACHE
    log(
        AuditAction.AI_CALL,
        actor=user,
        actor_repr=actor_repr,
        obj=extraction,
        object_repr=(
            f"Extraction #{extraction.pk} (Pièce #{piece.pk}, Candidature #{piece.candidature_id})"
        ),
        metadata={
            "operation": "lecture_piece",
            "piece_id": piece.pk,
            "candidature_id": piece.candidature_id,
            "type_piece": piece.type,
            "statut": extraction.statut,
            "methode": extraction.methode,
            "code": extraction.code,
            "appel_ia_id": extraction.appel_ia_id,
            "modele": extraction.modele,
            "prompt": extraction.prompt_nom,
            "prompt_version": extraction.prompt_version,
            "confiance": extraction.confiance,
            "forcee": extraction.forcee,
            "origine": extraction.origine,
        },
    )


#: Champs écrits à la clôture d'une lecture (sauvegarde conditionnée au statut « en cours »).
_CHAMPS_CLOTURE = (
    "type_piece",
    "methode",
    "statut",
    "code",
    "texte",
    "donnees",
    "modele",
    "prompt_nom",
    "prompt_version",
    "empreinte",
    "confiance",
    "pages_non_lues",
    "extraits_non_sources",
    "erreur",
    "appel_ia",
    "terminee_le",
)


def _reserver(extraction_id: int) -> Extraction | None:
    """Réservation atomique d'une lecture en attente (``UPDATE … WHERE statut='en_attente'``) :
    une seule tâche peut la passer « en cours », donc un seul appel IA même si la tâche est
    livrée deux fois ou exécutée en parallèle."""
    reservee = Extraction.objects.filter(
        pk=extraction_id, statut=Extraction.Statut.EN_ATTENTE
    ).update(statut=Extraction.Statut.EN_COURS, demarree_le=timezone.now())
    if not reservee:
        return None
    return (
        Extraction.objects.select_related("piece__candidature__candidat", "declenchee_par")
        .filter(pk=extraction_id, statut=Extraction.Statut.EN_COURS)
        .first()
    )


def _cloturer(extraction: Extraction) -> bool:
    """Écrit le résultat seulement si la lecture est toujours « en cours » : une lecture close
    entre-temps (déclarée interrompue, par exemple) n'est jamais repassée « terminée »."""
    champs = {f: getattr(extraction, f) for f in _CHAMPS_CLOTURE}
    return bool(
        Extraction.objects.filter(pk=extraction.pk, statut=Extraction.Statut.EN_COURS).update(
            **champs
        )
    )


def executer_lecture(extraction_id: int, *, client: AIClient | None = None) -> Extraction | None:
    """Exécute une lecture « en attente ». Renvoie l'extraction complétée, l'extraction déjà
    terminée qui la rend inutile (idempotence), ou ``None`` si elle n'est plus en attente
    (relivraison, exécution concurrente) ou a été close pendant la lecture."""
    extraction = _reserver(extraction_id)
    if extraction is None:  # relivraison de la tâche, lecture déjà réservée ou close
        return None
    piece = extraction.piece
    resultat: Extraction | None = extraction
    try:
        if piece.candidature.est_spontanee:
            # Défense en profondeur (KAN-40, règle 9 ; KAN-41, Q3) : aucune pièce d'une
            # spontanée n'est envoyée à l'IA, quel que soit le chemin de mise en file.
            raise _ignoree("spontanee")
        if piece.type not in SCHEMAS:
            raise _ignoree("format_non_lu", "type de pièce non lu")
        prompt = prompt_pour(piece.type)
        extraction.type_piece = piece.type
        extraction.prompt_nom, extraction.prompt_version = prompt.name, prompt.version
        if not ia_configuree():
            raise _echec("ia_non_configuree")
        content = _lire_contenu(piece)
        controle = pieces_service.controler_empreinte(piece, content)
        extraction.empreinte = pieces_service.empreinte(content)
        if controle.statut == "differente":
            pieces_service.signaler_empreinte_differente(piece, controle, extraction.declenchee_par)
            raise _echec("empreinte_differente")
        if not extraction.forcee:
            existante = (
                piece.extractions.filter(
                    statut=Extraction.Statut.TERMINEE,
                    empreinte=extraction.empreinte,
                    prompt_nom=prompt.name,
                    prompt_version=prompt.version,
                )
                .order_by("-created_at", "-id")
                .first()
            )
            if existante is not None:
                # Déjà lue pour ce contenu et ce prompt (règle 13) : aucun appel.
                Extraction.objects.filter(
                    pk=extraction.pk, statut=Extraction.Statut.EN_COURS
                ).delete()
                resultat = existante
                raise _Arret("", "deja_lue")
        user_text, jointes, nb_pages, texte_envoye = _preparer(piece, content, extraction)
        del content
        client = client or get_client()
        noms, valeurs = _noms_connus(piece)
        extraction.modele = client.model
        try:
            data, appel = client.structured(
                task=prompt.name,
                prompt=prompt,
                user_text=user_text,
                schema=SCHEMAS[piece.type],
                known_names=noms,
                known_values=valeurs,
                attachments=jointes,
                piece_id=piece.pk,
                candidature_id=piece.candidature_id,
            )
        except AIError as exc:
            extraction.appel_ia = exc.appel
            if exc.appel is not None:  # KAN-21 : modèle qui a refusé en dernier (repli)
                extraction.modele = exc.appel.modele
            raise _echec(exc.code, str(exc)[:500]) from exc
        extraction.appel_ia = appel
        extraction.modele = appel.modele  # modèle réellement utilisé (repli éventuel)
        erreurs = controler_segments(data, nb_pages, extraction.pages_non_lues)
        if erreurs:
            raise _echec(
                "sortie_invalide", "Découpage du dossier incohérent : " + " ; ".join(erreurs)
            )
        if texte_envoye is not None:
            extraction.extraits_non_sources = verifier_extraits(data, texte_envoye)
        extraction.donnees = data.model_dump(mode="json")
        extraction.confiance = data.confiance
        extraction.statut = Extraction.Statut.TERMINEE
    except _Arret as arret:
        if arret.code == "deja_lue":
            _reevaluer_si_termine(piece.candidature_id)
            _reprendre_adequation(piece.candidature_id)
            return resultat
        extraction.statut = arret.statut
        extraction.code = arret.code
        extraction.erreur = arret.erreur
    extraction.terminee_le = timezone.now()
    if not _cloturer(extraction):
        logger.warning("Extraction #%s close pendant la lecture : résultat ignoré", extraction.pk)
        return None
    _journaliser(extraction, piece)
    if extraction.code == "spontanee":  # rien n'a été lu : ni éligibilité ni détection
        return extraction
    _reevaluer_si_termine(piece.candidature_id)
    _signaler_detection(extraction, piece)
    _reprendre_adequation(piece.candidature_id)
    return extraction


def _reprendre_adequation(candidature_id: int) -> None:
    """Reprend les analyses d'adéquation qui attendaient la lecture du CV (KAN-43, règle 6)
    et les notations sur grille qui attendaient la lecture du dossier (KAN-47, règle 27)."""
    from apps.adequation.services import reprendre_apres_lecture
    from apps.evaluation.notation import reprendre_apres_lecture as reprendre_notations

    reprendre_apres_lecture(candidature_id)
    reprendre_notations(candidature_id)


def _signaler_detection(extraction: Extraction, piece: Piece) -> None:
    """Détection d'anomalies de la candidature (KAN-42, règle 22) après une lecture terminée,
    ou non aboutie de façon définitive (anomalie « pièce non lue automatiquement ») ; jamais
    après un échec transitoire (la lecture sera relancée). Mise en file après validation ;
    ne fait jamais échouer la lecture."""
    from apps.evaluation.anomalies.extractions import (
        ECHECS_DEFINITIFS,
        signaler_extraction_terminee,
    )

    if extraction.statut in (Extraction.Statut.TERMINEE, Extraction.Statut.IGNOREE) or (
        extraction.code in ECHECS_DEFINITIFS
    ):
        signaler_extraction_terminee(piece)


def _reevaluer_si_termine(candidature_id: int) -> None:
    """Relance l'éligibilité quand la dernière lecture en attente est terminée (règle 25).

    Seulement si une lecture s'est terminée depuis la dernière vérification ; jamais pour une
    candidature spontanée ; ``run_eligibility`` ne reclasse jamais une candidature décidée.
    """
    from apps.evaluation.models import VerificationEligibilite
    from apps.evaluation.services import run_eligibility

    with transaction.atomic():
        candidature = (
            Candidature.objects.select_for_update(of=("self",))
            .select_related("poste_concours__concours", "offre", "candidat")
            .filter(pk=candidature_id)
            .first()
        )
        if candidature is None or candidature.est_spontanee or candidature.cible is None:
            return
        lectures = Extraction.objects.filter(piece__candidature_id=candidature_id)
        if lectures.filter(statut__in=Extraction.STATUTS_OUVERTS).exists():
            return
        derniere = (
            VerificationEligibilite.objects.filter(candidature_id=candidature_id)
            .order_by("-created_at", "-id")
            .values_list("created_at", flat=True)
            .first()
        )
        terminees = lectures.filter(statut=Extraction.Statut.TERMINEE)
        if derniere is not None:
            terminees = terminees.filter(terminee_le__gt=derniere)
        if terminees.exists():
            run_eligibility(candidature)


# --------------------------------------------------------------------------------------
# État de lecture d'une pièce (affichage, règles 27 et 28)
# --------------------------------------------------------------------------------------


@dataclass
class EtatLecture:
    piece: Piece
    etat: str  # non_lue | en_cours | lue | obsolete | echec | ignoree
    courante: Extraction | None = None
    derniere: Extraction | None = None  # dernier essai, s'il est plus récent que la courante
    motif: str = ""


def etats_lecture(pieces: list[Piece]) -> list[EtatLecture]:
    """État de lecture de chaque pièce lisible (``pieces`` : extractions pré-chargées ou non)."""
    from .services import est_courante

    limite = _limite_attente()
    out = []
    for piece in pieces:
        if not lisible(piece):
            continue
        extractions = sorted(
            piece.extractions.all(), key=lambda e: (e.created_at, e.pk), reverse=True
        )
        courante = next((e for e in extractions if est_courante(e, piece)), None)
        en_attente = next(
            (
                e
                for e in extractions
                if e.statut in Extraction.STATUTS_OUVERTS and e.created_at >= limite
            ),
            None,
        )
        closes = [e for e in extractions if e.statut not in Extraction.STATUTS_OUVERTS]
        derniere = closes[0] if closes else None
        if en_attente is not None:
            etat = "en_cours"
        elif courante is not None:
            etat = "lue"
        elif derniere is not None and derniere.statut == Extraction.Statut.TERMINEE:
            etat = "obsolete"
        elif derniere is not None:
            etat = derniere.statut  # echec | ignoree
        else:
            etat = "non_lue"
        if derniere is courante or (
            courante is not None
            and derniere is not None
            and derniere.created_at < courante.created_at
        ):
            derniere = None
        motif = str(MOTIFS.get(derniere.code, derniere.code)) if derniere and derniere.code else ""
        if motif and derniere.code == "format_non_lu" and derniere.erreur:
            motif = f"{motif} ({derniere.erreur})"
        out.append(EtatLecture(piece, etat, courante, derniere, motif))
    return out
