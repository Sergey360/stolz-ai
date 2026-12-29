# Как предложить изменение

[English](#contributing-to-stolz-ai)

Для обычного предложения или ошибки [откройте задачу](https://github.com/Sergey360/stolz-ai/issues). Укажите, что вы делали, какой результат ожидали и что получилось. Для ошибки приложите короткий пример на вымышленных данных. Для новой функции опишите задачу пользователя и один случай, когда действие нужно остановить. Об уязвимости сообщите [приватно](SECURITY.md).

## Подготовить правку

1. Работайте в своей ветке или отдельной копии. Для нового поведения создайте изменение в `openspec/changes`. В предложении опишите цель, в сценариях — действие и результат, в плане — проверки. Уже описанные требования есть в [каталоге требований](docs/distribution.md). Для нового подключения начните с [учебного адаптера](ADAPTERS.md).
2. Воспроизведите проблему в изолированном тесте. Исправьте её и покажите, как приложение ведёт себя при отказе. Не включайте в пример рабочий профиль, ключи, частные адреса, настоящие переписки и проекты.
3. Для проверки нужны Python 3.12 или 3.13 и Git. Из корня проекта выполните команды ниже. На некоторых системах команда интерпретатора называется `python3`. Для проверки спецификаций нужен OpenSpec CLI. Для отдельных браузерных тестов нужны Playwright и Chromium.

```sh
python -B -m workbench self-test
python -B -m unittest tests.test_adapter_example
python -B -m unittest discover -s tests -t .
python -B tools/package.py --product workbench --target core
```

Если меняли спецификации, выполните `openspec validate --all --strict --no-interactive`. В предложении укажите проверенные операционные системы, версии программ, результаты и пропущенные сценарии. Для обычного теста не нужны вход в реальную модель или доступ к системе сборки проекта.

## Авторство и проверка

При отправке правки для включения в Stolz AI действуют условия раздела 5 [Apache-2.0](LICENSE), если вы явно не указали иное или не заключили отдельное соглашение. Убедитесь, что у вас есть право передать правку. Для сторонних материалов укажите источник, версию, условия и внесённые изменения. Сохраняйте сведения об авторах. Перед включением изменений в ядро сопровождающий отдельно проверяет права и при необходимости согласует их с автором.

При рассмотрении правки сопровождающий запускает проверки в отдельном окружении без ключей, личного профиля и доступа к публикации. После рецензии согласованные изменения попадают в общую ветку разработки с указанием авторства и ссылки на предложение. Появление в выпуске отмечается отдельно.

# Contributing to Stolz AI

For a feature request or a bug, [open an issue](https://github.com/Sergey360/stolz-ai/issues). Describe the steps, expected behavior and actual result using synthetic data. For new behavior, include a case that must stop safely. Report vulnerabilities through the [private reporting process](SECURITY.md).

1. Work on a branch or a separate copy. For a behavior change, add an OpenSpec proposal, scenarios and test plan under `openspec/changes`. For a new provider, start with the [offline adapter exercise](ADAPTERS.md).
2. Write an isolated regression test. Keep credentials, personal settings, real projects and transcripts out of fixtures and reports. List the origins, versions, licenses and modifications of third-party material.
3. Use Python 3.12 or 3.13 and Git. Run the four commands above at the project root. For specification changes also run `openspec validate --all --strict --no-interactive` with OpenSpec CLI. Optional browser checks use Playwright and Chromium. Record the platforms, versions, results and any checks skipped.

Under section 5 of [Apache-2.0](LICENSE), intentional submissions for inclusion are licensed under the same terms unless you explicitly state otherwise or have a separate agreement. Make sure you can submit the work. Maintainers review rights and attribution before merging changes to the core and may need a separate agreement. Maintainers run checks in an isolated environment without credentials or release access. Accepted changes retain authorship and a reference to the original proposal. Inclusion in a published version is a separate step.
