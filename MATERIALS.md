# Компоненты Stolz AI

[English](#distribution-scope)

[Apache-2.0](LICENSE) распространяется на код Stolz AI и общих модулей текстового API в этом комплекте, а также на оригинальные документацию, примеры и графику проекта. При распространении сохраняйте [уведомления](NOTICE). Права на товарные знаки регулирует раздел 6 лицензии. Для сторонних материалов действуют их собственные условия.

| Компонент | Состав |
| --- | --- |
| Приложение | Служба на Python, веб-интерфейс, общий код текстового API, исходники отдельного настольного клиента, примеры и проверки |
| OpenSpec | [Уведомление MIT](THIRD-PARTY/OpenSpec-LICENSE.txt) для материалов OpenSpec. Сам CLI устанавливается отдельно |
| Python | Для исходников и PYZ используется интерпретатор пользователя. Переносимые комплекты с Python требуют отдельных уведомлений для среды и включённых библиотек |
| Desktop | [Список зависимостей Rust](desktop/Cargo.lock) фиксирует версии. Исходники сторонних библиотек и готовая настольная программа в архив исходников не входят |
| Внешние клиенты | GigaCode CLI, Codex CLI, Qwen Code CLI, Claude Code CLI и учётные записи провайдеров пользователь подключает отдельно. Для них действуют условия поставщиков |
| Видео | Для проверки MP4 пользователь отдельно устанавливает FFmpeg. Исполняемый файл и кодеки в комплект не входят |

Снимки интерфейса показывают встроенный учебный пример. Для [локальной сборки](docs/distribution.md) достаточно установить зависимости выбранного варианта.

# Distribution scope

The [Apache License 2.0](LICENSE) covers the original code (including this distribution’s shared API modules), documentation, examples and artwork of Stolz AI. Retain the [notices](NOTICE) on redistribution. See section 6 for trademarks. Third-party terms apply to their respective materials.

The source package contains the local service, browser interface, shared text API modules, Rust desktop client sources, examples and tests. [OpenSpec’s MIT notice](THIRD-PARTY/OpenSpec-LICENSE.txt) covers OpenSpec materials. The CLI is external. Source and PYZ users supply Python. Distributions with a bundled runtime require their own notices. The [Cargo lockfile](desktop/Cargo.lock) lists package versions. The archive contains neither vendored Rust crates nor a compiled desktop client. Provider programs and accounts are separate. Video validation requires an external FFmpeg installation. No FFmpeg binary or codec is bundled. Screenshots use the built-in tutorial.
