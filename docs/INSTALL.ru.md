# Установка Model Depot

[English](INSTALL.md) | **Русский**

Этот гайд проводит чистую машину до работающего депо моделей. Эталонный путь —
Windows 11 с NVIDIA; Linux и macOS разобраны в конце.

## Требования

- Windows 11 build 22000 или новее, права администратора.
- Свежий NVIDIA-драйвер с поддержкой WSL2.
- Виртуализация включена в BIOS/UEFI.
- Интернет и доступ к приватному репозиторию.
- Свободное место под модели (например, `D:\llm\models`).
- Машина должна оставаться залогиненной: Docker Desktop работает в сессии
  пользователя.
- Включи **Docker Desktop -> Settings -> General -> Start Docker Desktop when
  you sign in**. У стека есть `restart: unless-stopped`, но он помогает только
  после запуска движка.

Если установку выполняет агент, человек должен подтвердить первый UAC-запрос и
не давать пользовательской сессии завершиться.

## Получить репозиторий

Репозиторий приватный. Через GitHub CLI:

```powershell
winget install --id GitHub.cli -e --accept-package-agreements --accept-source-agreements
gh auth login
gh repo clone RusGosuNagib/model-depot
cd model-depot
```

Без `gh` — через Git Credential Manager или fine-grained токен только на чтение:

```powershell
git clone https://github.com/RusGosuNagib/model-depot.git
cd model-depot
```

## Windows 11: bootstrap

Запусти из PowerShell. Скрипт сам запросит повышение прав через UAC.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\platforms\windows\bootstrap.ps1 -ModelsDir D:\llm\models -InstallHostExporter
```

Если прямой запуск `.\platforms\windows\bootstrap.ps1` или `server.ps1`
блокируется execution policy, используй форму
`powershell -NoProfile -ExecutionPolicy Bypass -File ...` выше. Ярлыки на
рабочем столе уже делают это.

Bootstrap выполняет шаги:

1. Проверяет Windows 11, виртуализацию, RAM, диск и сеть.
2. Ставит WSL2 и Docker Desktop, если их нет.
3. Проверяет проброс GPU внутри контейнера.
4. Выбирает образ llama-swap под GPU и драйвер, затем пинит его по digest.
5. Генерирует `.env` с `API_KEY` и паролем Grafana.
6. Добавляет правило фаервола для API-порта.
7. Ставит `windows_exporter` для метрик хоста, если передан
   `-InstallHostExporter`.
8. Собирает control-образ и образ llama-swap — llama-server вместе с движком
   Strata — рендерит первый конфиг, поднимает стек и создаёт ярлыки на рабочем
   столе.

Образ llama-swap собирается локально из `docker/strata`, поэтому первый запуск
скачивает оба базовых образа и идёт на несколько минут дольше, чем pull.
Дайджест в `.env` должен быть сборкой llama.cpp новее 0.2.x, иначе Qwen4 не
загрузится; свежий bootstrap пинит текущий тег, а на существующей установке
можно перезапустить bootstrap или поправить `LLAMA_SWAP_IMAGE`. Strata
добавляет том `strata_data`: первый запуск Strata-модели готовит там пак
(5–8 минут на bind mount), а следующие запуски его переиспользуют.

Может потребоваться перезагрузка. Скрипт регистрирует scheduled task
`Model-Depot-Bootstrap` и продолжает после входа. Если продолжения не было —
запусти ту же команду ещё раз.

## После перезагрузки

Войди, дождись запуска Docker Desktop и проверь:

```powershell
.\platforms\windows\server.ps1 doctor
```

`doctor` должен сообщить о Docker, GPU, портах и конфигурации без фатальных
ошибок.

Задача продолжения — `Model-Depot-Bootstrap`. Её вывод дописывается в
`%TEMP%\model-depot-bootstrap.log`. Если задача завершилась с ненулевым кодом,
потому что Docker Desktop не был готов после входа, запусти Docker Desktop
вручную и повтори ту же команду bootstrap — она идемпотентна:

```powershell
docker desktop start
powershell -NoProfile -ExecutionPolicy Bypass -File .\platforms\windows\bootstrap.ps1 -ModelsDir D:\llm\models -InstallHostExporter
```

## Память Docker Desktop

Контейнер моделей и стек мониторинга живут в Docker/WSL-виртуалке. Если она
слишком мала, CPU-модели не загрузятся, даже когда на хосте есть RAM.

Выстави **Docker Desktop -> Settings -> Resources -> Advanced** примерно 80%
RAM хоста (для 32 ГБ это 24–25 ГБ), затем перезапусти стек:

```powershell
.\platforms\windows\server.ps1 stop
.\platforms\windows\server.ps1 start
```

Docker Desktop с WSL2 backend берёт лимит памяти из
`%UserProfile%\.wslconfig`, а не из `settings-store.json`. Эффективная настройка
выглядит так:

```ini
[wsl2]
memory=25GB
```

`bootstrap.ps1 -ConfigureMemory` умеет обновить `.wslconfig` и выполнить
`wsl --shutdown` автоматически, но это всё ещё экспериментально, а
`wsl --shutdown` останавливает все WSL-дистрибутивы на машине. Ручной путь
избегает неожиданного простоя:

```powershell
# отредактируй %UserProfile%\.wslconfig, затем:
wsl --shutdown
docker desktop start
docker info --format '{{.MemTotal}}'
```

Проверь, что Docker показывает примерно запрошенную память, прежде чем
запускать `refresh` и `verify`.

## Добавить модели

Одна модель — одна папка:

```text
D:\llm\models\
  qwen3-14b\
    Qwen3-14B-Q4_K_M.gguf
    overrides.yaml
  inkling-2-mini\
    Inkling-2-mini-IQ2_XXS.gguf
```

Найди GGUF, который уже скачал LM Studio:

```powershell
Get-ChildItem "$env:USERPROFILE\.lmstudio\models" -Recurse -Filter *.gguf
Get-ChildItem "$env:USERPROFILE\.cache\lm-studio\models" -Recurse -Filter *.gguf
```

Скопируй файл или сделай hardlink, если источник и `D:` на одном томе. Между
разными томами hardlink не работает.

Для модели с tool calling, например Qwen3-14B, добавь `overrides.yaml`:

```powershell
@"
tools: true
context: 16384
"@ | Set-Content D:\llm\models\qwen3-14b\overrides.yaml
```

Сканер также опрашивает папку каждые 60 секунд. Чтобы обновить немедленно:

```powershell
.\platforms\windows\server.ps1 refresh
```

Проверь `http://localhost:8080/v1/models` и `http://localhost:8080/ui`.

## Приёмка

```powershell
.\platforms\windows\server.ps1 verify
```

<a href="assets/diagrams/ru/12-use-cases.png"><img src="assets/diagrams/ru/12-use-cases.png" alt="Прецеденты" width="100%"></a>

*Прецеденты: doctor, preflight, refresh и verify. [Editable source](DIAGRAMS.ru.md)*

Для более строгой проверки:

```powershell
.\platforms\windows\server.ps1 verify -Swaps 10
```

Первый холодный старт может занять 30–90 секунд на модель. Модели с вердиктом
`too_big` не появляются в `/v1/models`; причину смотри в
`config/inventory.json`.

## Подключить OpenCode

Узнай IP сервера через `ipconfig` (IPv4-адрес). Прочитай API-ключ на сервере:

```powershell
Get-Content .env | Select-String '^API_KEY='
```

Направь провайдер OpenCode на сервер и перечисли ID из `/v1/models`:

```jsonc
{
  "providers": {
    "model-depot": {
      "name": "Model Depot",
      "package": "@opencode/ai/providers/openai-compatible",
      "env": ["MODEL_DEPOT_API_KEY"],
      "settings": {
        "baseURL": "http://192.168.1.50:8080/v1",
        "headerTimeout": 900000,
        "chunkTimeout": false
      },
      "models": {
        "qwen3-14b": { "name": "Qwen3 14B" },
        "inkling-2-mini": { "name": "Inkling 2 mini" }
      }
    }
  }
}
```

На ноутбуке задай ключ и проверь эндпоинт:

```bash
export MODEL_DEPOT_API_KEY="..."
curl http://192.168.1.50:8080/v1/models -H "Authorization: Bearer $MODEL_DEPOT_API_KEY"
```

Если запрос не проходит, проверь сетевой профиль Windows. Bootstrap создаёт
правило фаервола для профиля Private; сеть Public его блокирует.

## Пуск и остановка

Ярлыки на рабочем столе:

- **Model Depot — Start**
- **Model Depot — Stop**
- **Model Depot — Status**
- **Model Depot — Refresh**

Ручные команды:

```powershell
.\platforms\windows\server.ps1 start
.\platforms\windows\server.ps1 stop
.\platforms\windows\server.ps1 status
```

`STOP_SCOPE` по умолчанию `stack`: останавливается только этот compose-проект.
Ставь `docker` или `all` только на выделенной машине; эти режимы гасят Docker
Desktop и WSL, что может задеть другие проекты.

Чтобы освободить RAM/CPU для игр или другой нагрузки, останови всё осознанно:

```powershell
.\platforms\windows\server.ps1 stop-all -Force
```

`stop-all` останавливает compose-стек, Docker Desktop, WSL, `windows_exporter`
и `wslservice` (оба становятся `Manual`). Это затрагивает другие
Docker/WSL-проекты, поэтому нужен явный `-Force`. Для изменения служб может
потребоваться UAC. Вернуть:

```powershell
Start-Service wslservice
docker desktop start
.\platforms\windows\server.ps1 start
Start-Service windows_exporter
Set-Service windows_exporter -StartupType Automatic
```

`server.ps1 start` сам запускает `wslservice`, если он остановлен, но
`windows_exporter` остаётся в Manual, пока его не запустить явно.

## Мониторинг

- `http://<server>:8080/ui` — модели, логи и playground llama-swap.
- `http://localhost:3000` на сервере — Grafana; пароль в `.env`.
- `http://localhost:9090` на сервере — Prometheus.

Bootstrap открывает в фаерволе только API-порт. Для удалённой Grafana добавь
правило осознанно или используй Tailscale/VPN.

## Решение проблем

Начни с `doctor` и логов контейнеров:

```powershell
.\platforms\windows\server.ps1 doctor
docker compose logs control llama-swap
```

Если GPU не виден, проверь драйвер, WSL2-бэкенд Docker Desktop и сам контейнер:

```powershell
docker run --rm --gpus all nvidia/cuda:12.4.0-base-ubuntu22.04 nvidia-smi
```

- **PowerShell блокирует скрипт:** запускай через `powershell -ExecutionPolicy
  Bypass -File ...`.
- **Приватный репозиторий не клонируется:** выполни `gh auth login` или
  используй токен.
- **Модель слишком большая:** уменьши `context`, поставь `device: cpu` или
  возьми меньший квант.
- **Мало памяти Docker:** смотри раздел про Docker Desktop выше.
- **OpenCode не подключается:** проверь IP, API-ключ и профиль фаервола.

## Linux

Нужны Docker Engine и NVIDIA container toolkit. Затем:

```bash
git clone https://github.com/RusGosuNagib/model-depot.git
cd model-depot
./platforms/linux/bootstrap.sh --models-dir /srv/models --install-exporter
```

`server.sh` предоставляет те же команды `start`, `stop`, `status`, `refresh`,
`doctor` и `verify`. `server.sh install-service` добавляет systemd-юнит.

## macOS

macOS запускает сервер моделей нативно через Metal; Docker используется только
для мониторинга. Этот путь экспериментальный. Смотри
[platforms/macos/README.ru.md](../platforms/macos/README.ru.md).
