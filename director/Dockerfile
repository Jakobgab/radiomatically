FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Rückfall-Stimme (Piper thorsten-high) direkt ins Image; TTS_ENGINE in der
# .env entscheidet, ob sie genutzt wird.
RUN mkdir -p /voices \
    && wget -q -O /voices/de_DE-thorsten-high.onnx \
       "https://huggingface.co/rhasspy/piper-voices/resolve/main/de/de_DE/thorsten/high/de_DE-thorsten-high.onnx" \
    && wget -q -O /voices/de_DE-thorsten-high.onnx.json \
       "https://huggingface.co/rhasspy/piper-voices/resolve/main/de/de_DE/thorsten/high/de_DE-thorsten-high.onnx.json"

COPY . .

CMD ["python", "-m", "src.main"]
