import pytest

from talos.__main__ import main
from tests.layout import Layout


def run(layout: Layout, *argv: str, env: dict[str, str] | None = None) -> int:
    return main(list(argv), env=env or {}, package_dir=layout.package)


def test_check_config_succeeds(layout: Layout, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(layout, "check-config", str(layout.write_config())) == 0
    assert "configuration OK" in capsys.readouterr().out


def test_path_can_come_from_the_environment(layout: Layout) -> None:
    env = {"TALOS_CONFIG": str(layout.write_config())}
    assert run(layout, "check-config", env=env) == 0


def test_failure_is_explained_without_a_traceback(
    layout: Layout, capsys: pytest.CaptureFixture[str]
) -> None:
    layout.vault.chmod(0o755)
    assert run(layout, "check-config", str(layout.write_config())) == 1
    captured = capsys.readouterr()
    assert "vault root" in captured.err
    assert "Traceback" not in captured.err
    assert captured.out == ""


def test_missing_path_is_explained(layout: Layout, capsys: pytest.CaptureFixture[str]) -> None:
    assert run(layout, "check-config") == 1
    assert "TALOS_CONFIG" in capsys.readouterr().err


@pytest.mark.parametrize("domains", ['[["x"]]', "[{ a = 1 }]"])
def test_malformed_registry_shape_is_explained_without_a_traceback(
    layout: Layout, capsys: pytest.CaptureFixture[str], domains: str
) -> None:
    text = layout.config_text().replace('domains = ["university"]', f"domains = {domains}")
    assert run(layout, "check-config", str(layout.write_config(text))) == 1
    captured = capsys.readouterr()
    assert "domains" in captured.err
    assert "Traceback" not in captured.err
    assert captured.out == ""
