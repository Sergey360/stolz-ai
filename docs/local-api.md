# GigaCode как локальный API

Служба из Stolz AI 2.0.0 позволяет тестировать текстовые приложения через установленный GigaCode CLI. Клиент подключается к этому компьютеру. Сам CLI работает с настроенным сервисом GigaCode, может вести собственную историю и расходовать квоту. Используйте данные, разрешённые для вашей среды. Рабочее место должно допускать такое использование CLI.

Настройки авторазрешений и субагента относятся к задачам Stolz AI. В этом API запросы инструментов и интерактивные вопросы по-прежнему отклоняются.

## Начало работы

С версии 2.15.1 новый профиль называется `StolzAI` в Windows и macOS, `stolz-ai` в Linux. Если у вас уже есть один профиль прежней версии, Stolz AI продолжит работать в нём. При нескольких профилях укажите нужную папку через `--home` перед командой. Команда `.\gigasdlc.cmd profile` на Windows или `./gigasdlc profile` на Mac показывает фактический путь без запуска службы. Не переносите базу и настройки автоматически. Для клиентских примеров используйте каталог именно запущенной службы.

Для отдельного GigaCode2API запускайте `giga2api` и используйте его собственный файл подключения. Встроенный режим по-прежнему принимает `aw api` и `aw api-models`.

1. Распакуйте приложение. Убедитесь, что `gigacode --version` доступен под вашей учётной записью. Если вход истёк, откройте обычный GigaCode, выполните штатный вход в браузере и вернитесь к API.
2. На Windows откройте `Start-API.cmd` или запустите `.\gigasdlc.cmd api`. На Mac выполните `./gigasdlc api` в терминале. Оставьте окно открытым. Интерфейс задач можно не запускать.
3. В другом терминале выполните `.\gigasdlc.cmd api-models` или `./gigasdlc api-models`. Команда показывает точные ID и уровни без генерации текста. Пустой `reasoning_efforts` означает, что для этой модели нужно опустить настройку усилия.
4. Подключите приложение по файлу `api.json`. Для остановки нажмите Ctrl+C в окне API. При каждом новом запуске служба заменяет ключ, поэтому перечитайте файл в приложении.

| Параметр | Значение |
|---|---|
| Адрес по умолчанию | `http://127.0.0.1:8765/v1` |
| Новый профиль Windows с 2.15.1 | `%LOCALAPPDATA%\StolzAI\api.json` |
| Новый профиль macOS с 2.15.1 | `~/Library/Application Support/StolzAI/api.json` |
| Пользовательский профиль | `api.json` в папке `--home` |
| Поля | `base_url` и `api_key`. В HTTP нужен `Authorization: Bearer <api_key>` |

Пользуйтесь личным каталогом профиля. Не отправляйте ключ в чат, Git, диагностические логи или переменные общего окружения. В приложении используйте отдельный экземпляр клиента. Отключите прокси для соединения с локальной службой в этом клиенте. Не меняйте общие сетевые настройки. Вызовы с заголовком Origin, в том числе из браузерного JavaScript, отклоняются. Подключайтесь из серверной части приложения, работающей на этом компьютере.

Если порт занят, используйте `.\gigasdlc.cmd --port 8877 api`. Для установки вне PATH укажите полный путь, например `.\gigasdlc.cmd --agent "C:\Tools\gigacode.cmd" api`. При назначенном профиле добавляйте одинаковый `--home` ко всем командам. В строгом режиме действует закреплённый изолированный исполнитель.

Используйте доверенный локальный профиль. На Windows файл ключа создаётся с отдельными правами для владельца, SYSTEM и администраторов. Требуется файловая система с поддержкой ACL. На Mac нужен личный каталог с режимом 0700. Если программа аварийно закрылась, оставшийся файл сам по себе не подтверждает работу процесса. Сначала запустите службу заново.

## Первая проверка в PowerShell

Выполните из папки приложения. Если служба запущена с явным профилем, передайте тот же `--home` команде `profile`. Первая команда HTTP получает каталог. Последняя отправляет **один синтетический запрос**. Содержимое ключа на экран не выводится. При нескольких моделях выберите запись по точному ID.

```powershell
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$apiHome = & .\gigasdlc.cmd profile
if ($LASTEXITCODE -ne 0 -or -not $apiHome) { throw 'Choose the active profile before connecting' }
$cfg = Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $apiHome 'api.json') | ConvertFrom-Json
if ($cfg.base_url -notmatch '^http://127\.0\.0\.1:\d+/v1$') { throw 'Unexpected endpoint' }
$headers = @{ Authorization = 'Bearer ' + $cfg.api_key }
$catalog = Invoke-RestMethod -Uri "$($cfg.base_url)/models" -Headers $headers -TimeoutSec 195 -MaximumRedirection 0
$catalog.data | Select-Object id, reasoning_efforts
if (-not $catalog.data) { throw 'No available models' }
$m = $catalog.data[0]
$payload = @{ model = $m.id; messages = @(@{ role='user'; content='Return only the number 4192' }) }
if ($m.reasoning_efforts) { $payload.reasoning_effort = $m.reasoning_efforts[0] }
$body = [Text.Encoding]::UTF8.GetBytes(($payload | ConvertTo-Json -Depth 6 -Compress))
$reply = Invoke-RestMethod -Method Post -Uri "$($cfg.base_url)/chat/completions" -Headers $headers -ContentType 'application/json' -Body $body -TimeoutSec 195 -MaximumRedirection 0
$reply.choices[0].message.content
```

## Пример приложения с OpenAI SDK для Python

В этом примере библиотеки `openai` и `httpx` уже присутствуют в самом приложении. Службе они не нужны. Пример делает два обращения к модели. Для обычного ответа Responses подходит `client.responses.create(**params).output_text`. В Chat с `stream=True` читайте `chunk.choices[0].delta.content`, учитывая пустой фрагмент при завершении.

Сохраните пример как `client.py`. Путь к профилю передаётся первым аргументом. В PowerShell используйте `python client.py "$apiHome"` с каталогом из предыдущего шага. На Mac получите путь командой `./gigasdlc profile` и передайте его в `python3 client.py "/полный/путь/к/профилю"`. При явном выборе профиля укажите тот же `--home` команде `profile`.

```python
import json
import re
import sys
from pathlib import Path

import httpx
from openai import OpenAI

if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
    raise SystemExit("Укажите полный путь к профилю службы")
home = Path(sys.argv[1])
cfg = json.loads((home / "api.json").read_text(encoding="utf-8"))
if not re.fullmatch(r"http://127\.0\.0\.1:[0-9]+/v1", cfg["base_url"]):
    raise ValueError("Unexpected endpoint")

with OpenAI(base_url=cfg["base_url"], api_key=cfg["api_key"], max_retries=0,
            http_client=httpx.Client(trust_env=False, timeout=195)) as client:
    models = client.models.list().data
    if not models:
        raise RuntimeError("No available models")
    for item in models:
        print(item.id, item.reasoning_efforts)
    model = models[0]  # Или выберите полученный ID явно.
    levels = model.reasoning_efforts
    level = "medium" if "medium" in levels else next(iter(levels), None)
    effort = {"reasoning_effort": level} if level else {}
    chat = client.chat.completions.create(
        model=model.id, messages=[{"role": "user", "content": "Сколько будет 6 × 7?"}],
        **effort,
    )
    print(chat.choices[0].message.content)

    params = dict(model=model.id, input="Назови три цвета", store=False)
    if level:
        params["reasoning"] = {"effort": level}
    with client.responses.stream(**params) as stream:
        for event in stream:
            if event.type == "response.output_text.delta":
                print(event.delta, end="", flush=True)
            elif event.type == "error":
                raise RuntimeError(event.message)
        result = stream.get_final_response()
        if result.status != "completed":
            raise RuntimeError("Incomplete response")
```

## Совместимость и ограничения

| Запрос | Поддержка |
|---|---|
| `GET /v1/models` | `data[].id` и расширение `reasoning_efforts` каждой модели |
| `POST /v1/chat/completions` | `model`, `messages`, `reasoning_effort`, `stream`, `stream_options.include_usage` |
| `POST /v1/responses` | `model`, `input` как строка или сообщения, `instructions`, `reasoning.effort`, `stream` |
| История | `system`, `developer`, `user`, `assistant`, последняя запись `user`. Строки или части `text` в Chat и `input_text` в Responses. Для прежней реплики ассистента Responses допускается `output_text` |
| Хранение | В запросе допустимо `store=false`. Историю передаёт приложение. Новый процесс и новый диалог на каждое обращение |

Форматы соответствуют текстовому подмножеству [Chat Completions](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create) и [Responses](https://developers.openai.com/api/docs/guides/streaming-responses/). CLI получает список ролей в одном текстовом запросе и добавляет свои инструкции. Приоритет системных указаний может отличаться. Не полагайтесь на него как на механизм разграничения доступа. Служба не предоставляет инструменты, изображения, JSON schema, embeddings, `previous_response_id`, `temperature` и лимиты генерации в токенах. Такие опции вызывают ошибку. Статистика использования берётся из доступных данных CLI.

Уровни `low`, `medium`, `high`, `xhigh`, `max` показываются только при подтверждении самим CLI. Отсутствие параметра оставляет выбор за CLI. Уровень `max` зависит от CLI и поддержки в конкретном клиенте. Управление усилием не раскрывает внутренние рассуждения. На Windows проверялся CLI 26.11.141. На рабочей машине ориентируйтесь на текущий каталог.

Лимиты на экземпляр — один вызов вместе с каталогом, до 256 КиБ JSON, до 350 000 символов ответа и `turnSeconds` из политики, обычно 180 секунд. Вызов может занять несколько секунд ещё до первого текста. При обрыве потока отбросьте незавершённый результат. Признак успеха Chat — `finish_reason=stop` и `[DONE]`. Для Responses дождитесь `response.completed`. Служба не повторяет генерацию. Каждый повтор клиентом после потери ответа может снова расходовать квоту.

## Диагностика

| Ответ | Действие |
|---|---|
| 400, `model_not_found` или `unsupported_effort` | Получите каталог заново и проверьте параметры выбранной модели. При ошибке `invalid_parameter` смотрите поле `param`. |
| 401 | Перечитайте локальный ключ после перезапуска API. Это отдельный ключ службы. |
| 403 | Используйте точный адрес из файла, без Origin. При `policy_denied` обратитесь к владельцу политики. |
| 413 или 429 | Сократите запрос или дождитесь конца текущего вызова. |
| 502 | Проверьте совместимость CLI и завершение сеанса. Подмена модели, инструменты или чужой идентификатор запрещают выдачу результата. |
| 503, `login_required` | Выполните штатный вход в GigaCode. |
| 503, `cli_unavailable` или `cli_incompatible` | Проверьте доступность команды CLI, версию и поддержку stream-json, получения и выбора моделей. |
| 504 | Истекло время выполнения. Отдельно выясните состояние CLI и доступность его сервиса. |

API учитывает запреты `api`, `cli`, `steps` и `analysis` в `disabled`. При обязательных `allowedRoots`, `requiredSkills`, `requireSpec` или `requiredCheck` выполнение без контекста проекта блокируется. Записи `projects` для базовых веток не открывают доступ к этим репозиториям. Не ослабляйте политику для прохождения проверки.
