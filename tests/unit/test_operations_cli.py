"""Local command output is allowlisted, including failures with sensitive paths."""

from pathlib import Path

import pytest

from talos.memory.database import Database
from talos.operations.__main__ import main
from tests.layout import Layout


def installation(layout: Layout, monkeypatch: pytest.MonkeyPatch) -> Path:
    # Config loader must bind to the running package; use the real checkout code root.
    from talos import operations

    package = Path(operations.__file__).parents[1]
    config = layout.write_config(layout.config_text(code=package.parents[1]))
    database = Database.open(layout.state)
    database.close()
    return config


@pytest.mark.parametrize(
    "args",
    [
        ["synthetic-private-marker"],
        ["check", "/x", "--synthetic-private-marker"],
    ],
)
def test_invalid_arguments_do_not_echo_private_values(
    args: list[str],
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as error:
        main(args)
    assert error.value.code == 2
    output = capsys.readouterr()
    assert output.err == "invalid_offline_arguments; use --help\n"
    assert output.out == ""


def test_check_and_error_output(
    layout: Layout,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = installation(layout, monkeypatch)
    assert main(["check", str(config)]) == 0
    assert capsys.readouterr().out == (
        "state_valid; service_readiness_unknown; host_verification_required\n"
    )
    assert main(["check", str(config.parent / "synthetic-secret-marker")]) == 1
    output = capsys.readouterr()
    assert "synthetic-secret-marker" not in output.err
    assert output.err.startswith("offline_operation_failed;")


def test_cli_key_backup_and_quarantine(
    layout: Layout,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    config = installation(layout, monkeypatch)
    key = layout.config / "recovery"
    output_dir = layout.base / "backups"
    output_dir.mkdir(mode=0o700)
    restore_dir = layout.base / "restores"
    restore_dir.mkdir(mode=0o700)
    archive = output_dir / "snapshot"
    assert main(["keygen", str(config), "--key", str(key)]) == 0
    assert (
        main(
            [
                "backup",
                str(config),
                "--key",
                str(key),
                "--output",
                str(archive),
                "--release",
                "a" * 40,
            ]
        )
        == 0
    )
    assert (
        main(
            [
                "quarantine",
                str(config),
                "--key",
                str(key),
                "--source",
                str(archive),
                "--output",
                str(restore_dir / "sealed"),
                "--release",
                "a" * 40,
            ]
        )
        == 0
    )
    assert "sealed_quarantine" in capsys.readouterr().out


def test_cli_rejects_output_in_application_roots(
    layout: Layout,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = installation(layout, monkeypatch)
    with pytest.raises(SystemExit):
        main(
            [
                "backup",
                str(config),
                "--key",
                str(layout.config / "recovery"),
                "--output",
                str(layout.state / "unsafe"),
                "--release",
                "a" * 40,
            ]
        )
