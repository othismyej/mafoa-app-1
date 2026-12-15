"""KAN-46, règle 4 : réécriture des ``source_id`` hérités de la fixture au format du site.

Les fonctions de correspondance sont **recopiées et figées** ici (une évolution ultérieure de
``integrations/site_source/identifiants.py`` ne change pas cette migration). Seuls les formats
de l'ancienne fixture sont traités (Q11) ; tout autre identifiant reste tel quel et sera bloqué
par le garde-fou de la synchronisation (règle 5). Chaque réécriture est inscrite dans
``IdentifiantHerite`` pour une annulation à l'identique. Aucune entrée d'audit (opération
technique).
"""

import hashlib
import re
import unicodedata
import uuid

from django.db import migrations

ESPACE_FIXTURE = uuid.UUID("6f1c2b4e-8d3a-5f70-9a1e-46a2b0c0f1d5")
DECALAGE_PROFIL = 900000
TYPES_PIECE = ("cv", "diplome", "attestation_travail", "lettre", "dossier", "autre")


def _normalize_text(value):
    value = unicodedata.normalize("NFKD", value or "")
    value = "".join(c for c in value if not unicodedata.combining(c))
    value = re.sub(r"[^a-z0-9+]+", " ", value.lower())
    return re.sub(r"\s+", " ", value).strip()


def _uuid(ancien):
    return str(uuid.uuid5(ESPACE_FIXTURE, ancien))


def _organisation(org):
    if not re.fullmatch(r"ORG-[A-Za-z0-9-]+", org.source_id):
        return None
    if org.type == "prive":
        return "OP-" + hashlib.sha256(_normalize_text(org.nom).encode()).hexdigest()[:16]
    return f"ET-{_uuid(org.source_id)}"


def _prefixe_uuid(motif, prefixe):
    def conv(obj):
        if re.fullmatch(motif, obj.source_id):
            return f"{prefixe}-{_uuid(obj.source_id)}"
        return None

    return conv


def _entier(motif, prefixe, decalage=0):
    def conv(obj):
        m = re.fullmatch(motif, obj.source_id)
        return f"{prefixe}-{decalage + int(m.group(1))}" if m else None

    return conv


def _candidature(c):
    if m := re.fullmatch(r"A-(\d+)", c.source_id):
        if c.type == "offre":
            return f"JA-{int(m.group(1))}"
        if c.type == "concours":
            return f"CA-{_uuid(c.source_id)}"
        return None
    if m := re.fullmatch(r"SP-(\d+)", c.source_id):
        return f"CP-{DECALAGE_PROFIL + int(m.group(1))}" if c.type == "spontanee" else None
    return None


def _piece(p):
    m = re.fullmatch(r"F-((?:A|SP)-\d+)-([a-z_]+)", p.source_id)
    if not m or m.group(2) not in TYPES_PIECE:
        return None
    cand = p.candidature.source_id
    if not re.fullmatch(r"(CA-[0-9a-f-]{36}|JA-\d+|CP-\d+)", cand or ""):
        return None
    return f"{cand}-ancien-{p.type}"


ETAPES = (
    ("Organisation", _organisation),
    ("Concours", _prefixe_uuid(r"C-[A-Za-z0-9-]+", "CB")),
    ("PosteConcours", _prefixe_uuid(r"P-[A-Za-z0-9-]+", "PC")),
    ("OffreEmploi", _entier(r"J-(\d+)", "JO")),
    ("Candidat", _entier(r"U-(\d+)", "U")),
    ("Candidature", _candidature),
    ("Piece", _piece),  # après les candidatures : dérivé de leur nouvel identifiant
)


def reecrire(apps, schema_editor):
    Herite = apps.get_model("recruitment", "IdentifiantHerite")
    for nom_modele, conv in ETAPES:
        Model = apps.get_model("recruitment", nom_modele)
        qs = Model.objects.exclude(source_id="")
        if nom_modele == "Piece":
            qs = qs.select_related("candidature")
        utilises = set(Model.objects.exclude(source_id="").values_list("source_id", flat=True))
        for obj in qs.order_by("pk"):
            nouveau = conv(obj)
            if not nouveau or nouveau == obj.source_id or nouveau in utilises:
                continue  # non reconnu ou collision : laissé au garde-fou (règle 5)
            Herite.objects.create(
                modele=nom_modele, objet_id=obj.pk, ancien=obj.source_id, nouveau=nouveau
            )
            utilises.add(nouveau)
            Model.objects.filter(pk=obj.pk).update(source_id=nouveau)


def restaurer(apps, schema_editor):
    Herite = apps.get_model("recruitment", "IdentifiantHerite")
    for nom_modele, _conv in reversed(ETAPES):
        Model = apps.get_model("recruitment", nom_modele)
        for h in Herite.objects.filter(modele=nom_modele).order_by("pk"):
            Model.objects.filter(pk=h.objet_id, source_id=h.nouveau).update(source_id=h.ancien)
    Herite.objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [("recruitment", "0006_kan46_referentiels_dates_etapes")]

    operations = [migrations.RunPython(reecrire, restaurer)]
