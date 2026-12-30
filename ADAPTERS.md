# Как добавить подключение к агенту

[English](#build-an-adapter)

В [учебном адаптере](examples/adapter.py) нет сети, команд ОС и ключей. Он отвечает заданной строкой и отказывает в операциях, которые не поддерживает. Тест регистрирует его только на время проверки. В настройках приложения этот агент не появится.

1. В отдельной копии запустите `python -B -m unittest tests.test_adapter_example`. В [тесте](tests/test_adapter_example.py) найдите каталог моделей и проверку получателя (`recipient`).
2. Добавьте второй вымышленный идентификатор модели в `MODELS`. Дополните ожидаемый список в тесте каталога. Повторите команду. Убедитесь, что смена получателя по-прежнему останавливает запрос до отправки.
3. Опишите возможности реального клиента в изменении OpenSpec. Укажите доступные режимы, ограничения, способ входа, что уходит за пределы проекта и как подтвердить продолжение сеанса. Отдельно опишите случай, когда версия клиента не поддерживает функцию.

Для внешнего CLI создайте `Connection` с уникальным идентификатором. В [реестре](workbench/providers.py) добавьте подключение в `PROFILES` и `EXTERNAL`, а адаптер в `Registry.adapters`. Предусмотрите проверку разрешений и [управление сеансом](workbench/cli_agents.py). Сохраняйте выбранные программу, учётную запись, получателя и модель. Если связь оборвалась после отправки, сначала выясните судьбу запроса. При смене получателя остановитесь. Не переносите запрос на другую модель автоматически.

Перед включением в интерфейс проверьте доступ проекта, повторный вход, выбор модели, отказ каталога, обрыв до и после отправки, ограничения прав и независимый сеанс рецензента. Функции, которые клиент не подтвердил, оставьте отключёнными. Для обычного HTTP-запроса к модели посмотрите [текстовые шаги](docs/guide.md#api-models).

<a id="claude-isolation"></a>
## Изолированный запуск Claude Code

Для разового текста и рецензии нужен доверенный исполняемый файл, который вы изолировали от проекта и проверили на своей машине. Такой файл в комплект не входит. Не указывайте путь к обычному CLI вместо него. Служба не включает права автора. Условия запуска и формат ответа описаны ниже.

# Build an adapter

The [offline example](examples/adapter.py) returns a fixed response without network access, commands or credentials. Only the [test](tests/test_adapter_example.py) registers it. Running the test leaves the application’s provider list unchanged.

1. Run `python -B -m unittest tests.test_adapter_example` from a separate source copy. Look for the model catalog and the recipient check.
2. Add another synthetic ID to `MODELS` and extend the expected model list in the catalog test. Run the same command. A changed recipient must still block dispatch.
3. For an actual provider, document the supported modes, sign-in boundary, data sent, session continuity and failure cases in OpenSpec. For an external CLI, add its unique `Connection` to `PROFILES` and `EXTERNAL` and its adapter to `Registry.adapters` in [providers.py](workbench/providers.py). Review the [managed session](workbench/cli_agents.py), project permissions and executable binding.

Keep the selected program, account, recipient and model stable. Stop on a changed binding. Resolve an uncertain dispatch before retrying. Test sign-in renewal, model selection, catalog failure, disconnection on either side of dispatch, limited permissions and a separate review session. Keep unconfirmed capabilities disabled. An HTTP text step has its own [configuration](docs/guide.md#api-models).

## Claude Code launcher contract

Configure `isolatedClaude` in the local `policy.json` only after testing the boundary. The owner supplies a separate supervisor that enforces process isolation, an ephemeral home, a single account and fixed outbound access on the host. An ordinary installation or a script echoing the handshake cannot establish those guarantees. Stolz AI does not install a supervisor, run a sign-in flow or give this client a project-author role.

| Setting | Required value |
| --- | --- |
| `argv` | A one-element array with the absolute path of the supervisor, outside all project roots. On Windows this must be an executable |
| `sha256` and `clientSha256` | Lowercase 64-character hexadecimal digests of the supervisor and isolated CLI respectively |
| `account` and `recipient` | An opaque, stable 64-character lowercase hexadecimal account identifier and the permitted service host. Keep credentials inside the isolated environment |
| `model`, `version` and `isolation` | Exact model ID, exact CLI version like `2.1.358` and `claude-text-v1` |
| `billing` | Optional. Use the same `group`, `daily` and optional `maxUsd` values as other connections billed to the same account |

On an explicit check the supervisor must handle `--stolz-isolation` by returning one JSON object with `isolation`, `clientSha256`, `account`, `recipient`, `version` and `controls`. The last field is the sorted list `["ephemeral","fixedEgress","noDelegates","noFiles","noHooks","noMcp","noPlugins","noTools"]`. Refuse mismatches **before reading standard input**. For `--stolz-claude CLIENT_SHA256 ACCOUNT RECIPIENT` verify the same policy and execute only the [permitted probes and one-turn flags](workbench/claude.py) in a fresh sandbox. The client must support the [Claude Code options](https://code.claude.com/docs/en/cli-reference) used in that file. Keep plugins, hooks, project configuration, other sessions, tools and delegation unavailable even if a managed installation enables them.

Return exit code 77 for a missing login. Pass the UTF-8 prompt via standard input, with no logging. For a successful single turn return a JSON result with the exact session ID, `num_turns: 1`, `subtype: "success"`, `is_error: false`, no permission denials, only the selected entry in `modelUsage` and a non-empty text result. Kill the full child tree on cancellation. See the [synthetic boundary tests](tests/test_claude.py) for rejection cases. The CLI and the independent [Messages endpoint](https://platform.claude.com/docs/en/api/messages/create) have distinct credentials and permissions.

## Media endpoints

The [operation registry](workbench/studio_actions.py) binds an input type, result type, protocol and version. A model name alone grants no permission. Each new operation requires a successful owner-approved example for that binding. Trials do not run during discovery or import.

- [Audio transcription](https://developers.openai.com/api/reference/resources/audio/subresources/transcriptions/methods/create) uses a multipart upload. [Speech](https://developers.openai.com/api/reference/resources/audio/subresources/speech/methods/create) must return WAV. [Sound effects](https://elevenlabs.io/docs/api-reference/text-to-sound-effects/convert) use a separate profile with `pcm_24000`.
- Scan extraction requires image input and strict JSON Schema. [Video analysis](https://docs.vllm.ai/en/latest/features/multimodal_inputs/) requires Chat Completions with inline MP4 data in a `video_url` part.
- The [video creation path](https://developers.openai.com/api/docs/guides/video-generation) uses `/videos`, polling by ID and same-origin download. An initial image additionally needs `/files`, a validated `file_id` and deletion of that specific upload. The optional `POST /videos/{id}/cancel` extension must be explicitly enabled by the owner. Never infer cancellation from a local stop or from a delete response.
