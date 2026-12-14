# Backend container for Cloud Run. Built from the repository root so it can include
# both the backend and Waleed's earth_engine package.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app

COPY backend/requirements.txt .
RUN pip install -r requirements.txt

COPY earth_engine/ ./earth_engine/
COPY backend/main.py backend/persistence.py ./

# Security: run as a normal user, not root
RUN useradd --create-home appuser
USER appuser

# Cloud Run tells the container which port to use in $PORT
CMD exec uvicorn main:app --host 0.0.0.0 --port ${PORT:-8080}
