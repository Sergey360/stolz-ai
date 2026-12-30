"""Offline help and shell completions. No profile, filesystem or provider lookups."""

COMMANDS = {
    "providers": (
        "",
        "Показать подключения и результаты проверок без запуска клиентов.",
        "Show connections and last checks without launching any clients.",
    ),
    "projects": (
        "",
        "Показать доступные проекты и их ID.",
        "List available projects and their IDs.",
    ),
    "list": (
        "[--project ID] [--waiting]",
        "Показать задачи. С --waiting видны только вопросы к вам.",
        "List tasks. Use --waiting for tasks awaiting your reply.",
    ),
    "show": (
        "ID [--node ID]",
        "Прочитать задачу или подзадачу и получить курсор журнала.",
        "Read a task or subtask and get its event cursor.",
    ),
    "watch": (
        "ID [--node ID] [--after CURSOR] [--timeout SEC] [--jsonl]",
        "Следить за событиями. Ctrl+C завершает просмотр.",
        "Follow events. Ctrl+C stops the viewer.",
    ),
    "new": (
        "--project ID --stdin --request-id R [--provider NAME]",
        "Создать задачу в режиме анализа. Передайте текст через stdin.",
        "Create an analysis task. Pass its text on stdin.",
    ),
    "send": (
        "ID [--node ID] --stdin --request-id R",
        "Передать сообщение в корневую задачу или активную подзадачу.",
        "Send a message to the root task or the active subtask.",
    ),
    "answer": (
        "ID [--node ID] --stdin --request-id R",
        "Ответить на текущий вопрос. Передайте JSON через stdin.",
        "Reply to the current question. Pass JSON on stdin.",
    ),
    "receipt": (
        "R",
        "Проверить, приняла ли служба запрос с этим ID.",
        "Check whether the service accepted this request ID.",
    ),
    "completion": (
        "bash|zsh|fish|powershell",
        "Напечатать сценарий автодополнения для оболочки.",
        "Print a shell completion script.",
    ),
}

SHELLS = ("bash", "zsh", "fish", "powershell")


def help_text(group, command, en):
    def tr(ru, english):
        return english if en else ru

    if group == "tui":
        return "stolz [--home PATH] tui\n" + tr(
            "Проекты и задачи. F1 — помощь, N — новая задача, F6 — отправить. Для скриптов используйте stolz task --help.",
            "Projects and tasks. F1 for help, N for a new task, F6 to send. For scripts see stolz task --help.",
        )
    group_suffix = "" if command == "providers" else " task"
    heading = "stolz [--home PATH]" + group_suffix
    if not command:
        lines = [
            tr("Stolz AI · Задачи в терминале", "Stolz AI · Terminal tasks"),
            heading + " " + tr("КОМАНДА [параметры]", "COMMAND [options]"),
            "",
            *(f"  {name:12} {row[2 if en else 1]}" for name, row in COMMANDS.items()),
            "",
            tr("Начните с команды stolz task projects.", "Start with stolz task projects."),
            "stolz task show --help",
        ]
    else:
        row = COMMANDS[command]
        suffix = "" if command in ("completion", "watch") else " [--json]"
        lines = [f"{heading} {command} {row[0]}".rstrip() + suffix, row[2 if en else 1]]
        if command in ("new", "send", "answer", "receipt"):
            lines.extend(
                [
                    tr(
                        "R — уникальный ID запроса. Сохраните его до отправки. Подойдёт UUID без скобок.",
                        "R is a unique request ID. Save it before sending. A UUID without braces works.",
                    ),
                    tr(
                        "Если связь прервалась, проверьте stolz task receipt R.",
                        "If disconnected, check stolz task receipt R.",
                    ),
                ]
            )
        if command == "new":
            lines.append(
                tr(
                    "Если в профиле выбран Codex или Qwen, подтвердите его через --provider codex или --provider qwen.",
                    "If the profile uses Codex or Qwen, confirm it with --provider codex or --provider qwen.",
                )
            )
        if command == "answer":
            lines += [
                tr(
                    "Из ответа show возьмите question.id и revision. Нумерация вариантов начинается с нуля.",
                    "Use question.id and revision from show. Option numbers start at zero.",
                ),
                '{"id":"QUESTION_ID","revision":1,"answers":[{"choices":[0]},{"text":"OK"}]}',
            ]
        if command == "watch":
            lines.append(
                tr(
                    "Без курсора показ начинается с первого события. --timeout задаёт время ожидания новых событий в секундах.",
                    "Without a cursor, start at the first event. --timeout limits idle time in seconds.",
                )
            )
        example = {
            "providers": "providers --json",
            "projects": "projects --json",
            "list": "list --waiting --json",
            "show": "show TASK_ID --json",
            "watch": "watch TASK_ID --after CURSOR --timeout 30 --jsonl",
            "new": "new --project PROJECT_ID --request-id REQUEST_ID --stdin",
            "send": "send TASK_ID --node NODE_ID --request-id REQUEST_ID --stdin",
            "answer": "answer TASK_ID --request-id REQUEST_ID --stdin --json",
            "receipt": "receipt REQUEST_ID --json",
            "completion": "completion powershell",
        }[command]
        lines.extend(["", f"stolz{group_suffix} {example}"])
    lines.extend(
        [
            "",
            tr(
                "Выберите язык через --lang ru или --lang en. Для простого текста используйте --plain.",
                "Select --lang ru or --lang en. Use --plain for plain text.",
            ),
        ]
    )
    return "\n".join(lines)


def completion(shell):
    """Emit only constant words. Neither evaluate arguments nor complete local paths."""
    commands = " ".join(COMMANDS)
    words = "task tui --home --help --version " + commands
    words += " --project --provider --waiting --node --stdin --request-id --after --timeout --json --jsonl --lang --plain --no-color"
    if shell == "bash":
        return """_stolz_complete() {
  local cur="${COMP_WORDS[COMP_CWORD]}"
  COMPREPLY=( $(compgen -W '%s' -- "$cur") )
}
complete -F _stolz_complete stolz ./stolz""".replace("%s", words)
    if shell == "zsh":
        return """#compdef stolz
_stolz_complete() {
  local -a candidates
  candidates=(%s)
  compadd -- "${candidates[@]}"
}
compdef _stolz_complete stolz ./stolz""".replace("%s", words)
    if shell == "fish":
        return "complete -c stolz -f -a '" + words + "'"
    return """Register-ArgumentCompleter -Native -CommandName stolz,stolz.cmd -ScriptBlock {
  param($wordToComplete, $commandAst, $cursorPosition)
  '%s'.Split(' ') | Where-Object { $_.StartsWith($wordToComplete, [StringComparison]::OrdinalIgnoreCase) }
}""".replace("%s", words)
