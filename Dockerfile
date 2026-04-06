FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY polyarb ./polyarb
COPY README.md METRICS.md ./

WORKDIR /app/polyarb

EXPOSE 8050

CMD ["python", "app.py", "--live"]
