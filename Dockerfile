FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

# Install Deno (yt-dlp's native zero-config JS runtime for YouTube EJS challenges)
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno

# Install system dependencies:
#   ffmpeg          — audio transcoding
#   libopus0/dev    — Opus codec required by discord.py voice
#   libsodium-dev   — required by PyNaCl (Discord voice encryption)
#   nodejs          — fallback JS runtime for yt-dlp
#   ca-certificates — TLS verification for streams & remote components
#   build-essential — C compiler for native Python packages
#   curl            — healthcheck
RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    libopus0 \
    libopus-dev \
    libsodium-dev \
    nodejs \
    ca-certificates \
    build-essential \
    curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Install Python deps first (layer caching)
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Copy source
COPY . .

# Create data directory
RUN mkdir -p data logs

# Non-root user for security
RUN useradd -m -u 1001 botuser && chown -R botuser:botuser /app
USER botuser

EXPOSE 8080

CMD ["python", "main.py"]
