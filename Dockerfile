FROM python:3.13-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends git ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY dracor_resolver ./dracor_resolver

# OpenShift/OKD runs containers with a random UID in group 0: make the data folder
# writable for group 0 and give git a writable HOME.
RUN mkdir -p /data && chgrp -R 0 /data && chmod -R g=u /data
ENV DATA_DIR=/data \
    HOME=/tmp \
    INDEX_REPO=https://github.com/dracor-org/dracor-version-index.git \
    INDEX_BRANCH=main \
    PORT=8080 \
    PYTHONUNBUFFERED=1

USER 1001
EXPOSE 8080
CMD ["python", "-m", "dracor_resolver"]
