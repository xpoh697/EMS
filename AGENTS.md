# Project Rules — EMS

## Orchestration & Subagents
- Роли и модели берутся из глобального плагина `dev-team` (`~/.gemini/config/plugins/dev-team`). Ниже — копия на случай, если плагин отключён.
- **Главный агент = `lead-architect`:** любой новый запрос, задача или баг-репорт главный агент сразу передаёт субагенту `lead-architect` (без самостоятельной реализации). `lead-architect` планирует, реализует изменения и сам оркеструет остальные роли по цепочке ниже.
- **Закреплённые модели ролей (не менять без указания пользователя):**

  | Роль | Где запускается | Модель | Effort |
  | :--- | :--- | :--- | :--- |
  | `lead-architect` | `invoke_subagent` (Antigravity) | Gemini 4 Neon | `pro` |
  | `devops-release` | `invoke_subagent` (Antigravity) | Gemini 4 Hydrogen | `flash_lite` |
  | `code-reviewer` | OpenRouter MCP `send-message` | `deepseek/deepseek-v4.1-flash-1214` | `reasoning_effort: medium` |
  | `sre-security` | OpenRouter MCP `send-message` | `deepseek/deepseek-v4.1-flash-1214` | `reasoning_effort: medium` |
  | `qa-tester` | OpenRouter MCP `send-message` | `deepseek/deepseek-v4.1-flash-1214` | `reasoning_effort: medium` |
  | `doc-writer` | OpenRouter MCP `send-message` | `qwen/qwen4-35b-a3b` | `reasoning_effort: low` |

- **Как вызывать OpenRouter-роли:** через `call_mcp_tool` (server `openrouter`, tool `send-message`) с `model` из таблицы, `system` = описание роли и формат ответа, `message` = вся нужная информация (`git diff`, содержимое файлов, вывод `pytest`). OpenRouter-модели не имеют доступа к файлам и терминалу: контекст собирает и передаёт вызывающий агент, он же применяет предложенные правки.
  - `qa-tester`: `pytest tests/` запускает локально вызывающий агент, а DeepSeek анализирует вывод, находит причины падений и предлагает/пишет тесты.
  - `doc-writer`: получает дифф и текущие `*.md`, возвращает готовый текст правок документации.
- **Цепочка для сложных/архитектурных задач:** дебаты `lead-architect` (предложение) ↔ `sre-security` (критика/риски) → реализация (`lead-architect`) → параллельно `code-reviewer` + `sre-security` → `qa-tester` → `doc-writer` → `devops-release`.
- **Формат отчёта в чате:** вывод любого субагента оформляй с указанием роли, модели и effort:
  `QA TESTER [model: deepseek/deepseek-v4.1-flash-1214, effort: medium]: ...`, `LEAD ARCHITECT [model: Gemini 4 Neon, effort: pro]: ...` (аналогично для `SRE/SECURITY`, `CODE REVIEWER`, `DOC WRITER`, `DEVOPS/RELEASE`).

## Project Gates
- **Тесты:** после изменений в коде (`custom_components/ems/**`, `tests/**`, скрипты) обязателен прогон `pytest tests/` с кодом `0` (запрещено ослаблять проверки или считать задачу завершённой при падении тестов). Для правок только в `*.md` тесты не запускай.
- **Деплой:** `deploy.ps1` (или синхронизация в `\\192.168.100.5\config\custom_components\ems`) разрешён только после успешного `pytest tests/`.
- **Git:** после завершения и проверки изменений коммить только рабочие файлы проекта (без временных файлов) и пушь в `origin/main`.
