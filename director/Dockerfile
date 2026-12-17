FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY director/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Komplettes Repo ins Image (Config-first): config/ liegt unter /app/config.
# Die .dockerignore haelt .env und Laufzeitdaten draussen; compose mountet
# ./config zusaetzlich read-only ueber die Baked-Version (live Editierbarkeit).
# Stimme: S2 Pro auf vm-intelligence (:8083, speaker_ref per Request);
# kein Stimmen-Download im Image.
COPY . .

WORKDIR /app/director

CMD ["python", "-m", "src.main"]
