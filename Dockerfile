# syntax=docker/dockerfile:1.7
# Pin the base image by digest once chosen (Dependabot's docker ecosystem keeps it fresh):
#   FROM python:3.12-slim@sha256:<digest>
FROM python:3.13-slim AS builder
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1
WORKDIR /build
RUN python -m venv /opt/venv
ENV PATH=/opt/venv/bin:$PATH
COPY requirements.txt .
# --require-hashes: every wheel is verified against the lock file (supply-chain integrity)
RUN pip install --require-hashes -r requirements.txt

FROM python:3.13-slim AS runtime
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home --shell /usr/sbin/nologin app
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /srv
COPY --from=builder /opt/venv /opt/venv
COPY alembic.ini ./
COPY migrations ./migrations
COPY app ./app
USER 10001:10001
EXPOSE 8000
# One image, three entrypoints (set by the manifests in tbd-platform-infrastructure):
#   API (default)          uvicorn app.main:app
#   CronJob                python -m app.scheduler.cot_job
#   Argo CD PreSync hook   alembic upgrade head
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
