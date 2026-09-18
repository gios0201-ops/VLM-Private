#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
TEMPLATE_FILE="${ROOT_DIR}/.env.example"
ENV_FILE="${ROOT_DIR}/.env"
TARGET_USER="${SUDO_USER:-$(id -un)}"
TARGET_GROUP="$(id -gn "${TARGET_USER}")"

if [[ ! -f "${TEMPLATE_FILE}" ]]; then
  echo "Не найден шаблон ${TEMPLATE_FILE}" >&2
  exit 1
fi

if [[ ! -f "${ENV_FILE}" ]]; then
  install -m 600 "${TEMPLATE_FILE}" "${ENV_FILE}"
  chown "${TARGET_USER}:${TARGET_GROUP}" "${ENV_FILE}"
  echo "Создан ${ENV_FILE}. Заполните SMTP_USER, SMTP_PASSWORD и SMTP_FROM."
  exit 0
fi

timestamp="$(date +%Y%m%d_%H%M%S)"
backup_file="${ENV_FILE}.before_sync_${timestamp}"
cp -a "${ENV_FILE}" "${backup_file}"

# Эти значения зависят от конкретного сервера или содержат секреты.
# При синхронизации они берутся из существующего .env.
declare -A preserve=(
  [VLM_DATA_DIR]=1
  [VLM_DATABASE_URL]=1
  [OCR_URL]=1
  [VLM_BASE_URL]=1
  [VLM_DEFAULT_MODEL]=1
  [VLM_API_KEY]=1
  [DEEPSEEK_ENABLED]=1
  [DEEPSEEK_BASE_URL]=1
  [DEEPSEEK_API_KEY]=1
  [DEEPSEEK_FLASH_MODEL]=1
  [DEEPSEEK_PRO_MODEL]=1
  [VLM_CHAT_HISTORY_MESSAGES]=1
  [VLM_CHAT_DOCUMENT_CHARS]=1
  [VLM_CHAT_HISTORY_ITEM_CHARS]=1
  [VLM_MAX_TOKEN_CONTINUATIONS]=1
  [VLM_FULL_CHUNK_MAX_PAGES]=1
  [VLM_FULL_CHUNK_TEXT_CHARS]=1
  [VLM_LOCAL_CAPACITY]=1
  [VLM_CLOUD_MAX_IN_FLIGHT]=1
  [VLM_PER_USER_MAX_IN_FLIGHT]=1
  [VLM_OCR_MAX_IN_FLIGHT]=1
  [VLM_OCR_PER_USER_MAX_IN_FLIGHT]=1
  [VLM_OCR_TIMEOUT_SECONDS]=1
  [VLM_OCR_MAX_ATTEMPTS]=1
  [VLM_JOB_TIMEOUT_SECONDS]=1
  [VLM_JOB_MAX_ATTEMPTS]=1
  [VLM_JOB_EMAIL_NOTIFICATIONS]=1
  [VLM_JOB_EMAIL_SUBJECT]=1
  [OLLAMA_NUM_PARALLEL]=1
  [AUTH_EMAIL_DOMAINS]=1
  [AUTH_PUBLIC_BASE_URL]=1
  [AUTH_COOKIE_SECURE]=1
  [VLM_AUTH_COOKIE]=1
  [SMTP_HOST]=1
  [SMTP_PORT]=1
  [SMTP_USER]=1
  [SMTP_PASSWORD]=1
  [SMTP_FROM]=1
  [SMTP_USE_TLS]=1
  [SMTP_USE_SSL]=1
  [AUTH_EMAIL_SUBJECT]=1
)

# Старые параметры больше не используются пакетной обработкой документов.
declare -A deprecated=(
  [VLM_OCR_CONTEXT_CHARS]=1
  [VLM_PDF_VISUAL_PAGES]=1
  [VLM_MODEL]=1
  [VLM_LOCAL_CONCURRENCY]=1
  [VLM_CLOUD_CONCURRENCY]=1
)

declare -A current=()
declare -A template_keys=()
while IFS= read -r line || [[ -n "${line}" ]]; do
  [[ "${line}" =~ ^[A-Za-z_][A-Za-z0-9_]*= ]] || continue
  key="${line%%=*}"
  current["${key}"]="${line#*=}"
done < "${ENV_FILE}"

temp_file="$(mktemp "${ROOT_DIR}/.env.sync.XXXXXX")"
trap 'rm -f "${temp_file}"' EXIT

while IFS= read -r line || [[ -n "${line}" ]]; do
  if [[ "${line}" =~ ^[A-Za-z_][A-Za-z0-9_]*= ]]; then
    key="${line%%=*}"
    template_keys["${key}"]=1
    if [[ -n "${preserve[${key}]:-}" && -n "${current[${key}]+present}" ]]; then
      printf '%s=%s\n' "${key}" "${current[${key}]}" >> "${temp_file}"
    else
      printf '%s\n' "${line}" >> "${temp_file}"
    fi
  else
    printf '%s\n' "${line}" >> "${temp_file}"
  fi
done < "${TEMPLATE_FILE}"

extra_header_written=0
for key in "${!current[@]}"; do
  if [[ -z "${template_keys[${key}]:-}" && -z "${deprecated[${key}]:-}" ]]; then
    if [[ ${extra_header_written} -eq 0 ]]; then
      printf '\n# Дополнительные параметры, отсутствующие в шаблоне\n' >> "${temp_file}"
      extra_header_written=1
    fi
    printf '%s=%s\n' "${key}" "${current[${key}]}" >> "${temp_file}"
  fi
done

install -m 600 "${temp_file}" "${ENV_FILE}"
chown "${TARGET_USER}:${TARGET_GROUP}" "${ENV_FILE}"

if ! grep -q '^# Private VLM:' "${ENV_FILE}"; then
  echo "Ошибка: комментарии шаблона не появились в ${ENV_FILE}" >&2
  exit 1
fi

echo "Синхронизация завершена: ${ENV_FILE}"
echo "Резервная копия: ${backup_file}"
echo "Разделов конфигурации: $(grep -c '^# =============================================================================' "${ENV_FILE}")"
