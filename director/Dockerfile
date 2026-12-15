FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Rueckfall-Stimme (Piper en_US-ryan-high; Stationsprache Englisch);
# TTS_ENGINE in der .env entscheidet, ob sie genutzt wird.
RUN mkdir -p /voices \
    && wget -q -O /voices/en_US-ryan-high.onnx \
       "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/ryan/high/en_US-ryan-high.onnx" \
    && wget -q -O /voices/en_US-ryan-high.onnx.json \
       "https://huggingface.co/rhasspy/piper-voices/resolve/main/en/en_US/ryan/high/en_US-ryan-high.onnx.json"

COPY . .

CMD ["python", "-m", "src.main"]
