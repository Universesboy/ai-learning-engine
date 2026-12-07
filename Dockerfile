# Cloud image for Cloudflare Containers (also runs anywhere Docker runs). See deploy/cloudflare/README.md.
# The disk of a Cloudflare container is wiped every time it sleeps, so the entrypoint restores engine.db
# (Litestream) and the book files (rclone) from R2 on start, and keeps both copied back while it runs.
# BASE is only overridden for local builds behind a TLS-intercepting proxy.
ARG BASE=python:3.11-slim
FROM litestream/litestream:0.5.18 AS litestream
FROM rclone/rclone:1.76.0 AS rclone
# Static ffmpeg (one ~80 MB file, includes libmp3lame) instead of apt's ffmpeg, which pulls ~470 MB of libraries
# into one layer that timed out on push to registry.cloudflare.com. Copied late so the big layers above stay cached.
FROM mwader/static-ffmpeg:9.1 AS ffmpeg

FROM ${BASE}
ENV PYTHONUTF8=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 \
    ENGINE_DATA=/data FASTEMBED_CACHE=/opt/models
RUN apt-get update && apt-get install -y --no-install-recommends tini ca-certificates libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
# Bake the models into the image: a cold start must not download 1 GB from Hugging Face.
RUN python -c "from fastembed import TextEmbedding; TextEmbedding('Qwen/Qwen3-Embedding-0.6B-Q', cache_dir='/opt/models')"
# OCR is optional in the app (scanned pages only), so a failed warm-up must not fail the build.
RUN python -c "from rapidocr import RapidOCR; RapidOCR()" || echo "rapidocr warm-up skipped"
COPY --from=litestream /usr/local/bin/litestream /usr/local/bin/litestream
COPY --from=rclone /usr/local/bin/rclone /usr/local/bin/rclone
COPY --from=ffmpeg /ffmpeg /usr/local/bin/ffmpeg
COPY deploy/container/litestream.yml /etc/litestream.yml
COPY deploy/container/rclone-pull.txt /etc/rclone-pull.txt
COPY deploy/container/entrypoint.sh deploy/container/fastdb.py /usr/local/bin/
COPY lengine lengine
# Strip Windows line endings in case the repository was checked out with CRLF.
RUN sed -i 's/\r$//' /usr/local/bin/entrypoint.sh /usr/local/bin/fastdb.py /etc/litestream.yml /etc/rclone-pull.txt \
    && chmod +x /usr/local/bin/entrypoint.sh
EXPOSE 8000
ENTRYPOINT ["tini", "--", "/usr/local/bin/entrypoint.sh"]
CMD ["serve"]
