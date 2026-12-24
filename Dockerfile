FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates \
        libheif1 \
        libimage-exiftool-perl \
        rclone \
        tzdata \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY pyproject.toml README.md* ./
COPY src/ ./src/

RUN pip install --upgrade pip \
    && pip install .

# Standard mount points
RUN mkdir -p /config /data /staging /photos /dupes_review

ENTRYPOINT ["gphotos-takeout-sync"]
CMD ["daemon"]
