# Docmost Connect

[English](README.md) · **Русский**

[![CI](https://github.com/rkowalskii/docmost-connect/actions/workflows/ci.yml/badge.svg)](https://github.com/rkowalskii/docmost-connect/actions/workflows/ci.yml)
[![Лицензия](https://img.shields.io/badge/license-Apache--2.0-blue)](LICENSE)

MCP-сервер для **Docmost Community**, который можно развернуть на своей инфраструктуре.
Через клиент с поддержкой Streamable HTTP можно искать страницы, сравнивать редакции,
изменять отдельные блоки и прикреплять файлы.

[Инструкция по запуску](docs/README.md) · [Справочник инструментов](docs/guide-mcp-tools.md) · [Релизы](https://github.com/rkowalskii/docmost-connect/releases) · [Безопасность](SECURITY.md)

[Как организовать работу агента и индекс базы](docs/agent-workspace.md)

## Как устроен сервер

```text
MCP-клиент ── HTTPS /mcp ──► docmost-mcp ── HTTP внутри сети ──► docmost-api ──► Docmost
                              :8766                               :8765
```

Шлюз хранит учётные данные Docmost. Каждый MCP-клиент получает отдельный Bearer-токен.
**Все клиенты имеют права одной сервисной учётной записи.** Если группам пользователей
нужны разные права, разверните для них отдельные экземпляры сервера. Для внешних
подключений откройте только обратный прокси с TLS.

## Быстрый запуск

Понадобятся Docmost Community **0.98.2** или **0.99.0**, Docker Compose v2 и отдельная учётная
запись с доступом к тестовому пространству. Укажите точную версию сервера в
`DOCMOST_CONTRACT_VERSION` в `env/api.env` (по умолчанию `0.98.2`).
См. [порядок обновления и ограничения редактора](docs/releases/0.17.0.md).
При первой установке выполните
из корня репозитория следующие команды. Они перезапишут существующие файлы настроек.

```sh
umask 077
cd deploy
cp .env.example .env
cp env/api.env.example env/api.env
cp env/mcp.env.example env/mcp.env
```

1. В `.env` укажите имена существующих сетей Docker для Docmost и прокси.
   Для готового образа задайте `DOCMOST_CONNECT_IMAGE=ghcr.io/rkowalskii/docmost-connect:0.17.0`.
   Для локальной сборки оставьте имя образа из примера и выполните `docker build -t docmost-connect:0.17.0 ..`.
2. В `env/api.env` укажите адрес Docmost, доступный из контейнера, и данные сервисной записи.
   Сгенерируйте случайный токен шлюза длиной не менее 32 байт. Задайте одинаковое значение
   `GATEWAY_API_TOKEN` в `env/api.env` и `env/mcp.env`.
3. Сгенерируйте отдельный токен клиента. В `env/mcp.env` задайте `MCP_CLIENT_TOKEN_HASHES`
   в виде JSON-объекта, где ключ — имя клиента, а значение — хеш SHA-256 его токена
   в шестнадцатеричной записи строчными буквами. Хешируйте строку в UTF-8 без перевода
   строки в конце. Исходные токены храните в менеджере секретов.
4. Выполните `docker compose config --quiet && docker compose up -d --wait`.
   Настройте [Caddy](deploy/Caddyfile.example) или другой HTTPS-прокси для своего домена.
5. Подключите MCP-клиент к `https://mcp.example.com/mcp`, заменив домен на свой.
   Для авторизации передайте исходный Bearer-токен клиента. Вызовите
   `docmost_check_compatibility` и убедитесь, что ответ содержит `compatible=true`.

## Работа со страницами

| Задача | Инструменты |
| --- | --- |
| Найти и прочитать страницу | `docmost_search_pages`, `docmost_get_page_markdown` |
| Сохранить форматирование при правке | `docmost_get_page_blocks`, `docmost_patch_page` |
| Сравнить редакции | `docmost_list_page_history`, `docmost_diff_page_versions` |
| Прочитать и закрыть замечания | `docmost_list_page_comments`, `docmost_resolve_comment` |

Сервер предоставляет 52 инструмента. Операции с JSON зависят от внутренней схемы
редактора Docmost. При несовпадении версий шлюз блокирует эти операции.
Перед правкой сверьте хеш страницы, а после записи перечитайте результат.
Между проверкой хеша и записью другой пользователь может изменить страницу.

## Разработка

Используйте виртуальное окружение с Python 3.12 или 3.13.

```sh
python -m pip install -e '.[dev]'
python -m pytest -q
ruff check .
```

[Как внести изменения](CONTRIBUTING.md) · [История версий](CHANGELOG.md)

Docmost Connect — независимый проект под [лицензией Apache 2.0](LICENSE).
