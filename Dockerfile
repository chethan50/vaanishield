# VaaniShield: one image, two services (API and web UI), chosen by the start command.
#   API:  /app/deploy/start-api.sh   (FastAPI + uvicorn, needs the persistent disk)
#   Web:  /app/deploy/start-web.sh   (Streamlit)

FROM python:3.11-slim AS base

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# libsndfile reads uploaded audio; curl fetches the Voice ID model and runs health checks.
RUN apt-get update \
    && apt-get install -y --no-install-recommends libsndfile1 curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

# Voice ID speaker model (WeSpeaker ResNet34, Apache-2.0), pinned by checksum.
ARG SPEAKER_MODEL_URL=https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM/resolve/main/voxceleb_resnet34_LM.onnx
ARG SPEAKER_MODEL_SHA256=7bb2f06e9df17cdf1ef14ee8a15ab08ed28e8d0ef5054ee135741560df2ec068
RUN mkdir -p models/speaker \
    && curl -fsSL --retry 3 -o models/speaker/voxceleb_resnet34_LM.onnx "$SPEAKER_MODEL_URL" \
    && echo "$SPEAKER_MODEL_SHA256  models/speaker/voxceleb_resnet34_LM.onnx" | sha256sum -c -

COPY . .

# Run as an unprivileged user; /var/data is the persistent disk for the database.
RUN useradd --create-home --uid 10001 vaani \
    && mkdir -p /var/data data/audio logs \
    && chown -R vaani:vaani /app /var/data \
    && chmod +x deploy/*.sh
USER vaani

ENV VAANISHIELD_ENV=production \
    VAANISHIELD_DEMO_DB_PATH=/var/data/vaanishield.db \
    VAANISHIELD_DOCUMENT_ROOT=/var/data/kyc_documents \
    VAANISHIELD_TRUSTED_PROXY_HOPS=1 \
    VAANISHIELD_AGENT_LATENCY_LOG=off \
    STREAMLIT_BROWSER_GATHER_USAGE_STATS=false \
    STREAMLIT_SERVER_HEADLESS=true

EXPOSE 8000 8501
CMD ["/app/deploy/start-api.sh"]
