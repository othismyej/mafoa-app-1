# syntax=docker/dockerfile:1
#
# Étapes :
#   css   : compile le CSS Tailwind (Node, uniquement à la construction) ;
#   runtime : image Python + bibliothèques système de WeasyPrint (PDF, KAN-49) ;
#   deps  : dépendances Python (uv) dans /opt/venv ;
#   dev   : image de développement (docker-compose.yml : code monté, dépendances de dev) ;
#   build : code, CSS compilé, traductions compilées, collectstatic (manifeste WhiteNoise) ;
#   prod  : image finale (défaut) — sans uv, sans Node, sans gettext, utilisateur non root.
#
# Production : docker build --target prod -t mafoa-ai .
# Aucun secret dans l'image : les valeurs ci-dessous sont factices et ne servent qu'à
# collectstatic, qui n'ouvre ni base, ni Redis.

ARG PYTHON_IMAGE=python:3.12-slim-bookworm
ARG NODE_IMAGE=node:22-bookworm-slim

# --- CSS Tailwind --------------------------------------------------------------
FROM ${NODE_IMAGE} AS css
WORKDIR /src
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund
# Sources lues par Tailwind (tailwind.config.js, « content ») et feuille d'entrée.
COPY tailwind.config.js ./
COPY frontend ./frontend
COPY templates ./templates
COPY apps ./apps
COPY static/js ./static/js
RUN npm run build:css

# --- Bibliothèques système (WeasyPrint : listes et courriers PDF, KAN-49) ---------
# Pango (mise en page du texte), HarfBuzz-Subset (sous-ensembles de polices) et une police de
# repli (DejaVu) pour les caractères absents des polices auto-hébergées.
FROM ${PYTHON_IMAGE} AS runtime
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz-subset0 fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

# --- Dépendances Python ----------------------------------------------------------
FROM runtime AS deps
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH"
RUN pip install --no-cache-dir uv==0.11.32
WORKDIR /app
COPY pyproject.toml uv.lock ./
ARG UV_SYNC_ARGS="--frozen --no-dev"
RUN uv sync ${UV_SYNC_ARGS} --no-install-project

# --- Développement (docker-compose.yml) -----------------------------------------
FROM deps AS dev
COPY . .
EXPOSE 8000
CMD ["python", "manage.py", "runserver", "0.0.0.0:8000"]

# --- Construction des fichiers de production --------------------------------------
FROM deps AS build
RUN apt-get update \
    && apt-get install -y --no-install-recommends gettext \
    && rm -rf /var/lib/apt/lists/*
COPY . .
COPY --from=css /src/static/css/app.css ./static/css/app.css
# Valeurs factices limitées à cette commande (jamais dans l'environnement de l'image).
RUN export DJANGO_SETTINGS_MODULE=config.settings.prod \
        DJANGO_SECRET_KEY=build-only-not-a-secret \
        DJANGO_ALLOWED_HOSTS=build.invalid \
        DATABASE_URL=sqlite:///:memory: \
        REDIS_URL=redis://:build-only@build.invalid:6379/0 \
        MFA_ENCRYPTION_KEY=Y29sbGVjdHN0YXRpYy1vbmx5LW5vdC1hLXNlY3JldCE= \
        CONSERVATION_EXCLUSION_CLE=build-only-not-a-secret-build-only-not-a-secret \
    && python manage.py compilemessages --ignore=.venv --ignore=node_modules \
    && python manage.py collectstatic --noinput \
    && rm -rf .git .github node_modules tests docs frontend package.json package-lock.json \
        tailwind.config.js .env* docker-compose*.yml deploy

# --- Image de production ------------------------------------------------------------
FROM runtime AS prod
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    DJANGO_SETTINGS_MODULE=config.settings.prod \
    XDG_CACHE_HOME=/tmp/.cache
RUN useradd --create-home --uid 1000 --shell /usr/sbin/nologin mafoa
WORKDIR /app
COPY --from=deps /opt/venv /opt/venv
COPY --from=build --chown=root:root /app /app
USER mafoa
EXPOSE 8000
# Sonde locale (sans nom de domaine ni HTTPS) : /sante/ contrôle la base et Redis.
HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --retries=3 \
    CMD ["python", "-c", "import sys,urllib.request as u; sys.exit(0 if u.urlopen('http://127.0.0.1:8000/sante/', timeout=8).status == 200 else 1)"]
CMD ["gunicorn", "--config", "config/gunicorn.conf.py", "config.wsgi:application"]
