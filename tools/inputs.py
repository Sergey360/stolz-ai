"""Only these first-party files may become executable members of a bundle."""

from pathlib import Path, PurePosixPath
import stat


# Approved examples in the source kit only. Never executable bundle inputs.
TUTORIAL_SCREENS = ("public/media/example-ru.png", "public/media/example-en.png")
SOURCE_HELP = (
    "README.en.md",
    "CONTRIBUTING.md",
    "SECURITY.md",
    "ADAPTERS.md",
    "MATERIALS.md",
    "SHARING.md",
    "examples/outline.stolz.json",
    "examples/__init__.py",
    "examples/adapter.py",
    "tests/test_adapter_example.py",
    *TUTORIAL_SCREENS,
)

# A source transfer contains neither Cargo configuration nor vendored code.
NATIVE_SOURCES = (
    "desktop/Cargo.toml",
    "desktop/Cargo.lock",
    "desktop/src/main.rs",
    "desktop/src/bundle.rs",
    "desktop/src/console.rs",
    "desktop/src/editor.rs",
    "desktop/src/ipc.rs",
    "desktop/src/lab.rs",
    "desktop/src/render.rs",
    "desktop/src/window_render.rs",
    "desktop/src/report.rs",
    "desktop/src/workspace.rs",
    "desktop/src/windows.rs",
    "desktop/src/indicator.rs",
    "desktop/src/shutdown.rs",
    "desktop/src/tray_windows.rs",
    "desktop/src/tray_linux.rs",
    "desktop/src/tray_macos.rs",
    "desktop/platform/menubar.m",
)

SHARED = (
    "gigacode2api/__init__.py",
    "gigacode2api/api_cli.py",
    "gigacode2api/api_formats.py",
    "gigacode2api/api_key.py",
    "gigacode2api/files.py",
    "gigacode2api/local_api.py",
    "gigacode2api/lock.py",
    "gigacode2api/policy.py",
    "gigacode2api/protocol.py",
    "gigacode2api/runner.py",
)

APP = (
    "workbench/__init__.py",
    "workbench/__main__.py",
    "workbench/agent_protocol.py",
    "workbench/api_profiles.py",
    "workbench/api_steps.py",
    "workbench/api_transport.py",
    "workbench/cli_agents.py",
    "workbench/initiative_roots.py",
    "workbench/initiative_evidence.py",
    "workbench/initiative_queue.py",
    "workbench/initiatives.py",
    "workbench/initiative_planner.py",
    "workbench/initiative_plan.py",
    "workbench/initiative_store.py",
    "workbench/bootstrap.py",
    "workbench/bootstrap_tools.py",
    "workbench/bootstrap_paths.py",
    "workbench/bootstrap_net.py",
    "workbench/bootstrap_git.py",
    "workbench/bootstrap_archive.py",
    "workbench/claude.py",
    "workbench/clients.py",
    "workbench/volumes.py",
    "workbench/probes.py",
    "workbench/readiness.py",
    "workbench/codex.py",
    "workbench/qwen.py",
    "workbench/conversation.py",
    "workbench/delivery.py",
    "workbench/desktop_link.py",
    "workbench/service_owner.py",
    "workbench/service_shutdown.py",
    "workbench/engine.py",
    "workbench/features.py",
    "workbench/giga.py",
    "workbench/integration.py",
    "workbench/indicator.py",
    "workbench/local_api.py",
    "workbench/memo.py",
    "workbench/models.py",
    "workbench/native.py",
    "workbench/operations.py",
    "workbench/owner_policy.py",
    "workbench/packets.py",
    "workbench/parallel.py",
    "workbench/paths.py",
    "workbench/pipeline.py",
    "workbench/planning.py",
    "workbench/preferences.py",
    "workbench/directories.py",
    "workbench/routing.py",
    "workbench/handoff.py",
    "workbench/panel.py",
    "workbench/profile.py",
    "workbench/progress.py",
    "workbench/provider_budget.py",
    "workbench/providers.py",
    "workbench/questions.py",
    "workbench/removal.py",
    "workbench/research.py",
    "workbench/resources.py",
    "workbench/review.py",
    "workbench/review_inputs.py",
    "workbench/review_protocol.py",
    "workbench/role_calls.py",
    "workbench/blueprints.py",
    "workbench/material_transfer.py",
    "workbench/materials.py",
    "workbench/raster.py",
    "workbench/studio_actions.py",
    "workbench/studio_files.py",
    "workbench/studio_media.py",
    "workbench/studio_protocol.py",
    "workbench/studio_exchange.py",
    "workbench/studio_trials.py",
    "workbench/studio_template.py",
    "workbench/studio_sharing.py",
    "workbench/studio_origins.py",
    "workbench/studio_remote.py",
    "workbench/studio_decoder.py",
    "workbench/scenario_versions.py",
    "workbench/scenario_calls.py",
    "workbench/scenario_store.py",
    "workbench/scenarios.py",
    "workbench/teams.py",
    "workbench/runner.py",
    "workbench/scope.py",
    "workbench/server.py",
    "workbench/shell_link.py",
    "workbench/shortcuts.py",
    "workbench/stages.py",
    "workbench/static/api-models.js",
    "workbench/static/teams.js",
    "workbench/static/directories.js",
    "workbench/static/routing.js",
    "workbench/static/studio.js",
    "workbench/static/studio-actions.js",
    "workbench/static/studio-sharing.js",
    "workbench/static/studio-run.js",
    "workbench/static/studio-map.js",
    "workbench/static/studio-history.js",
    "workbench/static/studio-materials.js",
    "workbench/static/drafts.js",
    "workbench/static/icon.svg",
    "workbench/static/index.html",
    "workbench/static/locale-en.json",
    "workbench/static/locale.js",
    "workbench/static/mark-dark.svg",
    "workbench/static/mark.svg",
    "workbench/static/markdown.js",
    "workbench/static/open-view.js",
    "workbench/static/open-studio.js",
    "workbench/static/plans.js",
    "workbench/static/settings.js",
    "workbench/static/readiness.js",
    "workbench/static/initiatives.js",
    "workbench/static/initiative_forms.js",
    "workbench/static/bootstrap.js",
    "workbench/static/stolz.icns",
    "workbench/static/stolz.ico",
    "workbench/static/style.css",
    "workbench/static/tasks.js",
    "workbench/static/ui.js",
    "workbench/static/views.js",
    "workbench/static/widgets.js",
    "workbench/store.py",
    "workbench/terminal.py",
    "workbench/terminal_edit.py",
    "workbench/terminal_forms.py",
    "workbench/terminal_help.py",
    "workbench/terminal_history.py",
    "workbench/terminal_io.py",
    "workbench/terminal_layout.py",
    "workbench/terminal_output.py",
    "workbench/terminal_protocol.py",
    "workbench/terminal_requests.py",
    "workbench/terminal_service.py",
    "workbench/terminal_ui.py",
    "workbench/training.py",
    "workbench/turns.py",
    "workbench/views.py",
    "workbench/window.py",
    "workbench/workspace.py",
)

BRIDGE = ("gigacode2api/__main__.py",)

# Only the application distribution has these terms. In the release tree the
# license sits at the root, in the development checkout it has a narrower scope.
APP_TERMS = ("LICENSE", "NOTICE")
OPENSPEC_NOTICE = "THIRD-PARTY/OpenSpec-LICENSE.txt"


def members(product):
    if product.standalone:
        return SHARED + BRIDGE
    return SHARED + APP + APP_TERMS + (OPENSPEC_NOTICE,)


def safe_path(root: Path, name: str):
    """Reject symlinks, junctions and local aliases instead of following them."""
    relative = PurePosixPath(name)
    if (
        relative.is_absolute()
        or not relative.parts
        or str(relative) != name
        or ".." in relative.parts
        or "\\" in name
        or ":" in name
    ):
        raise ValueError("Invalid input path")
    path = root
    for part in relative.parts:
        path = path / part
        try:
            info = path.lstat()
        except OSError:
            raise ValueError("Missing build input") from None
        if (
            stat.S_ISLNK(info.st_mode)
            or getattr(info, "st_file_attributes", 0)
            & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError("Linked build input")
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Expected a single regular input file")
    return path


def sources(product, root):
    """Return the reviewed list in stable order. Ignore interpreter caches alone."""
    selected = members(product)
    allowed = set(selected)
    if not product.standalone:
        # The shared checkout also contains a separate, optional API entry point.
        allowed.update(BRIDGE)
    terms = (root / "public" / "terms").is_dir()
    files = [
        (name, safe_path(root, "public/terms/" + name if terms and name in APP_TERMS else name))
        for name in selected
    ]
    directories = {str(PurePosixPath(p).parent) for p in allowed}
    for module in product.modules:
        for path in (root / module).rglob("*"):
            name = path.relative_to(root).as_posix()
            if "__pycache__" in path.relative_to(root).parts and not path.is_symlink():
                continue
            if name in directories and path.is_dir() and not path.is_symlink():
                continue
            if name not in allowed:
                raise ValueError("Unreviewed application input")
    return files


def documents(product, root):
    standalone_tree = product.standalone and not (root / "workbench").exists()
    for doc in product.documents:
        name = PurePosixPath(doc).name
        yield name, safe_path(root, name if standalone_tree else doc)
