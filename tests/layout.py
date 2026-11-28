"""Throwaway four-root layout under a temporary directory."""

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Layout:
    base: Path
    code: Path
    vault: Path
    state: Path
    config: Path

    @property
    def package(self) -> Path:
        return self.code / "src" / "talos"

    def roots(self) -> dict[str, Path]:
        return {
            "code": self.code,
            "vault": self.vault,
            "state": self.state,
            "config": self.config,
        }

    def config_text(self, **overrides: Path | str) -> str:
        paths = {**self.roots(), **overrides}
        storage = "\n".join(f'{role} = "{path}"' for role, path in paths.items())
        return (
            "schema_version = 1\n"
            'domains = ["university"]\n'
            'categories = ["deadlines"]\n\n'
            f"[storage]\n{storage}\n"
        )

    def write_config(self, text: str | None = None) -> Path:
        target = self.config / "talos.toml"
        target.write_text(text if text is not None else self.config_text())
        target.chmod(0o600)
        return target


def make_dir(path: Path, mode: int = 0o700) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(mode)
    return path


def make_layout(base: Path) -> Layout:
    code = make_dir(base / "talos-core", 0o755)
    make_dir(code / "src" / "talos", 0o755)
    return Layout(
        base=base,
        code=code,
        vault=make_dir(base / "talos-vault"),
        state=make_dir(base / "state"),
        config=make_dir(base / "config"),
    )
