# OnCall Copilot - Dockerfile for Hugging Face Spaces
# This Dockerfile builds a multi-stage image that runs both the FastAPI backend
# and the Streamlit UI. Secrets are injected via HF Space settings.

# ---- Build Stage ----
FROM python:3.11-slim AS builder

# Install system dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    && rm -rf /var/lib/apt/lists/*

# Set working directory
WORKDIR /app

# Copy requirements first for better caching
COPY requirements.txt .

# Install Python dependencies
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir -r requirements.txt

# ---- Runtime Stage ----
FROM python:3.11-slim AS runtime

# Install runtime dependencies
RUN apt-get update && apt-get install -y --no-install-recommends \
    curl \
    && rm -rf /var/lib/apt/lists/*

# Create non-root user
RUN useradd --create-home --shell /bin/bash appuser

# Set working directory
WORKDIR /app

# Copy installed packages from builder
COPY --from=builder /usr/local/lib/python3.11/site-packages /usr/local/lib/python3.11/site-packages
COPY --from=builder /usr/local/bin /usr/local/bin

# Copy application code
COPY --chown=appuser:appuser . .

# Create directories for data persistence (will be reseeded at startup)
RUN mkdir -p /app/data /app/logs && chown -R appuser:appuser /app/data /app/logs

# Switch to non-root user
USER appuser

# Environment variables (secrets come from HF Space settings, not this file)
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    # Nvidia NIM API key (set in HF Space secrets)
    NVIDIA_API_KEY="" \
    # Langfuse keys (set in HF Space secrets)
    LANGFUSE_PUBLIC_KEY="" \
    LANGFUSE_SECRET_KEY="" \
    LANGFUSE_HOST="https://cloud.langfuse.com" \
    # Approver keys (set in HF Space secrets)
    APPROVER_KEY_ALEX="" \
    APPROVER_KEY_PRIYA="" \
    # API base URL for Streamlit to call FastAPI
    API_BASE_URL="http://localhost:8000" \
    # App config
    APP_HOST="0.0.0.0" \
    APP_PORT="7860" \
    FASTAPI_PORT="8000"

# Expose ports (HF Spaces uses 7860 for the main app)
EXPOSE 7860 8000

# Health check
HEALTHCHECK --interval=30s --timeout=10s --start-period=10s --retries=3 \
    CMD curl -f http://localhost:8000/health || exit 1

# Entry point script that starts both FastAPI and Streamlit
COPY --chown=appuser:appuser docker-entrypoint.sh /app/docker-entrypoint.sh
RUN chmod +x /app/docker-entrypoint.sh

ENTRYPOINT ["/app/docker-entrypoint.sh"]