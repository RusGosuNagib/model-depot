# Runbook агента — Model Depot

[English](AGENTS.md) | **Русский**

Ты обслуживаешь депо моделей на хосте с llama-swap. Следуй этому документу,
не импровизируй.

## Цель

Один OpenAI-совместимый эндпоинт `http://<host>:8080/v1`, где:

- запрос запускает нужную модель по требованию;
- одновременно загружена только одна модель;
- простаивающие модели выгружаются по настроенному TTL;
- GGUF-файлы, положенные в `MODELS_DIR/<model-id>/`, обнаруживаются
  автоматически;
- инвентарь и решение о fit считаются по реальным файлам и реальному железу,
  а не по захардкоженному списку.

## Жёсткие правила

1. **Никогда не коммить `.env`, веса моделей, `config/llama-swap.yaml`,
   `config/inventory.json` или `config/resources.json`.**
2. **Никогда не правь сгенерированный `config/llama-swap.yaml` руками.** Правь
   `MODELS_DIR/<model-id>/overrides.yaml` или `config/defaults.yaml` и запускай
   `refresh`.
3. **Никогда не выставляй `/v1` в интернет.** Только LAN или VPN.
4. **Не меняй `STOP_SCOPE` на `docker` или `all`** на общей машине без явного
   разрешения: это останавливает инфраструктуру, которой могут пользоваться
   другие проекты.
5. **Пини образы.** `bootstrap` превращает тег в digest; сохраняй его.
6. **Одна модель за раз** — это фича, а не баг. Не добавляй вторую
   одновременную модель, если оператор не попросил.
7. **Документация двуязычная.** Никогда не меняй английский гайд без парного
   русского в том же коммите. Смотри раздел ниже.

## Двуязычная документация

Любое изменение документации делается сразу на двух языках в одном коммите.
Английская версия — каноническая; переводи с неё на русский, а не переписывай
английскую с русского.

| Английский | Русский |
| --- | --- |
| `README.md` | `README.ru.md` |
| `AGENTS.md` | `AGENTS.ru.md` |
| `docs/PLATFORMS.md` | `docs/PLATFORMS.ru.md` |
| `docs/ADDING-A-MODEL.md` | `docs/ADDING-A-MODEL.ru.md` |
| `docs/MONITORING.md` | `docs/MONITORING.ru.md` |
| `docs/TROUBLESHOOTING.md` | `docs/TROUBLESHOOTING.ru.md` |
| `docs/BACKLOG.md` | `docs/BACKLOG.ru.md` |
| `docs/INSTALL.md` | `docs/INSTALL.ru.md` |
| `platforms/macos/README.md` | `platforms/macos/README.ru.md` |

После правки обоих файлов:

1. Запусти `python scripts/docs_sync.py --update`.
2. Закоммить английский файл, русский файл и `docs/translations.json`.

`python scripts/docs_sync.py --check` должен проходить. CI и pre-commit hook
запускают его, поэтому одностороннее изменение документации не пройдёт.

## Развёртывание

### Windows 11

```powershell
.\platforms\windows\bootstrap.ps1 -ModelsDir D:\llm\models -InstallHostExporter
```

Если скрипт просит перезагрузку — перезагрузись и войди. Scheduled task
продолжит автоматически. Затем:

```powershell
.\platforms\windows\server.ps1 doctor
.\platforms\windows\server.ps1 verify
```

### Linux

```bash
./platforms/linux/bootstrap.sh --models-dir /srv/models
./platforms/linux/server.sh doctor
./platforms/linux/server.sh verify
```

## Добавление модели

1. Скачай GGUF в `MODELS_DIR/<model-id>/`. Одна модель на папку.
2. Если модель split — держи все шарды в одной папке.
3. Если модель vision — положи `mmproj-*.gguf` рядом.
4. Если нужен tool calling, работа только на CPU, фиксированный контекст или
   дополнительные флаги — добавь `overrides.yaml` в папку.
5. Запусти `refresh`.
6. Убедись через `GET /v1/models`, что ID модели появился.

## Критерии приёмки

Запусти `verify`. Он должен показать:

- каждая модель есть в `/v1/models`;
- холодный старт меньше 90 секунд на модель (или оператор принял это время);
- 10 свопов подряд проходят без OOM;
- `/running` пуст после `POST /api/models/unload`;
- память освобождена (нет зависших процессов `llama-server`);
- tool calling работает для моделей с `tools: true`.

## Когда что-то падает

- **Модель не загружается:** `GET /logs/stream/upstream`, затем
  `docs/TROUBLESHOOTING.ru.md`.
- **OOM:** посмотри вердикт fit в `config/inventory.json`; уменьши `context`,
  снизь `gpu_layers` или поставь `device: cpu`.
- **Новая модель не появляется:** проверь логи сканера
  (`docker compose logs control`), имя папки и расширение `.gguf`.
- **Медленный холодный старт:** смотри раздел про NTFS bind-mount в
  `docs/TROUBLESHOOTING.ru.md`.

## Не делай

- Не пиши список моделей руками.
- Не включай вторую модель, чтобы «стало быстрее».
- Не отключай API-ключ.
- Не запускай стек от `root` на Linux-хостах, которыми пользуются другие люди.
