"""Configuration gunicorn de production (KAN-23).

Valeurs ajustables par variables d'environnement (voir .env.example et docs/deploiement.md).
Le journal d'accès est en JSON, sans chaîne de requête (une recherche par nom ne doit jamais
apparaître dans les journaux), sans User-Agent ni Referer.
"""

import os

bind = os.environ.get("GUNICORN_BIND", "0.0.0.0:8000")  # noqa: S104 — réseau Docker interne
# Processus × fils : 3 × 4 convient à un serveur de 2 vCPU / 4 Go (outil interne, peu
# d'utilisateurs simultanés, requêtes parfois longues : exports, lecture de pièces).
workers = int(os.environ.get("WEB_CONCURRENCY", "3"))
threads = int(os.environ.get("GUNICORN_THREADS", "4"))
worker_class = "gthread"
timeout = int(os.environ.get("GUNICORN_TIMEOUT", "120"))
graceful_timeout = 30
keepalive = 5
# Recyclage périodique des processus (fuites mémoire éventuelles des bibliothèques PDF).
max_requests = int(os.environ.get("GUNICORN_MAX_REQUESTS", "1000"))
max_requests_jitter = 100
# Fichiers de pulsation en mémoire (système de fichiers du conteneur en lecture seule).
worker_tmp_dir = "/dev/shm"  # noqa: S108
# En-têtes X-Forwarded-* acceptés uniquement depuis le réseau Docker interne (Caddy), fixé
# explicitement dans docker-compose.prod.yml (MAFOA_SOUS_RESEAU). Django lit lui-même
# X-Forwarded-Proto (SECURE_PROXY_SSL_HEADER) ; Caddy l'écrase toujours.
forwarded_allow_ips = os.environ.get("GUNICORN_FORWARDED_ALLOW_IPS", "127.0.0.1")
limit_request_line = 8190
# Pas de socket de contrôle (gunicorn ≥ 24) : inutile ici, et le système de fichiers est en
# lecture seule.
control_socket_disable = True

accesslog = "-"
errorlog = "-"
loglevel = os.environ.get("GUNICORN_LOGLEVEL", "info")
access_log_format = (
    '{"time":"%(t)s","logger":"gunicorn.access","method":"%(m)s","path":"%(U)s",'
    '"status":"%(s)s","bytes":"%(B)s","duration_ms":"%(M)s"}'
)
