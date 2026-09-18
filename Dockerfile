FROM python:3.12-slim
WORKDIR /app
RUN pip install --no-cache-dir poetry==2.1.3
COPY pyproject.toml README.md ./
RUN poetry config virtualenvs.create false && poetry install --only main --no-root --no-interaction --no-ansi
COPY private_vlm_service ./private_vlm_service
RUN mkdir -p /app/data && useradd -m appuser && chown -R appuser:appuser /app
USER appuser
CMD ["uvicorn", "private_vlm_service.main:app", "--host", "0.0.0.0", "--port", "8000"]
