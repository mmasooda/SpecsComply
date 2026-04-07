FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends gcc libpq-dev curl poppler-utils \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt \
    && pip install --no-cache-dir \
       "psycopg[binary]>=3.1" "psycopg_pool>=3.1" "neo4j>=5.0" "minio>=7.2" \
       "python-jose[cryptography]>=3.3" "passlib[bcrypt]" "bcrypt==4.0.1" \
       "python-multipart" "aiosmtplib" "httpx" "openpyxl" "paramiko" \
       "pypdf>=4.0" "reportlab>=4.0"

COPY . /app
RUN pip install -e .

HEALTHCHECK --interval=30s --timeout=5s --retries=3 \
    CMD curl -f http://localhost:8080/api/health || exit 1

EXPOSE 8080

CMD ["uvicorn", "simplex_compliance.api.server:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "2"]
