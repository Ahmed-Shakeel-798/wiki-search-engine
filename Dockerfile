# The search app: FastAPI + the embedding model + the reranker.
# The same image also runs the one-off setup job (see docker-compose.yml, profile "app").
#
# Build:  docker compose --profile app build
# The database itself is the separate `db` service; nothing in here stores data.

# Pinned by digest, like the database image, so every build starts from the same base.
ARG BASE_IMAGE=python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
FROM ${BASE_IMAGE}

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    # Where Hugging Face keeps downloaded models (and, for the setup job, the dataset).
    HF_HOME=/opt/hf-cache

# Run as an ordinary user, not root.
RUN useradd --create-home --uid 1000 app \
    && mkdir -p /opt/hf-cache /app \
    && chown app:app /opt/hf-cache /app
WORKDIR /app

# 1. PyTorch, CPU-only build. The default PyTorch wheel bundles the GPU (CUDA) libraries,
#    about 2 GB we'd never use. Installed first, so requirements.txt finds it already there.
ARG TORCH_VERSION=2.15.0
RUN pip install --index-url https://download.pytorch.org/whl/cpu "torch==${TORCH_VERSION}"

# 2. The rest of the Python dependencies. Copied on their own, before the code, so editing
#    the code doesn't make Docker reinstall everything.
COPY requirements.txt .
RUN pip install -r requirements.txt

USER app

# 3. Bake both models into the image (pinned revisions from scripts/settings.py), so the
#    container never downloads them at runtime: faster start, works offline.
COPY --chown=app:app scripts/settings.py scripts/settings.py
RUN python -c "from scripts.settings import load_model, load_reranker; load_model(); load_reranker()"

# 4. The application code and the SQL the setup job applies.
COPY --chown=app:app app.py ./
COPY --chown=app:app static/ static/
COPY --chown=app:app scripts/ scripts/
COPY --chown=app:app db/schema.sql db/schema.sql
COPY --chown=app:app db/app/ db/app/

EXPOSE 8000
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "8000"]
