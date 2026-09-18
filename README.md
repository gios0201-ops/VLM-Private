# Private VLM Service

Отдельный многопользовательский сервис для конфиденциального анализа PDF и
изображений. Сервис объединяет OCR, локальные и облачные языковые модели,
почтовую авторизацию, историю диалогов и экспорт результатов.

Проект не использует базу данных основного Docling-приложения. Пользователи
видят только собственные диалоги, файлы и результаты.

## Конвейер обработки

Документы обрабатываются двумя независимыми очередями, использующими общую
SQLite-базу в WAL-режиме:

1. `document-worker` читает файл, выполняет OCR и сохраняет полный OCR-текст.
2. Задача автоматически переходит из `ocr_queued` в `model_queued`.
3. `worker` выбирает локальную Ollama-модель или облачный DeepSeek и формирует ответ.
4. Интерфейс показывает текущий этап, очередь, прогресс и итоговый результат.

Чат, повторный анализ и сравнение используют уже сохраненный OCR и сразу поступают
в модельную очередь. Повторы OCR и модели учитываются независимо.

## Возможности

- вход по одноразовой ссылке на разрешённую электронную почту;
- обработка PDF, PNG, JPG, JPEG и WebP;
- использование текстового слоя PDF и OCR для сканов;
- краткий анализ или полное постраничное извлечение;
- готовые сценарии и произвольный пользовательский промпт;
- обычный чат без файла и уточняющие вопросы по документу;
- повторный анализ без повторного OCR;
- сравнение результатов двух моделей;
- локальные мультимодальные и текстовые модели;
- опциональный DeepSeek через внешний API с подтверждением пользователя;
- постоянная очередь SQLite, справедливое распределение и отмена заданий;
- прогресс, позиция в очереди и ориентировочное время ожидания;
- тайм-аут, повтор задания и продолжение ответа при лимите токенов;
- уведомление по почте после готовности или окончательной ошибки;
- экспорт TXT, Markdown, JSON, DOCX и PDF;
- счётчик активных пользователей.

## Стек

- Python 3.12+;
- FastAPI и Uvicorn;
- Poetry;
- асинхронный `httpx`;
- SQLAlchemy Async и SQLite WAL;
- HTMX, Jinja2 и Tailwind CSS;
- Ollama с NVIDIA GPU;
- PyMuPDF и python-docx.

## Архитектура

Docker Compose запускает три контейнера:

| Сервис | Назначение |
|---|---|
| `private-vlm` | FastAPI, HTMX-интерфейс, авторизация и скачивание результатов |
| `worker` | Постоянная очередь, OCR/VLM-задачи, отмена, тайм-аут и уведомления |
| `ollama` | Локальный OpenAI-compatible endpoint моделей на GPU |

Файлы, SQLite и OCR-текст хранятся в `./data`, модели Ollama — в `./ollama`.
Оба каталога сохраняются при пересоздании контейнеров.

OCR вызывается через отдельный внутренний endpoint. В текущем развёртывании
Private VLM подключается к внешней Docker-сети основного OCR-контура:
`docling-pipeline_docling-network`.

## Поддерживаемые модели

| Ключ | Модель | Тип |
|---|---|---|
| `qwen3_vl_8b` | Qwen3-VL 8B Instruct | локальная, мультимодальная |
| `gemma4_e2b` | Gemma 4 E2B IT | локальная, мультимодальная |
| `qwen3_4b` | Qwen3 4B Instruct | локальная, текстовая |
| `phi4_mini` | Phi-4 Mini Instruct | локальная, текстовая |
| `qwen15_4b_chat` | Qwen 1.5 4B Chat | локальная, текстовая |
| `deepseek_v4_flash` | DeepSeek V4 Flash | облачная, опциональная |
| `deepseek_v4_pro` | DeepSeek V4 Pro | облачная, опциональная |

Текстовые модели получают OCR-текст. Мультимодальные модели дополнительно
получают контрольные изображения части страниц. При выборе облачной модели
пользователь видит предупреждение и подтверждает передачу OCR-текста во внешний
API.

## Требования

- Linux-сервер с Docker Engine и Docker Compose;
- NVIDIA Container Toolkit и доступная GPU для Ollama;
- существующая Docker-сеть `docling-pipeline_docling-network`;
- доступный OCR endpoint;
- SMTP-сервер для входа и уведомлений;
- достаточно места для моделей, пользовательских файлов и SQLite.

## Быстрый запуск

1. Перейдите в каталог проекта:

```bash
cd /home/kazantsev/private_vlm_service
```

2. Создайте рабочую конфигурацию:

```bash
cp .env.example .env
nano .env
```

Минимально заполните:

```env
OCR_URL=http://docling-pipeline-paddleocr-gpu-1:8055/ocr
VLM_BASE_URL=http://ollama:11434/v1
VLM_API_KEY=local
AUTH_PUBLIC_BASE_URL=http://SERVER_IP:18100
AUTH_EMAIL_DOMAINS=example.com
SMTP_HOST=smtp.example.com
SMTP_PORT=465
SMTP_USER=service@example.com
SMTP_PASSWORD=change-me
SMTP_FROM=service@example.com
SMTP_USE_TLS=false
SMTP_USE_SSL=true
AUTH_EMAIL_SUBJECT=Ссылка для входа в Private VLM
```

3. Проверьте внешнюю Docker-сеть:

```bash
docker network inspect docling-pipeline_docling-network >/dev/null
```

4. Соберите и запустите сервис:

```bash
sudo docker compose up -d --build
```

5. Скачайте локальные модели:

```bash
sudo bash scripts/pull_models.sh
```

6. Создайте исправленный профиль Qwen 1.5 Chat:

```bash
sudo docker compose exec -T ollama \
  ollama create qwen1.5-4b-chat-fixed -f /dev/stdin \
  < Modelfile.qwen15-chat-fixed
```

7. Проверьте сервис:

```bash
sudo docker compose ps
curl -fsS http://localhost:18100/health
sudo docker compose exec -T ollama ollama list
```

Веб-интерфейс доступен по адресу `http://SERVER_IP:18100`.

## Основные настройки

### Хранение и загрузка

| Переменная | Назначение | Значение по умолчанию |
|---|---|---|
| `VLM_DATA_DIR` | каталог данных внутри контейнера | `/app/data` |
| `VLM_DATABASE_URL` | асинхронный URL SQLite | `sqlite+aiosqlite:////app/data/vlm.sqlite3` |
| `VLM_MAX_UPLOAD_MB` | предел одного файла | `200` |

### OCR

| Переменная | Назначение | Значение по умолчанию |
|---|---|---|
| `OCR_URL` | внутренний OCR endpoint | обязательно задать |
| `OCR_TIMEOUT_SECONDS` | тайм-аут OCR-запроса | `180` |
| `OCR_PDF_MAX_PAGES` | максимальное число страниц | `200` |
| `OCR_PDF_RENDER_DPI` | растеризация страниц для OCR | `180` |
| `OCR_TEXT_MAX_CHARS` | общий предел OCR-текста | `1000000` |

### Обработка документов

| Переменная | Назначение | Значение по умолчанию |
|---|---|---|
| `VLM_CHUNK_TEXT_CHARS` | предел OCR-текста одной части | `24000` |
| `VLM_CHUNK_MAX_PAGES` | страниц в части краткого анализа | `8` |
| `VLM_IMAGES_PER_CHUNK` | контрольных изображений на часть | `2` |
| `VLM_CHUNK_MAX_TOKENS` | верхний предел ответа части | `3000` |
| `VLM_FINAL_MAX_TOKENS` | предел итоговой сводки | `4000` |
| `VLM_MAX_TOKEN_CONTINUATIONS` | продолжений оборванного ответа | `2` |
| `VLM_PDF_RENDER_DPI` | разрешение изображений для VLM | `120` |

В режиме полного извлечения страницы обрабатываются по одной. Краткий режим
объединяет до `VLM_CHUNK_MAX_PAGES` страниц и при необходимости формирует общую
сводку по частям.

### Очередь и устойчивость

| Переменная | Назначение | Значение по умолчанию |
|---|---|---|
| `VLM_LOCAL_CAPACITY` | условная ёмкость локальной GPU | `2` |
| `VLM_CLOUD_MAX_IN_FLIGHT` | параллельные облачные запросы | `4` |
| `VLM_PER_USER_MAX_IN_FLIGHT` | активные задания одного пользователя | `1` |
| `VLM_JOB_TIMEOUT_SECONDS` | предел одной попытки задания | `10800` |
| `VLM_JOB_MAX_ATTEMPTS` | общее число попыток | `2` |
| `VLM_CHUNK_RETRIES` | повтор упавшей части документа | `1` |
| `OLLAMA_NUM_PARALLEL` | параллельные генерации Ollama | `2` |

Мультимодальная модель занимает всю локальную ёмкость и работает эксклюзивно.
Компактные текстовые модели занимают по одной единице. Очередь чередует
пользователей и не позволяет одной учётной записи занять все ресурсы.

### Авторизация и SMTP

| Переменная | Назначение |
|---|---|
| `AUTH_EMAIL_DOMAINS` | разрешённые домены через запятую |
| `AUTH_PUBLIC_BASE_URL` | внешний адрес для ссылок в письмах |
| `AUTH_COOKIE_SECURE` | `true` при работе через HTTPS |
| `AUTH_LOGIN_TOKEN_TTL_MINUTES` | срок одноразовой ссылки |
| `VLM_SESSION_HOURS` | срок пользовательской сессии |
| `SMTP_*` | подключение к почтовому серверу |
| `VLM_JOB_EMAIL_NOTIFICATIONS` | письма о завершении задания |

`.env.example` содержит полный перечень параметров и комментарии. Секреты
хранятся только в `.env`, который исключён из Git.

После обновления шаблона синхронизируйте комментарии и новые параметры, не
теряя серверные секреты:

```bash
sudo bash scripts/sync_env.sh
```

Скрипт создаёт резервную копию `.env` перед изменением.

## DeepSeek

По умолчанию облачные модели отключены. Для включения задайте:

```env
DEEPSEEK_ENABLED=true
DEEPSEEK_BASE_URL=https://api.deepseek.com
DEEPSEEK_API_KEY=change-me
DEEPSEEK_FLASH_MODEL=deepseek-v4-flash
DEEPSEEK_PRO_MODEL=deepseek-v4-pro
```

После изменения пересоздайте API и worker. Во внешний API передаётся OCR-текст,
но не исходный файл и не изображения страниц.

## Пользовательский сценарий

1. Пользователь вводит разрешённую почту и получает одноразовую ссылку.
2. Прикрепляет документ, выбирает модель, режим и формат результата.
3. Выбирает системный сценарий или вводит собственный промпт.
4. Задание сохраняется в SQLite и попадает в локальную либо облачную очередь.
5. Интерфейс показывает этап, позицию и ориентировочное ожидание.
6. После OCR модель анализирует все части документа.
7. Результат отображается в чате или скачивается в выбранном формате.
8. Пользователь может продолжить диалог, повторить анализ без OCR либо сравнить
   модели.

## Обновление

Проверьте код до пересборки:

```bash
python3 -m py_compile private_vlm_service/*.py
sudo docker compose config -q
```

Примените обновление:

```bash
sudo docker compose up -d --build --force-recreate private-vlm worker
```

Перезапуск worker прерывает активные задания. Выполняйте его после завершения
обработки либо заранее отмените задания через интерфейс. При обычном рестарте
задания со статусом `processing` возвращаются в очередь.

## Резервное копирование

Минимальный резервный набор:

```bash
tar -czf private-vlm-backup.tar.gz \
  --exclude='ollama' \
  .env docker-compose.yml private_vlm_service scripts \
  Modelfile.qwen15-chat-fixed data
```

Каталог `ollama` можно не архивировать: модели повторно скачиваются скриптом.
Для консистентной копии SQLite рекомендуется на время архивации остановить API и
worker либо предварительно скопировать `data/vlm.sqlite3` средствами SQLite.

## Диагностика

Состояние и последние логи:

```bash
sudo docker compose ps
sudo docker compose logs --tail=100 private-vlm worker ollama
curl -i http://localhost:18100/health
```

Проверка моделей и GPU:

```bash
sudo docker compose exec -T ollama ollama list
sudo docker compose exec -T ollama nvidia-smi
```

Проверка доступности OCR из API:

```bash
sudo docker compose exec -T private-vlm python -c \
  "import os; print(os.getenv('OCR_URL'))"
```

Типовые причины ошибок:

- `400 Bad Request` от Ollama — неправильное имя модели или несовместимый
  формат запроса;
- `CUDA out of memory` — слишком много одновременно загруженных моделей,
  изображений или большой контекст;
- `Permission denied: /app/data` — каталог `data` недоступен пользователю
  контейнера;
- письмо не приходит — неверные SMTP-параметры, TLS/SSL или внешний адрес;
- OCR недоступен — контейнер не подключён к сети Docling либо неверен `OCR_URL`;
- ответ достиг лимита — сервис автоматически продолжает генерацию согласно
  `VLM_MAX_TOKEN_CONTINUATIONS`.

## Безопасность

- История фильтруется по адресу аутентифицированного пользователя.
- Одноразовые ссылки и сессии хранятся в виде хешей.
- Рабочие секреты находятся только в `.env`.
- Локальные OCR и Ollama не требуют отправки документа за пределы сервера.
- Облачная обработка отключена по умолчанию и требует подтверждения.
- Для эксплуатации вне доверенной сети используйте HTTPS и
  `AUTH_COOKIE_SECURE=true`.

## Структура проекта

```text
private_vlm_service/
├── private_vlm_service/
│   ├── auth.py          # почтовая авторизация и уведомления
│   ├── config.py        # параметры, модели и системные сценарии
│   ├── db.py            # SQLite и обновление схемы
│   ├── job_worker.py    # очередь, лимиты, отмена и повторы
│   ├── ocr.py           # текстовый слой PDF и OCR
│   ├── routes.py        # HTTP/HTMX, экспорт и пользовательские операции
│   ├── vlm.py           # запросы моделей, части документа и синтез
│   └── templates/       # Jinja2/HTMX-интерфейс
├── scripts/
│   ├── pull_models.sh
│   ├── sync_env.sh
│   └── generate_demo_pdfs.py
├── docker-compose.yml
├── Dockerfile
├── Modelfile.qwen15-chat-fixed
├── pyproject.toml
└── .env.example
```
