# Как добавить подключение к агенту

[English](#build-an-adapter)

В [учебном адаптере](examples/adapter.py) нет сети, команд ОС и ключей. Он отвечает заданной строкой и отказывает в операциях, которые не поддерживает. Тест регистрирует его только на время проверки. В настройках приложения этот агент не появится.

1. В отдельной копии запустите `python -B -m unittest tests.test_adapter_example`. В [тесте](tests/test_adapter_example.py) найдите каталог моделей и проверку получателя (`recipient`).
2. Добавьте второй вымышленный идентификатор модели в `MODELS`. Дополните ожидаемый список в тесте каталога. Повторите команду. Убедитесь, что смена получателя по-прежнему останавливает запрос до отправки.
3. Опишите возможности реального клиента в изменении OpenSpec. Укажите доступные режимы, ограничения, способ входа, что уходит за пределы проекта и как подтвердить продолжение сеанса. Отдельно опишите случай, когда версия клиента не поддерживает функцию.

Для внешнего CLI создайте `Connection` с уникальным идентификатором. В [реестре](workbench/providers.py) добавьте подключение в `PROFILES` и `EXTERNAL`, а адаптер в `Registry.adapters`. Предусмотрите проверку разрешений и [управление сеансом](workbench/cli_agents.py). Сохраняйте выбранные программу, учётную запись, получателя и модель. Если связь оборвалась после отправки, сначала выясните судьбу запроса. При смене получателя остановитесь. Не переносите запрос на другую модель автоматически.

Перед включением в интерфейс проверьте доступ проекта, повторный вход, выбор модели, отказ каталога, обрыв до и после отправки, ограничения прав и независимый сеанс рецензента. Функции, которые клиент не подтвердил, оставьте отключёнными. Для обычного HTTP-запроса к модели посмотрите [текстовые шаги](docs/guide.md#api-models).

# Build an adapter

The [offline example](examples/adapter.py) returns a fixed response without network access, commands or credentials. Only the [test](tests/test_adapter_example.py) registers it. Running the test leaves the application’s provider list unchanged.

1. Run `python -B -m unittest tests.test_adapter_example` from a separate source copy. Look for the model catalog and the recipient check.
2. Add another synthetic ID to `MODELS` and extend the expected model list in the catalog test. Run the same command. A changed recipient must still block dispatch.
3. For an actual provider, document the supported modes, sign-in boundary, data sent, session continuity and failure cases in OpenSpec. For an external CLI, add its unique `Connection` to `PROFILES` and `EXTERNAL` and its adapter to `Registry.adapters` in [providers.py](workbench/providers.py). Review the [managed session](workbench/cli_agents.py), project permissions and executable binding.

Keep the selected program, account, recipient and model stable. Stop on a changed binding. Resolve an uncertain dispatch before retrying. Test sign-in renewal, model selection, catalog failure, disconnection on either side of dispatch, limited permissions and a separate review session. Keep unconfirmed capabilities disabled. An HTTP text step has its own [configuration](docs/guide.md#api-models).
