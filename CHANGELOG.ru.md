# Журнал изменений

[English](CHANGELOG.md) | **Русский**

Здесь фиксируются все заметные изменения. Формат следует
[Keep a Changelog](https://keepachangelog.com/ru/1.1.0/), проект использует
[Semantic Versioning](https://semver.org/lang/ru/).

Каждый pull request поднимает `VERSION` и добавляет новый раздел сюда и в
`CHANGELOG.md`. Тест версии и CI падают, если последний раздел не совпадает с
версией.

## [0.1.0] - 2026-12-05

### Добавлено

- Единый дашборд на origin control: обзор, модели, Activity, метрики, логи и
  диагностика без перехода в Grafana или UI llama-swap.
- Управление движком: load, unload, unload all, pause, resume, профили,
  детали `/running`, снимок железа и логи движка.
- Страницы Explore для Prometheus и Loki с произвольными PromQL и LogQL
  запросами за диапазон.
- Таймлайн состояний моделей, графики хоста и панели контейнеров cAdvisor.
- Потоковый текстовый playground для любой запускаемой модели с system
  prompt, temperature и ограничением max tokens.
- SemVer репозитория в `VERSION`, двуязычный changelog и проверка bump версии
  в PR.

### Безопасность

- Мутации движка требуют явного подтверждения в UI и отклоняют браузерный
  `Origin`, не совпадающий с хостом control.
- Playground и действия с движком используют API-ключ сервера; дашборд
  остаётся только для LAN/VPN, потому что у порта control нет авторизации.
