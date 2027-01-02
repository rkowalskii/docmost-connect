# Справочник Docmost MCP

## Пакетные операции

| Инструмент | Вход | Результат |
|---|---|---|
| `docmost_get_space_tree` | `space_id`, `limit` до 500 | ID и пути, проверь `truncated` |
| `docmost_audit_space` | `space_id`, `limit` до 100, `public_origin` для учёта абсолютных ссылок | Дерево, хеши, повторы названий, цитаты и списки дочерних страниц |
| `docmost_get_pages_batch` | 1–25 `page_ids`, при необходимости `include_markdown` и `include_breadcrumbs` | JSON и хеши. При `RESULT_TOO_LARGE` уменьши выборку |
| `docmost_validate_pages_batch` | 1–25 элементов `items` с `page_id` и `content` | Структурная проверка без записи |
| `docmost_patch_pages_batch` | 1–25 элементов `items` с `page_id`, исходным `expected_content_sha256` и либо `edits`, либо полным `content` | Проверка или запись с обратным чтением |
| `docmost_set_labels_batch` | 1–100 элементов `items` с `page_id` и `names` | Только добавление недостающих меток, без удаления |

У двух последних инструментов `dry_run=true` по умолчанию. Для разрешённой записи
передай `dry_run=false` с теми же данными. Для JSON предварительная проверка правки
включает валидацию, отдельно её дублировать не нужно. Каждый ID указывай один раз.
Сверяй `status` каждой строки. При `error` или `unverified` проверь затронутую страницу
без автоматического повтора. Проверка хеша не атомарна. Транзакции на весь пакет нет.

## Чтение и навигация

| Tool | Аргументы | Назначение и ограничения |
|---|---|---|
| `docmost_get_current_user` | — | Сервисный пользователь и workspace без секретов. |
| `docmost_list_spaces` | `limit=100`, `cursor?` | Доступные пространства; `limit` 1–100, следующий cursor находится в `upstream_meta.nextCursor`. |
| `docmost_list_workspace_members` | `limit=100`, `cursor?` | Участники workspace для read-only проверки регистрации; следующий cursor находится в `upstream_meta.nextCursor`. |
| `docmost_list_groups` | `limit=100`, `cursor?` | Группы workspace, через которые участники наследуют доступ к пространствам. |
| `docmost_list_space_members` | `space_id`, `limit=100`, `cursor?` | Пользователи и группы с назначенными ролями в конкретном пространстве. |
| `docmost_get_space` | `space_id` | Сведения и membership доступного пространства. |
| `docmost_list_pages` | `space_id`, `parent_page_id?`, `limit=100`, `cursor?` | Корневые либо прямые дочерние страницы; cursor pagination. |
| `docmost_list_recent_pages` | `space_id?`, `limit=20`, `cursor?` | Недавние доступные страницы; cursor pagination. |
| `docmost_search_pages` | `query`, `space_id?`, `limit=20`, `offset=0` | Поиск страниц; продолжать через `offset`. |
| `docmost_get_page` | `page_id` | Страница как структурированный ProseMirror JSON, `content_sha256` и `document_contract_version` (`0.98.2` или `0.99.0`). |
| `docmost_get_page_markdown` | `page_id`, `heading?`, `start_char=0`, `max_chars=12000|null`, `include_metadata=false` | Компактный Markdown целиком, по разделу или порциями. При `truncated=true` продолжать с `next_start_char`; `max_chars=null` читает весь выбранный текст; полные метаданные включаются явно. |
| `docmost_get_page_breadcrumbs` | `page_id` | Цепочка предков и путь страницы. |
| `docmost_validate_page_json` | `content` | Выполняет структурную проверку и проверку attrs по gateway-контракту Docmost 0.98.2 и 0.99.0 без записи; возвращает хеш, размер, число узлов и отсутствующие обязательные ID. Content expressions окончательно проверяет Docmost при записи. |
| `docmost_list_page_comments` | `page_id`, `limit=20`, `cursor?` | Комментарии страницы; cursor pagination через `upstream_meta.nextCursor`. |
| `docmost_list_page_attachments` | `page_id`, `limit=100`, `cursor?` | Читает вложения доступной страницы; следующий cursor в `upstream_meta.nextCursor`. |
| `docmost_get_attachment_info` | `attachment_id` | Читает метаданные и авторизованную ссылку файла; проверяются права на исходную страницу. Не скачивает содержимое файла. |
| `docmost_download_attachment` | `attachment_id` | Скачивает доступное вложение (по умолчанию до 10 MiB), возвращает Base64, размер и SHA-256. URL строится коннектором, произвольные ссылки не принимаются. |

## Изменения

Все операции ниже разрешены только по точному явному запросу пользователя.

| Tool | Аргументы | Эффект и ограничения |
|---|---|---|
| `docmost_create_draft` | `title`, `markdown`, `space_id`, `parent_page_id?` | Создаёт черновик в доступном для записи пространстве. Заголовок 1–250 символов, Markdown 1–1 000 000 символов. |
| `docmost_create_draft_json` | `title`, `content`, `space_id`, `parent_page_id?` | Создаёт черновик из объекта ProseMirror JSON. После записи возвращает хеш, `verified` и число назначенных ID. |
| `docmost_upload_image` | `page_id`, `file_name`, `mime_type`, `content_base64`, `alt_text=''` | Прикрепляет к существующей странице только PNG/JPEG/WebP и возвращает метаданные вложения и готовый Markdown. `content_base64` — обычный Base64 без data URI; проверяются размер, расширение, MIME-тип и сигнатура. |
| `docmost_upload_file` | `page_id`, `file_name`, `mime_type`, `content_base64` | Прикрепляет PDF/DOCX/XLSX/PPTX/PNG/JPEG/WebP, возвращает метаданные и Markdown-ссылку. Не вставляет ссылку в тело страницы и не заменяет существующие файлы. |
| `docmost_attach_file` | `page_id`, `file_name`, `mime_type`, `content_base64`, `expected_content_sha256` | Загружает файл, добавляет нативный блок вложения в конец страницы и перечитывает результат. При частичном успехе возвращает ошибку `FILE_ATTACH_PARTIAL` с ID файла; повторная загрузка запрещена до проверки результата. |
| `docmost_patch_page` | `page_id`, `expected_content_sha256`, `edits` | Точечные замены текста/абзаца/ячейки по индексам `content`; проверка хеша, повторное чтение перед записью и read-back. Остальной JSON сохраняется. |
| `docmost_update_page` | `page_id`, `title?`, `markdown?`, `operation=replace` | Меняет заголовок и/или Markdown. `operation`: `replace`, `append`, `prepend`; нужен хотя бы `title` или `markdown`. |
| `docmost_update_page_json` | `page_id`, `content`, `expected_content_sha256` | Полностью заменяет ProseMirror JSON. Хеш из предшествующего `docmost_get_page` обязателен; при несовпадении возвращает `PAGE_CONTENT_CONFLICT` без записи. |
| `docmost_duplicate_page` | `page_id` | Дублирует страницу и всё поддерево в текущем пространстве. |
| `docmost_copy_page_to_space` | `page_id`, `space_id` | Копирует страницу и всё поддерево в другое пространство. |
| `docmost_move_page` | `page_id`, `position`, `parent_page_id?`, `move_to_root=false` | Перемещает внутри пространства. `position` — base62 fractional index длиной 5–12; родитель и `move_to_root=true` взаимоисключающие. |
| `docmost_move_page_to_space` | `page_id`, `space_id` | Перемещает страницу и поддерево в корень другого пространства. |
| `docmost_delete_page` | `page_id`, `confirm=true` | Перемещает страницу и поддерево в корзину; безвозвратное удаление недоступно. |
| `docmost_create_page_comment` | `page_id`, `text`, `parent_comment_id?` | Добавляет plain-text комментарий к странице либо один ответ на корневой комментарий. Каждая строка текста становится отдельным абзацем. |
| `docmost_update_page_comment` | `comment_id`, `text` | Полностью заменяет текст собственного комментария сервисного пользователя. |
| `docmost_delete_page_comment` | `comment_id`, `confirm=true` | Удаляет конкретный комментарий после явного подтверждения. Docmost разрешит это автору комментария или администратору пространства. |

## Выбор операции обновления

- `replace`: полностью заменить Markdown; непосредственно перед вызовом повторно прочитать
  страницу и остановиться при обнаружении изменений.
- `append`: добавить переданный Markdown в конец существующего содержания.
- `prepend`: добавить переданный Markdown в начало существующего содержания.
- Изменение только заголовка: передать `title` без `markdown`; значение `operation` тогда не
  влияет на содержимое.

## JSON: обязательный безопасный маршрут

JSON принимается только объектом с корнем `{"type": "doc", "content": [...]}`, а не строкой.
Используйте его для нативного оформления, а не вместо обычного Markdown.
Готовые валидируемые фрагменты и композиции перечислены в
[`prosemirror-patterns.md`](prosemirror-patterns.md).

1. `docmost_get_page` → взять `content` и `content_sha256`.
2. Изменить минимум узлов/marks, сохраняя остальные attrs и IDs.
3. `docmost_validate_page_json` → не записывает документ.
4. `docmost_update_page_json` → передать неизменённый исходный `expected_content_sha256`.
5. Проверить `verified` и фактический сохранённый хеш. При конфликте перечитать документ;
   не пытаться автоматически повторить замену.

JSON update всегда использует `format=json` и `operation=replace`; append/prepend намеренно
не публикуются. Валидатор ограничивает размер 10 MiB, глубину 128 и 100 000 узлов, а
окончательную проверку вложенности выполняет схема Docmost.

## Инструменты версии 0.14.0

| Инструмент | Параметры и результат |
| --- | --- |
| `docmost_check_compatibility` | Без параметров. Сравнивает версии сервера, настройки API и схемы. |
| `docmost_get_page_blocks` | `page_id`, `start=0`, `limit=20`. Возвращает диапазон и хеш всей страницы. |
| `docmost_list_page_history` | `page_id`. Сохранённые редакции. |
| `docmost_get_page_version` | `history_id`. Содержимое редакции. |
| `docmost_diff_page_versions` | `before_id`, `after_id`. Заголовки и индексы различающихся блоков одной страницы. |
| `docmost_list_backlinks` | `page_id`, `direction` со значением `incoming` или `outgoing`. |
| `docmost_list_page_labels` | `page_id`. Метки документа. |
| `docmost_list_labels` | Метки страниц рабочего пространства. |
| `docmost_list_trash` | `space_id`. Удалённые страницы пространства. |
| `docmost_resolve_comment` | `comment_id`, `resolved=true` закрывает обсуждение, `false` открывает снова. |
| `docmost_add_page_labels` | `page_id`, `names` со списком названий. |
| `docmost_remove_page_label` | `page_id`, `label_id`, `confirm=true`. |
| `docmost_restore_page` | `page_id`, `confirm=true`. Восстанавливает страницу из корзины. |

Новые списки принимают `limit` от 1 до 100 и `cursor`. Для последних четырёх
инструментов нужен явный запрос пользователя.

### Структурные правки

В `docmost_patch_page` передайте свежий `expected_content_sha256` и одну
операцию верхнего уровня в массиве `edits`. Индексы отсчитываются от нуля.

- `{"operation":"insert_block","path":[1],"block":{"type":"paragraph"}}` вставляет абзац перед вторым блоком. Индекс, равный числу блоков, добавляет в конец.
- `{"operation":"move_block","path":[1],"destination":0}` ставит второй блок первым.
- `{"operation":"delete_block","path":[1],"confirm":true}` удаляет второй блок. Документ должен сохранить хотя бы один блок.

После каждого изменения перечитайте страницу. При конфликте сравните текущие
данные с исходными и пересчитайте индексы.
