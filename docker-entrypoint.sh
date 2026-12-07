#!/bin/bash
# docker-entrypoint.sh - Start both FastAPI and Streamlit for HF Spaces
# This script reseeds the mock environment at startup and runs both services.

set -e

echo "========================================="
echo "OnCall Copilot - Starting up..."
echo "========================================="

# Reseed stores from files at startup
echo "[Entrypoint] Reseeding mock environment from files..."
cd /app
python -c "
from app.mock_env import MockEnv
env = MockEnv()
print(f'  Loaded {len(env.scenarios)} scenarios')
print(f'  Loaded roster with {len(env.roster.get(\"members\", []))} members')
print(f'  Ticket DB initialized')
"

# Start FastAPI in background
echo "[Entrypoint] Starting FastAPI on port 8000..."
uvicorn app.main:app --host 0.0.0.0 --port 8000 &
FASTAPI_PID=$!

# Wait for FastAPI to be ready
echo "[Entrypoint] Waiting for FastAPI to be ready..."
for i in {1..30}; do
    if curl -sf http://localhost:8000/health > /dev/null 2>&1; then
        echo "[Entrypoint] FastAPI is ready!"
        break
    fi
    sleep 1
done

# Start Streamlit (main process for HF Spaces)
echo "[Entrypoint] Starting Streamlit on port 7860..."
echo "========================================="
exec streamlit run ui/app.py \
    --server.port=7860 \
    --server.address=0.0.0.0 \
    --server.headless=true \
    --browser.gatherUsageStats=false \
    --theme.base="dark"