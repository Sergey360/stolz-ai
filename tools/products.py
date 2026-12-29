"""Product boundaries shared by the build and private registry jobs."""

from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "dist"


@dataclass(frozen=True)
class Product:
    module: str
    stem: str
    app: str
    commands: tuple[str, ...]
    registry: str
    documents: tuple[str, ...]

    @property
    def standalone(self):
        return self.module == "gigacode2api"

    @property
    def dist(self):
        return OUT / self.module

    @property
    def modules(self):
        return ("gigacode2api",) if self.standalone else ("gigacode2api", "workbench")

    @property
    def source(self):
        return "Stolz-AI-Bridge-source.zip" if self.standalone else "Stolz-AI-source.zip"

    @property
    def files(self):
        return [
            self.app,
            self.stem + "-windows-x64.zip",
            self.stem + "-macos-arm64.tar.gz",
            self.stem + "-macos-x64.tar.gz",
            self.source,
        ]

    @property
    def marker(self):
        return self.module + "/__init__.py"


PRODUCTS = {
    "workbench": Product(
        "workbench",
        "GigaAISDLC",
        "GigaAISDLC.pyz",
        ("stolz", "gigasdlc", "aw"),
        "giga-ai-sdlc",
        (
            "docs/portable/README.md",
            "docs/portable/DECISION_POLICY.md",
            "docs/guide.md",
            "docs/long-tasks.md",
            "docs/local-api.md",
            "docs/API.md",
            "docs/START.md",
            "docs/auto.md",
            "docs/bitbucket.md",
            "docs/windows.md",
            "docs/policy.example.json",
            "docs/update.md",
        ),
    ),
    "gigacode2api": Product(
        "gigacode2api",
        "GigaCode2API",
        "GigaCode2API.pyz",
        ("giga2api",),
        "gigacode2api",
        (
            "docs/gigacode2api/README.md",
            "docs/gigacode2api/START.md",
            "docs/gigacode2api/local-api.md",
            "docs/gigacode2api/example.py",
        ),
    ),
}
