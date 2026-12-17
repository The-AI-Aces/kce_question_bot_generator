FROM python:3.11-slim

WORKDIR /app

# Install runtime compilers/interpreters for coding test execution (Python, Node.js, g++, Java)
RUN apt-get update && apt-get install -y --no-install-recommends \
    nodejs \
    g++ \
    default-jdk-headless \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app/ ./app/
COPY run.py .

ENV PYTHONUNBUFFERED=1
EXPOSE 8000

CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
