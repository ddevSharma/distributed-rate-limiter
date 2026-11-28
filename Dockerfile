# Start from an official small Python image (same major version as our local Python).
FROM python:3.13-slim

# PYTHONDONTWRITEBYTECODE: don't create .pyc files inside the container (not needed).
# PYTHONUNBUFFERED: print logs immediately, so `docker logs` shows them in real time.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# All following commands run inside /app in the container.
WORKDIR /app

# Copy ONLY requirements first and install them.
# Docker caches each step ("layer"). Code changes often, dependencies rarely,
# so this order means editing main.py doesn't trigger a slow reinstall.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Now copy the application code.
COPY demo_api ./demo_api

# Don't run as root: if the app were ever compromised, the attacker gets
# a limited user instead of full control of the container.
RUN useradd --create-home appuser
USER appuser

# Documents which port the app listens on (doesn't publish it by itself).
EXPOSE 8000

# --host 0.0.0.0 listens on all network interfaces. The default (127.0.0.1)
# would only accept connections from inside the container itself.
CMD ["uvicorn", "demo_api.main:app", "--host", "0.0.0.0", "--port", "8000"]
