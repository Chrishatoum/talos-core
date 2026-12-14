"""Phase 7 configuration: Telegram transport, submission label and runtime mode."""

import pytest

from talos.config import load_installation
from talos.errors import ConfigError
from tests.layout import Layout

SUBMISSION = """
[telegram.submission]
classification = "{classification}"
domain = "university"
category = "deadlines"
criteria = ["Covers every listed exam", "Fits the stated week"]
"""


def _telegram(layout: Layout, body: str, submission: str = "internal") -> str:
    return (
        layout.config_text()
        + "\n[telegram]\nallowed_user_ids = [111]\nallowed_chat_ids = [111]\n"
        + body
        + SUBMISSION.format(classification=submission)
    )


def test_defaults_are_simulated(layout: Layout) -> None:
    config = load_installation(
        layout.write_config(_telegram(layout, "")), package_dir=layout.package
    ).config
    assert config.runtime.mode == "simulated"
    assert config.telegram is not None
    assert config.telegram.transport == "simulated"
    assert config.telegram.submission is not None
    assert config.telegram.submission.review_level == "independent_and_owner"
    assert len(config.telegram.submission.criteria) == 2


@pytest.mark.parametrize("classification", ["public", "restricted", "secret", "unknown"])
def test_submission_label_must_be_internal_or_confidential(
    layout: Layout, classification: str
) -> None:
    text = _telegram(layout, "", submission=classification)
    with pytest.raises(ConfigError, match="classification"):
        load_installation(layout.write_config(text), package_dir=layout.package)


def test_submission_domain_must_be_registered(layout: Layout) -> None:
    text = _telegram(layout, "").replace('domain = "university"', 'domain = "finance"')
    with pytest.raises(ConfigError, match="submission"):
        load_installation(layout.write_config(text), package_dir=layout.package)


@pytest.mark.parametrize("count", [0, 9])
def test_submission_needs_one_to_eight_criteria(layout: Layout, count: int) -> None:
    criteria = ", ".join(f'"criterion {n}"' for n in range(count))
    original = 'criteria = ["Covers every listed exam", "Fits the stated week"]'
    text = _telegram(layout, "").replace(original, f"criteria = [{criteria}]")
    with pytest.raises(ConfigError, match="criteria"):
        load_installation(layout.write_config(text), package_dir=layout.package)


def test_token_file_must_be_inside_the_config_root(layout: Layout) -> None:
    for outside in (layout.state / "telegram-token", layout.code / "telegram-token"):
        text = _telegram(layout, f'token_file = "{outside}"\n')
        with pytest.raises(ConfigError, match="token_file"):
            load_installation(layout.write_config(text), package_dir=layout.package)
    inside = layout.config / "telegram-token"
    config = load_installation(
        layout.write_config(_telegram(layout, f'token_file = "{inside}"\n')),
        package_dir=layout.package,
    ).config
    assert config.telegram is not None
    assert config.telegram.token_file == inside


def test_bot_api_needs_a_token_file(layout: Layout) -> None:
    text = _telegram(layout, 'transport = "bot-api"\n')
    with pytest.raises(ConfigError, match="token_file"):
        load_installation(layout.write_config(text), package_dir=layout.package)


@pytest.mark.parametrize("ids", ["[true]", "[0]", '["111"]', "[1.5]"])
def test_telegram_ids_are_integers_not_booleans(layout: Layout, ids: str) -> None:
    text = _telegram(layout, "").replace("allowed_user_ids = [111]", f"allowed_user_ids = {ids}")
    with pytest.raises(ConfigError, match="allowed_user_ids"):
        load_installation(layout.write_config(text), package_dir=layout.package)


def test_runtime_mode_is_simulated_only(layout: Layout) -> None:
    text = layout.config_text() + '\n[runtime]\nmode = "live"\n'
    with pytest.raises(ConfigError, match="runtime"):
        load_installation(layout.write_config(text), package_dir=layout.package)


def test_errors_never_echo_the_token_file_path(layout: Layout) -> None:
    text = _telegram(layout, f'token_file = "{layout.state}/sekrit-name"\n')
    with pytest.raises(ConfigError) as caught:
        load_installation(layout.write_config(text), package_dir=layout.package)
    assert "sekrit" not in str(caught.value)


@pytest.mark.parametrize(
    ("users", "chats"),
    [
        ("[111]", "[-100123, 111]"),
        ("[111]", "[222]"),
        ("[111]", "[0]"),
    ],
)
def test_allowed_chats_are_the_allowed_users_private_chats(
    layout: Layout, users: str, chats: str
) -> None:
    """Notifications go to the first allowed chat, so every allowed chat must be the private
    chat of an allowed user (positive id equal to a user id): never a group (fail closed)."""
    text = _telegram(layout, "").replace(
        "allowed_user_ids = [111]\nallowed_chat_ids = [111]",
        f"allowed_user_ids = {users}\nallowed_chat_ids = {chats}",
    )
    with pytest.raises(ConfigError, match="allowed_chat_ids"):
        load_installation(layout.write_config(text), package_dir=layout.package)
