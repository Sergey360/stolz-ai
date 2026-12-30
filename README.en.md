# Stolz AI

[Русский](README.md) · [Run locally](#run-locally) · [Contribute](CONTRIBUTING.md) · [Build a sample adapter](ADAPTERS.md)

Stolz AI keeps a project’s conversations, file changes and checks together. A local service manages the queue. Close the browser tab and come back while your agent works.

**[Download Stolz AI 2.17.0](https://github.com/Sergey360/stolz-ai/releases/tag/v2.17.0)**. Choose the Windows x64 ZIP, the macOS DMG for Apple Silicon (arm64) or Intel (x64), or the Linux x64 AppImage or tar.gz. Desktop includes Python, the local service, browser interface and `stolz` command. Windows and macOS may restrict launch. There is no verified publisher signature or Apple notarization.

For a browser-only setup with Python 3.12 or 3.13 installed, download `Stolz-AI.pyz` and run `python Stolz-AI.pyz`. On macOS or Linux use `python3` if needed. For setup with an agent or a local build, choose `Stolz-AI-source.zip`.

**New in 2.17.0.** [Switch the executor in a chat](docs/guide.md#handoff), prepare a fallback for a quota refusal, or compare up to three reviews of the same code. Open **Participants** to see who will receive your task.

**Project folders.** To work with notes and code from separate projects in the same chat, [add extra folders](docs/guide.md#extra-directories) to your main project once. Select read or edit access for new tasks.

Since 2.15.1, Desktop can restart the local service after a crash when the profile is free. Closing a window leaves work running. Use **Window settings → Stop Stolz AI** to review unfinished work and stop the service for that profile.

Since 2.15.0, [share a pipeline](SHARING.md#english) in one file. Recipients can compare versions, create a separate local copy and choose their own models. Try the [two-note example](examples/outline.stolz.json) offline first.

Since 2.14.0 you can choose an operation for audio, scans or video, or set up Anthropic Messages. Test each new operation with the intended model before using project data. Video needs an external FFmpeg executable. See the [connection contracts](ADAPTERS.md#claude-isolation).

**Build a pipeline.** Select part of a reply and click **Run with…** to send it to another model. Add a return to the same author or continue manually. Open **Pipelines** in the browser to save a sequence, change connections or review a result. Steps run one at a time. Saving a pipeline, assignments, run state or attachment capabilities requires storage format 10 or later. Imported pipelines and project origin records require format 13.

**[Files and images](docs/guide.md#materials).** Try **Pipelines → Text and image** to prepare a ZIP on your own device without calling a model. Select **Map** to see how each file reaches its recipients. After changing a version, rerun just the steps that depended on it.

**Build a team for a task.** In your browser, open **Settings → Teams → Create team**. Have Codex CLI edit code, ask Qwen Code CLI to review it, and send feedback back to the original Codex session. You can also use an API model to plan or review. Check recipients and project access before starting. One worker slot is enough.

**Work in the terminal.** With the service running, open a second terminal and run `python Stolz-AI.pyz tui --lang en`. For scripts, use `task` commands with JSON output and `task watch TASK_ID --jsonl` for a JSON Lines event stream.

Open a project, task or subtask in a separate window to follow two conversations side by side. Each window has a color and number. If two windows edit the same draft, compare the versions and choose which one to keep.

**Try it without an account.** Select **Tutorial** in the lower left. Follow a price calculation that rounds 1.6 down to 1, inspect the change and see what the checks cover. The example runs on local fixtures. It uses no model and leaves your projects alone.

![Tutorial showing the change to a rounding function and its results in the light theme](public/media/example-en.png)

## Run locally

Use Python 3.12 or 3.13 with its standard library. Extract the source archive into a permanent folder. Run these commands from the directory containing `START.md`. If the launcher cannot find Python, set `GIGA_PYTHON` to the interpreter’s absolute path.

| Action | PowerShell on Windows | macOS or Linux |
| --- | --- | --- |
| Test the installation | `.\stolz.cmd self-test` | `sh ./stolz self-test` |
| Open Stolz AI | `.\stolz.cmd` | `sh ./stolz` |
| Create start and stop shortcuts | `.\stolz.cmd shortcuts` | `sh ./stolz shortcuts` |
| Find your profile | `.\stolz.cmd profile` | `sh ./stolz profile` |
| Stop an idle service | `.\stolz.cmd stop` | `sh ./stolz stop` |

Starting with 2.15.1, a new profile uses `StolzAI` on Windows and macOS or `stolz-ai` on Linux. An existing profile stays in its original folder. Run `stolz profile` to see the path. If several profiles exist, select one with `--home` before the command.

To switch languages, open **Настройки** (Settings), choose English in the general settings and save. You can also create shortcuts from Settings. To use a setup agent, ask it to follow [START.md](START.md). Keep your profile and any personal decision policy outside version control. Stop the service and back up your working profile before an upgrade.

## Work on a project

1. Choose one supported command-line agent in Settings and sign in through that client. Stolz AI can use GigaCode CLI, Codex CLI or Qwen Code CLI. Connection tests and available features depend on the installed version. An API model can handle an individual text step. Check which provider will receive your content before you send it.
2. Add a project folder. Start with a question or describe a specific change. OpenSpec is optional for ordinary conversations unless your project policy requires it. To use subtasks and scenario checks, select an OpenSpec change. Separate working trees require Git.
3. Inspect changes and checks in **Details**. You can enable a second review session. A follow-up message continues the conversation when the selected connection supports it.

**GigaCode Auto grants broad permissions.** This mode approves routine tool requests, including shell commands with the process user’s permissions. Use it only with trusted projects and instructions.

## Which product do I need?

| Product | When to use it |
| --- | --- |
| Stolz AI | Use the ready-to-run app or [build Desktop from source](desktop/README.md). Open **Pipelines in browser** from the sidebar to use the same profile without losing your desktop draft. Linux has no tray, global shortcut or system notifications |
| [Stolz AI Skills](https://github.com/Sergey360/stolz-ai-skills) | Install separate agent instructions for context management and checks if you want them |
| [Terminal](docs/terminal.md) | Run `stolz tui --lang en` for the interactive client or `stolz task --help --lang en` for command examples. The guide is in Russian. |
| Stolz AI Bridge | Run a standalone text API for GigaCode CLI with `giga2api` from its own distribution. The main application also has a separately started [text API](docs/local-api.md) via `stolz api` |

Installing the application does not install Skills or launch Bridge. The API does not expose the task queue or automatic approvals. Older launchers and package names remain for existing profiles.

## Build and report problems

Run `python -B tools/package.py --product workbench --target core` to build a single file for an installed Python interpreter. See [the contribution guide](CONTRIBUTING.md) for tests and [the security policy](SECURITY.md) for private reporting. The detailed guides in `docs` and the Desktop build guide are in Russian.

## License

Stolz AI is licensed under [Apache-2.0](LICENSE). See [materials and notices](MATERIALS.md) for the scope of the license and third-party terms.
