FROM python:3.12-slim
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg ca-certificates && rm -rf /var/lib/apt/lists/*
COPY . .
RUN pip install --no-cache-dir h2==4.2.0 cryptography openai websocket-client onnxruntime numpy
RUN python -c "import urllib.request; urllib.request.urlretrieve('https://raw.githubusercontent.com/snakers4/silero-vad/60b7ffa243625ebdc1070275a29f18c87843786a/src/silero_vad/data/silero_vad.onnx','server/silero_vad.onnx')"
RUN python -m py_compile server/imagix_openai.py
CMD ["python","-u","server/imagix_openai.py"]
