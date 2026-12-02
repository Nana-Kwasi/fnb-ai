FROM python:3.12-slim

LABEL org.opencontainers.image.version="1.0.5"

WORKDIR /app
ENV PYTHONPATH=/app
ENV PYTHONUNBUFFERED=1
ENV PIP_DISABLE_PIP_VERSION_CHECK=1
ENV PIP_NO_CACHE_DIR=1
ENV PIP_DEFAULT_TIMEOUT=120

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential libpq-dev \
    && rm -rf /var/lib/apt/lists/*

# Optional feature sets, off by default. Build with
#   --build-arg EXTRAS="requirements-embeddings.txt"
# to include the knowledge-base encoder (adds ~400 MB of torch), or
#   --build-arg EXTRAS="requirements-local-llm.txt"
# to run the care model from a local GGUF. A hosted model needs neither.
ARG EXTRAS=""

COPY requirements.txt requirements-embeddings.txt requirements-local-llm.txt ./
RUN pip install --retries 5 --timeout 120 -r requirements.txt \
    && if [ -n "$EXTRAS" ]; then pip install --retries 5 --timeout 120 -r $EXTRAS; fi
COPY . .
# Bundle trained ML model artifacts at /models so fraud_engine (which resolves
# repo_root()/models/fraud -> /models/fraud inside the image) can load them.
#
# 13 MB of joblib and LightGBM text files. The 4.1 GB GGUF is deliberately not in this build
# context — a local language model is a developer convenience, not something an image should
# carry to production.
COPY models /models
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
