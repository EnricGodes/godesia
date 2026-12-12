# Imagen del contenedor godesia-jobs. Contexto de construcción: la raíz del repo
# (wrangler.jsonc → image_build_context "../.."); qué entra lo decide Dockerfile.dockerignore.
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 GODESIA_ROOT=/app
WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r requirements.txt fpdf2 staticmap
COPY backend /app/backend
COPY scripts /app/scripts
COPY frontend /app/frontend
COPY data/ /app/data/
COPY cloudflare/godesia/runtime/replica.py cloudflare/godesia-jobs/container/ /app/container/
EXPOSE 8080
CMD ["python", "/app/container/main.py"]
