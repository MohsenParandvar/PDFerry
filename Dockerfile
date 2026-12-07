# PDFerry Phase-7 optional layout-preserving build.
# This Dockerfile is scaffolding only; nothing here is run/pulling images in this sandbox.
FROM python:3.11-slim

WORKDIR /app

# WeasyPrint system deps + fonts (packages installed at *build time*, not image pulls in sandbox)
RUN apt-get update && apt-get install -y --no-install-recommends \
    libpango-1.0-0 libpangocairo-1.0-0 libcairo2 libgdk-pixbuf-2.0-0 \
    libffi-dev shared-mime-info fonts-dejavu-core fonts-freefont-ttf \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml README.md ./
COPY src ./src
COPY config ./config
COPY fonts ./fonts
RUN pip install --no-cache-dir -e .

ENTRYPOINT ["pdferry"]
CMD ["--help"]
