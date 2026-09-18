#!/usr/bin/env bash
set -euo pipefail

models=(
  "qwen3-vl:8b-instruct"
  "gemma4:e2b-it-qat"
  "qwen3:4b-instruct"
  "phi4-mini:3.8b-q4_K_M"
  "qwen:4b"
)

for model in "${models[@]}"; do
  echo "=== Скачивание ${model} ==="
  docker compose exec -T ollama ollama pull "${model}"
done

echo "=== Установленные модели ==="
docker compose exec -T ollama ollama list
