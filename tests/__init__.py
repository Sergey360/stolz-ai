"""Acceptance and regression tests use a disposable per-user resource registry."""

import atexit
import tempfile
from pathlib import Path
from workbench import resources

_registry = tempfile.TemporaryDirectory(prefix="stolz-test-claims-")
atexit.register(_registry.cleanup)
resources.DIRECTORY = Path(_registry.name).resolve() / "user"
