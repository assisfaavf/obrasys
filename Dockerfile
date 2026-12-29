FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

WORKDIR /app

RUN apt-get update && apt-get install -y \
    build-essential \
    libpq-dev \
    libreoffice-writer \
    libreoffice-core \
    libreoffice-common \
    fonts-dejavu \
    fonts-liberation \
    && rm -rf /var/lib/apt/lists/*

COPY app/requirements.txt /app/requirements.txt
RUN pip install --upgrade pip && pip install --no-cache-dir -r requirements.txt

COPY app/ /app/
COPY assets/ /assets/

EXPOSE 8000

CMD ["bash", "-lc", "attempts=0; until python manage.py migrate --noinput; do attempts=$((attempts + 1)); if [ \"$attempts\" -ge 30 ]; then echo 'Falha ao conectar/migrar banco apos 30 tentativas.'; exit 1; fi; echo 'Aguardando banco...'; sleep 2; done; python manage.py collectstatic --noinput; exec gunicorn config.wsgi:application --bind 0.0.0.0:${PORT:-8000} --workers ${GUNICORN_WORKERS:-3} --timeout ${GUNICORN_TIMEOUT:-120} --access-logfile - --error-logfile -"]
