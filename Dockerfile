FROM denoland/deno:bin AS deno

FROM python:3.11-slim
COPY --from=deno /deno /usr/local/bin/deno
RUN deno --version

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg libopus0 libffi-dev libnacl-dev python3-dev ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt ./requirements.txt
RUN python -m pip install --no-cache-dir --upgrade pip \
    && python -m pip install --no-cache-dir -r requirements.txt

COPY . .
CMD ["python", "bot.py"]
