"""The offline dashboard preview: a replay of synthetic runs, with no content and no network."""

import json
import re
from pathlib import Path
from typing import Any

from tests.tools.dashboard_preview import SCENARIOS, build_preview, write_preview


def test_every_scenario_records_frames() -> None:
    runs = build_preview()
    assert [run["title"] for run in runs] == [title for title, _ in SCENARIOS]
    for run in runs:
        assert len(run["frames"]) >= 3, run["title"]
        for frame in run["frames"]:
            assert {"time", "event", "tasks", "workers"} <= set(frame)


def statuses(runs: list[dict[str, Any]], title: str) -> set[str]:
    run = next(r for r in runs if r["title"] == title)
    return {t["status"] for f in run["frames"] for t in f["tasks"]}


def test_the_scenarios_show_what_they_promise() -> None:
    runs = build_preview()
    assert "Pending: awaiting_approval (fake-cloud)" in statuses(runs, "A grant arrives")
    assert "Draft ready · not reviewed" in statuses(runs, "A grant arrives")
    assert "Pending: capacity (fake-cloud)" in statuses(runs, "Waiting for capacity")
    assert "Pending: destination_paused (fake-cloud)" in statuses(runs, "An unavailable worker")
    cancelling = statuses(runs, "Cancellation")
    assert {"Cancelling", "Cancelled · destination held", "Cancelled"} <= cancelling
    parallel = next(r for r in runs if r["title"] == "Parallel branches")
    assert (
        max(sum(1 for t in f["tasks"] if t["status"] == "Running") for f in parallel["frames"]) == 2
    )


def test_review_scenario_frames_show_statuses_without_content() -> None:
    runs = build_preview()
    review = statuses(runs, "Independent review")
    assert {"Under review", "Revising (round 1 of 2)", "Verified", "Awaiting reviewer"} <= review
    run = next(r for r in runs if r["title"] == "Independent review")
    final = {t["key"]: t["status"] for t in run["frames"][-1]["tasks"]}
    assert final == {
        "passes": "Verified",
        "revised": "Verified",
        "unreviewed": "Awaiting reviewer",
    }
    text = json.dumps(run)
    for forbidden in ("synthetic criterion", "synthetic correction", "synthetic draft"):
        assert forbidden not in text


def test_written_page_is_offline_and_holds_no_task_text(tmp_path: Path) -> None:
    path = write_preview(tmp_path / "preview.html")
    page = path.read_text(encoding="utf-8")
    assert page.startswith("<!doctype html>")
    for forbidden in (
        "synthetic requirements",
        "synthetic criteria",
        "synthetic criterion",
        "synthetic draft",
        "synthetic goal",
        "synthetic correction",
    ):
        assert forbidden not in page
    assert not re.search(r"<script[^>]+src=|<link[^>]+href=|https?://|@import", page)
    data = re.search(r'<script type="application/json" id="runs">(.*?)</script>', page, re.S)
    assert data is not None
    assert len(json.loads(data.group(1).replace("<\\/", "</"))) == len(SCENARIOS)


def test_opening_frame_says_why_nothing_has_started() -> None:
    parallel = build_preview()[0]
    opening = {t["key"]: t["status"] for t in parallel["frames"][0]["tasks"]}
    assert opening == {
        "left": "Pending: not evaluated yet",
        "right": "Pending: not evaluated yet",
        "join": "Pending: dependencies",
    }
