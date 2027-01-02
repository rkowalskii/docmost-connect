# Запуск Docmost Connect

Понадобятся Docker Compose v2, Docmost Community 0.98.2 или 0.99.0, отдельная учётная
запись с доступом к тестовому пространству и HTTPS-прокси.

[Как организовать работу агента и индекс базы](agent-workspace.md)

## 1. Соберите образ

Из корня репозитория выполните

```sh
docker build -t docmost-connect:0.17.0 .
cd deploy
umask 077
cp .env.example .env
cp env/api.env.example env/api.env
cp env/mcp.env.example env/mcp.env
```

Укажите точную версию Docmost в `DOCMOST_CONTRACT_VERSION` в `env/api.env`.
Копируйте примеры только при первой установке. Существующую конфигурацию
обновляйте по [инструкции миграции](releases/0.17.0.md).

## 2. Настройте окружение

| Файл | Что задать |
| --- | --- |
| `.env` | Имена существующих сетей Docker для Docmost и прокси, тег образа |
| `env/api.env` | Доступный из контейнера URL Docmost, почту и пароль сервисной записи, версию контракта |
| Оба файла в `env/` | Один и тот же случайный `GATEWAY_API_TOKEN` длиной от 32 символов |
| `env/mcp.env` | `MCP_CLIENT_TOKEN_HASHES` в виде JSON-объекта из имён клиентов и SHA-256 в hex |

Генерируйте независимые токены длиной 32 случайных байта в менеджере секретов.
Хешируйте строку клиентского токена в UTF-8 без перевода строки. Клиенту
нужен исходный токен. Ограничьте доступ к файлам владельцем.

По умолчанию можно загружать файлы до 50 МиБ. Если меняете лимит, задайте
одинаковое значение `DOCMOST_MAX_UPLOAD_BYTES` в байтах в `env/api.env`
и `env/mcp.env`. Для HTTP-запроса сервер учитывает увеличение размера при
кодировании в Base64. Проверьте также ограничения обратного прокси.

## 3. Запустите шлюз

```sh
docker compose config --quiet
docker compose up -d --wait docmost-api docmost-mcp
docker compose ps
```

Подключите прокси к сети `CADDY_DOCKER_NETWORK`. В [примере Caddy](../deploy/Caddyfile.example)
замените домен и настройте TLS. Публикуйте только путь `/mcp`.

## 4. Проверьте подключение

В MCP-клиенте выберите Streamable HTTP и URL `https://mcp.example.com/mcp`.
Передайте заголовок Authorization со схемой Bearer через хранилище секретов.
Проверьте `initialize`, `tools/list` и `docmost_check_compatibility`.
Ожидаются 52 инструмента и `compatible=true`. При 401 проверьте токен,
при 503 сравните версии шлюза и Docmost. Для мониторинга опрашивайте
внутренний `GET /health/ready` с токеном шлюза и настройте уведомление
при ответе вне 2xx. Проверка `/health/live` показывает только состояние процесса.
