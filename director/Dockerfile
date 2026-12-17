FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Stimme: S2 Pro auf vm-intelligence (:8083, speaker_ref per Request).
# Kein Stimmen-Download im Image (Piper-Rueckfall waere ein Volume;
# wget fehlt ohnehin im slim-Image).

COPY . .

CMD ["python", "-m", "src.main"]
