FROM python:3.12-slim

COPY --from=denoland/deno:bin-2.9.9 /deno /usr/local/bin/deno
RUN chmod +x /usr/local/bin/deno

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY bot.py .

EXPOSE 10000

CMD ["python", "bot.py"]
