FROM python:3.12-slim
WORKDIR /app

# Create non-root user and group
RUN groupadd -r parishad && useradd -r -g parishad -d /app parishad

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Ensure app directory permissions for non-root execution
RUN chown -R parishad:parishad /app

USER parishad

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/api/health')" || exit 1

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
