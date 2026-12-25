FROM python:3.12-slim

ARG GIT_SHA=unknown
ARG VERSION=dev
LABEL org.opencontainers.image.title="ClipQR signaling" \
      org.opencontainers.image.revision=$GIT_SHA \
      org.opencontainers.image.version=$VERSION \
      org.opencontainers.image.source="https://github.com/Phil27-gotchu/Clip_qr"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CLIPQR_BUILD=$GIT_SHA

WORKDIR /app

COPY signaling/requirements.txt /app/signaling/requirements.txt
RUN pip install --no-cache-dir -r /app/signaling/requirements.txt

COPY signaling/server.py /app/signaling/server.py
COPY mobile/index.html mobile/app.js mobile/style.css mobile/hash.js mobile/check.html mobile/check.js /app/mobile/

RUN useradd --system --no-create-home appuser
USER appuser

EXPOSE 8080

CMD ["python", "-B", "/app/signaling/server.py", "--behind-tls-proxy", "--host", "0.0.0.0", "--port", "8080", "--mobile-dir", "/app/mobile"]
