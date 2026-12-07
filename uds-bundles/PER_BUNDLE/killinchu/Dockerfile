# Copyright 2026 SZL Holdings — SPDX-License-Identifier: Apache-2.0
# killinchu UDS runtime image. Derived from HF Space pattern at
# killinchu_build/push_payload/ (Dockerfile+serve.py+drones_db.json).
# ADDITIVE: k8s/Zarf build target only.
FROM python:3.15-slim@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PORT=8080
WORKDIR /app
RUN pip install --no-cache-dir "fastapi==0.111.0" "uvicorn[standard]==0.30.1"
COPY serve.py ./serve.py
COPY drones_db.json ./drones_db.json
EXPOSE 8080
RUN useradd -u 65532 -m killinchu
USER 65532
HEALTHCHECK --interval=15s --timeout=3s --retries=5 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/killinchu/healthz').status==200 else 1)"
CMD ["uvicorn", "serve:app", "--host", "0.0.0.0", "--port", "8080"]
