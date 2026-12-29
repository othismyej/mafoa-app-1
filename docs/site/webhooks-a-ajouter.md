# Webhooks à ajouter au site (KAN-28) — à transmettre au développeur du site

L'application interne Mafoa AI sait recevoir, depuis KAN-28, une notification signée du site à
chaque dépôt ou modification de candidature. Ce document décrit **exactement** ce que le site
doit envoyer. Sans webhook, l'application se synchronise quand même toutes les 15 minutes (et
complètement une fois par jour) : les webhooks ne font que réduire le délai à quelques secondes.

Spécification côté application : `docs/specs/KAN-28-webhooks-rattrapage.md`.

## 1. Principe

1. Une candidature (concours ou offre) est créée, modifiée ou supprimée, ou un profil candidat
   (CVthèque) est modifié.
2. **Après validation de la transaction** (`transaction.on_commit`), le site met en file une
   tâche Celery qui envoie un `POST` signé à l'application.
3. L'application vérifie la signature, l'horodatage et l'identifiant d'événement, répond tout de
   suite (202), puis relit elle-même les données (base en lecture seule ou API) quelques secondes
   plus tard.

Le webhook ne transporte **aucune donnée personnelle** : seulement un identifiant d'événement, un
type et l'identifiant de l'objet. Toute autre clé dans le corps est refusée (400).

## 2. Format exact de la requête

```
POST https://<domaine de l'application>/integrations/webhooks/site/
Content-Type: application/json
X-Mafoa-Timestamp: 1767000000
X-Mafoa-Signature: v1=5f0c…(64 caractères hexadécimaux)

{"event_id":"8c0b7d4e-2f61-4c1e-9a53-0d7f3c2b1a90","type":"candidature.created","object_id":"CA-3f2a…"}
```

| Élément | Règle |
|---|---|
| URL | toujours en `https://` (une redirection transformerait le POST en GET) ; ne pas suivre les redirections |
| `Content-Type` | `application/json` (sinon 415) |
| Taille du corps | 16 Kio au plus (sinon 413) ; `Content-Length` obligatoire |
| `X-Mafoa-Timestamp` | heure d'envoi en **secondes Unix** (UTC), recalculée à **chaque tentative** ; refusée au-delà de ± 5 min |
| `X-Mafoa-Signature` | `v1=<hex>` ; plusieurs valeurs séparées par des virgules admises (rotation) |
| `event_id` | UUID **généré une fois par événement** et **réutilisé à chaque nouvelle tentative** (anti-rejeu : un même `event_id` n'est traité qu'une fois, les renvois reçoivent 200) |
| `type` | un des types ci-dessous (sinon 400) |
| `object_id` | identifiant de l'objet, au format ci-dessous ; **obligatoire** pour tout type sauf `ping` (sinon 400) |

### Types d'événements et identifiants

| Événement sur le site | `type` | `object_id` |
|---|---|---|
| `ConcourApplication` créée | `candidature.created` | `CA-<uuid de la candidature>` |
| `ConcourApplication` modifiée (snapshot, documents) | `candidature.updated` | `CA-<uuid>` |
| `ConcourApplication` supprimée | `candidature.deleted` | `CA-<uuid>` |
| `JobApplication` créée | `candidature.created` | `JA-<id>` |
| `JobApplication` modifiée | `candidature.updated` | `JA-<id>` |
| `JobApplication` supprimée | `candidature.deleted` | `JA-<id>` |
| `CandidateProfile` modifié (dont CV remplacé) | `candidat.updated` | `U-<id du compte>` (`user_id`, pas l'id du profil) |
| Test de configuration | `ping` | — |

`piece.created` et `piece.updated` sont aussi admis (`object_id` = identifiant de la pièce) si le
site sait distinguer un changement de document ; ce n'est pas nécessaire.

### Calcul de la signature

```
message   = "<X-Mafoa-Timestamp>" + "." + <corps brut, octets exacts envoyés>
signature = hex( HMAC-SHA256( clé = secret partagé (UTF-8), message ) )
en-tête   = "v1=" + signature
```

Signer **les octets exacts** envoyés (sérialiser le JSON une seule fois, puis signer et envoyer
cette même chaîne d'octets).

### Réponses de l'application

| Code | Signification | Le site doit… |
|---|---|---|
| 202 | accepté, synchronisation programmée | rien |
| 200 | déjà reçu (même `event_id`) | rien (ne plus renvoyer) |
| 400, 401, 405, 411, 413, 415 | requête refusée (format, signature, horodatage) | **ne pas** renvoyer ; journaliser le code et corriger la configuration |
| 404 | webhooks désactivés côté application (aucun secret configuré) | ne pas renvoyer |
| 429, 5xx, délai dépassé, erreur réseau | indisponibilité passagère | renvoyer plus tard (même `event_id`, nouvel horodatage) |

Le corps de réponse ne contient jamais de détail (`{"statut": "accepte"}` ou `{"statut":
"refuse"}`).

## 3. Secret partagé

- Généré par Mafoa : `python -c "import secrets; print(secrets.token_urlsafe(48))"` (32 octets
  minimum), transmis par un canal sûr, **jamais** dans un dépôt Git.
- Côté site : variable d'environnement `MAFOA_WEBHOOK_SECRET` ; côté application :
  `SITE_WEBHOOK_SECRET`.
- **Rotation** : Mafoa place le nouveau secret dans `SITE_WEBHOOK_SECRET` et l'ancien dans
  `SITE_WEBHOOK_SECRET_PRECEDENT` (les deux sont acceptés), puis le site bascule sur le nouveau ;
  Mafoa retire ensuite l'ancien. Le site peut aussi envoyer deux signatures pendant la bascule
  (`v1=<ancien>,v1=<nouveau>`).

## 4. Exemple de code Django côté site

Fichier proposé : `mafoa_webhooks.py` dans une application du site (par exemple `concours`),
chargé depuis `AppConfig.ready()` (`from . import mafoa_webhooks  # noqa`). Le site dispose déjà
de Celery + Redis et de `requests`.

```python
"""Notification de l'application interne Mafoa AI (webhooks signés, sans donnée personnelle)."""

import hashlib
import hmac
import json
import logging
import time
import uuid

import requests
from celery import shared_task
from django.conf import settings
from django.db import transaction
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from concours.models import ConcourApplication
from condidat.models import CandidateProfile
from job_offer.models import JobApplication

logger = logging.getLogger(__name__)

# settings.py du site :
#   MAFOA_WEBHOOK_URL = env("MAFOA_WEBHOOK_URL", default="")   # https://<domaine>/integrations/webhooks/site/
#   MAFOA_WEBHOOK_SECRET = env("MAFOA_WEBHOOK_SECRET", default="")
DELAIS = (3, 5)  # connexion, lecture (secondes)
CODES_DEFINITIFS = {200, 202, 400, 401, 404, 405, 411, 413, 415}


def signer(secret: str, horodatage: str, corps: bytes) -> str:
    message = horodatage.encode("ascii") + b"." + corps
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


@shared_task(bind=True, max_retries=6, acks_late=True, ignore_result=True)
def envoyer_webhook_mafoa(self, event_id: str, type_: str, object_id: str | None) -> None:
    url, secret = settings.MAFOA_WEBHOOK_URL, settings.MAFOA_WEBHOOK_SECRET
    if not url or not secret:
        return  # webhooks non configurés : l'application se synchronise toute seule
    donnees = {"event_id": event_id, "type": type_}
    if object_id:
        donnees["object_id"] = object_id
    corps = json.dumps(donnees, separators=(",", ":")).encode("utf-8")
    horodatage = str(int(time.time()))  # recalculé à chaque tentative
    en_tetes = {
        "Content-Type": "application/json",
        "X-Mafoa-Timestamp": horodatage,
        "X-Mafoa-Signature": "v1=" + signer(secret, horodatage, corps),
    }
    try:
        reponse = requests.post(
            url, data=corps, headers=en_tetes, timeout=DELAIS, allow_redirects=False
        )
    except requests.RequestException as exc:
        # Même event_id à chaque tentative : 30 s, 1 min, 2 min… (au-delà, le rattrapage
        # toutes les 15 min de l'application prend le relais).
        raise self.retry(exc=exc, countdown=30 * 2**self.request.retries) from None
    if reponse.status_code in CODES_DEFINITIFS:
        if reponse.status_code >= 400:
            logger.warning(
                "Webhook Mafoa refusé (%s) : vérifier la configuration", reponse.status_code
            )
        return
    raise self.retry(countdown=30 * 2**self.request.retries)  # 429, 5xx


def notifier(type_: str, object_id: str | None) -> None:
    """À appeler dans une transaction : l'envoi part après validation (jamais avant que la
    donnée soit lisible par l'application)."""
    event_id = str(uuid.uuid4())
    transaction.on_commit(lambda: envoyer_webhook_mafoa.delay(event_id, type_, object_id))


@receiver(post_save, sender=ConcourApplication, dispatch_uid="mafoa_concour_application_save")
def _candidature_concours(sender, instance, created, raw=False, **kwargs):
    if not raw:  # pas pendant un loaddata
        notifier("candidature.created" if created else "candidature.updated", f"CA-{instance.pk}")


@receiver(post_delete, sender=ConcourApplication, dispatch_uid="mafoa_concour_application_del")
def _candidature_concours_supprimee(sender, instance, **kwargs):
    notifier("candidature.deleted", f"CA-{instance.pk}")


@receiver(post_save, sender=JobApplication, dispatch_uid="mafoa_job_application_save")
def _candidature_offre(sender, instance, created, raw=False, **kwargs):
    if not raw:
        notifier("candidature.created" if created else "candidature.updated", f"JA-{instance.pk}")


@receiver(post_delete, sender=JobApplication, dispatch_uid="mafoa_job_application_del")
def _candidature_offre_supprimee(sender, instance, **kwargs):
    notifier("candidature.deleted", f"JA-{instance.pk}")


@receiver(post_save, sender=CandidateProfile, dispatch_uid="mafoa_candidate_profile_save")
def _profil(sender, instance, created, raw=False, **kwargs):
    if not raw and not created:  # profil créé vide à l'inscription : rien à signaler
        notifier("candidat.updated", f"U-{instance.user_id}")
```

Points d'attention :

- **Jamais** de nom, e-mail, téléphone, CIN, date de naissance, nom de fichier ni URL de document
  dans le corps : l'application relit elle-même les données.
- Hors d'une transaction (`ATOMIC_REQUESTS` désactivé, script), `transaction.on_commit` exécute la
  fonction immédiatement : comportement correct.
- Sans Celery, remplacer `envoyer_webhook_mafoa.delay(...)` par un appel direct
  `envoyer_webhook_mafoa.run(...)` dans `on_commit` est acceptable (délai court, une tentative),
  le rattrapage couvrant les échecs ; ne jamais bloquer la réponse au candidat plus de quelques
  secondes.
- `bulk_create`, `update()` et les modifications SQL directes n'émettent pas de signal : elles
  seront vues par le rattrapage.

## 5. Tester la configuration

Avec le secret dans `MAFOA_WEBHOOK_SECRET`, depuis le shell Django du site :

```python
from concours.mafoa_webhooks import envoyer_webhook_mafoa
import uuid

envoyer_webhook_mafoa.run(str(uuid.uuid4()), "ping", None)
```

Côté application, `python manage.py etat_synchronisation` affiche « Dernier webhook accepté »
(type `ping`) ; un refus apparaît avec son motif (`signature_invalide`,
`horodatage_hors_fenetre`…). Vérifier aussi que l'horloge du serveur du site est synchronisée
(NTP).
