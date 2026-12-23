# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""Content settings and permission actions of ``Preferences`` (BRW-073; ADR-0158).

Every file is synthetic; the JSON follows what ``content_settings_pref.cc``, ``permission_actions_history.cc``,
``site_engagement_score.cc`` and ``media_engagement_score.cc`` write.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.base import RunContext
from atoami.runners.browser.browser import BrowserChildTableRunner, BrowserRunner
from atoami.runners.browser.catalog import load_catalog
from atoami.vocabulary import ArtifactType
from tests.fixtures.browser import synthetic as fx

if TYPE_CHECKING:
    from pathlib import Path

CHROME = f"alice/{fx.CHROME_ROOT}"
MODIFIED = 13363300264170952


def _iso(micros: int) -> str:
    """A count of microseconds since 1601 as the stored text, computed here and not by the code under test."""
    return (datetime(1601, 1, 1, tzinfo=UTC) + timedelta(microseconds=micros)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _run(tmp_path: Path, artifact: Path, capability: str) -> tuple[RunContext, list[dict[str, Any]]]:
    context = RunContext(
        host_id="host-1", artifact_id="browser-001", artifact_type=ArtifactType.BROWSER_DIR, capability=capability, output_dir=tmp_path / "out"
    )
    spec = load_catalog().get(capability)
    assert spec is not None
    runner = BrowserChildTableRunner() if spec.multi_time else BrowserRunner()
    db_path = runner.run(context=context, tool_path=None, artifact_path=artifact)
    json_path = tmp_path / "rows.json"
    type(runner).export_db_to_json(db_path=db_path, json_path=json_path, capability=capability)
    return context, json.loads(json_path.read_text(encoding="utf-8"))


def _stored(tmp_path: Path, artifact: Path) -> dict[int, dict[str, Any]]:
    """The stored rows of ``chromium_content_settings``: the JSON export decodes a JSON column, which would hide the text kept."""
    context = RunContext(
        host_id="host-1",
        artifact_id="browser-001",
        artifact_type=ArtifactType.BROWSER_DIR,
        capability="chromium_content_settings",
        output_dir=tmp_path / "stored",
    )
    db_path = BrowserChildTableRunner().run(context=context, tool_path=None, artifact_path=artifact)
    with closing(sqlite3.connect(db_path)) as db:
        db.row_factory = sqlite3.Row
        return {row["row_id"]: dict(row) for row in db.execute("SELECT * FROM browser_rows")}


def _codes(context: RunContext) -> list[str]:
    return [warning.split(":", 1)[0] for warning in context.warnings]


def _details(row: dict[str, Any]) -> dict[str, Any]:
    details = row["details"]
    return json.loads(details) if isinstance(details, str) else (details or {})


@pytest.fixture
def chrome(tmp_path: Path) -> Path:
    root = tmp_path / "artifact"
    fx.chromium_tree(root)
    return root


def _preferences(root: Path, text: str, name: str = "Preferences") -> None:
    fx.write_text(root / CHROME / "Default" / name, text)


def _settings(root: Path, content_settings: object, name: str = "Preferences") -> None:
    _preferences(root, json.dumps({"profile": {"content_settings": content_settings}}), name)


def _parents(rows: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    return {row["row_id"]: row for row in rows}


def _times(rows: list[dict[str, Any]], row_id: int) -> dict[str, str]:
    return {row["time_kind"]: row["timestamp"] for row in rows if row["row_id"] == row_id and row["time_kind"]}


def test_the_catalog_declares_both_capabilities() -> None:
    catalog = load_catalog()
    assert catalog.get("chromium_content_settings").multi_time  # type: ignore[union-attr]
    assert not catalog.get("chromium_permission_actions").multi_time  # type: ignore[union-attr]


# ----------------------------------------------------------------------
# chromium_content_settings
# ----------------------------------------------------------------------


def test_an_entry_is_a_row_with_its_patterns_setting_and_times(tmp_path: Path, chrome: Path) -> None:
    _settings(
        chrome,
        {
            "exceptions": {
                "notifications": {
                    "https://a.test:443,*": {
                        "setting": 2,
                        "last_modified": str(MODIFIED),
                        "expiration": str(MODIFIED + 5),
                        "last_used": str(MODIFIED + 6),
                        "last_visit": str(MODIFIED + 7),
                        "lifetime": "604800000000",
                        "model": 1,
                    }
                },
                "cookie_controls_metadata": {"[*.]b.test,*": {"setting": {"a": [1, 2.5], "b": None}, "last_modified": str(MODIFIED)}},
            },
            "pref_version": 1,
        },
    )

    context, rows = _run(tmp_path, chrome, "chromium_content_settings")

    assert _codes(context) == []
    parents = _parents(rows)
    assert len(parents) == 2
    first = parents[0]
    assert (first["content_type"], first["primary_pattern"], first["secondary_pattern"], first["setting"]) == (
        "notifications",
        "https://a.test:443",
        "*",
        2,
    )
    assert (first["lifetime"], first["model"], _details(first)) == (604800000000, 1, {})
    assert _times(rows, 0) == {
        "last_modified": _iso(MODIFIED),
        "expiration": _iso(MODIFIED + 5),
        "last_used": _iso(MODIFIED + 6),
        "last_visit": _iso(MODIFIED + 7),
    }
    second = parents[1]
    # The export hands a JSON column back as the value it holds.
    assert (second["content_type"], second["primary_pattern"], second["setting"]) == (
        "cookie_controls_metadata",
        "[*.]b.test",
        {"a": [1, 2.5], "b": None},
    )
    assert (second["lifetime"], second["model"]) == (None, None)
    assert _times(rows, 1) == {"last_modified": _iso(MODIFIED)}


@pytest.mark.parametrize(
    ("key", "primary", "secondary"),
    [("https://a.test,*", "https://a.test", "*"), ("https://a.test", "https://a.test", None), ("a,b,c", "a", "b,c"), (",", "", ""), ("", "", None)],
)
def test_the_key_is_split_at_its_first_comma(tmp_path: Path, chrome: Path, key: str, primary: str, secondary: str | None) -> None:
    _settings(chrome, {"exceptions": {"popups": {key: {"setting": 1}}}})

    _, rows = _run(tmp_path, chrome, "chromium_content_settings")

    assert [(row["primary_pattern"], row["secondary_pattern"]) for row in rows] == [(primary, secondary)]


def test_the_times_inside_setting_are_read_from_their_digits(tmp_path: Path, chrome: Path) -> None:
    exact = 13363300264170952
    text = (
        '{"profile":{"content_settings":{"exceptions":{'
        '"site_engagement":{'
        f'"https://a.test,*":{{"setting":{{"rawScore":3.5,"lastEngagementTime":1.3363300264170952e+16,"lastShortcutLaunchTime":{exact}.0}}}},'
        f'"https://b.test,*":{{"setting":{{"lastEngagementTime":{exact},"lastShortcutLaunchTime":0.0,"pointsAddedToday":0.25}}}},'
        f'"https://c.test,*":{{"setting":{{"lastEngagementTime":{exact}.9}}}}'
        "},"
        '"media_engagement":{"https://a.test,*":{"setting":{"lastMediaPlaybackTime":1.3363300264170952e+16,"visits":4,"hasHighScore":true}}},'
        # The times of other types are only JSON.
        f'"client_hints":{{"https://a.test,*":{{"setting":{{"lastEngagementTime":{exact}.0}}}}}}'
        "}}}}"
    )
    _preferences(chrome, text)

    context, rows = _run(tmp_path, chrome, "chromium_content_settings")

    assert _codes(context) == []
    assert _times(rows, 0) == {"last_engagement_time": _iso(exact), "last_shortcut_launch_time": _iso(exact)}
    # Zero is "no time"; a fraction below a microsecond is dropped, not rounded.
    assert _times(rows, 1) == {"last_engagement_time": _iso(exact)}
    assert _times(rows, 2) == {"last_engagement_time": _iso(exact)}
    assert _times(rows, 3) == {"last_media_playback_time": _iso(exact)}
    assert _times(rows, 4) == {}
    assert _parents(rows)[0]["setting"]["rawScore"] == 3.5
    assert _parents(rows)[3]["setting"]["visits"] == 4


def test_a_time_inside_setting_that_cannot_be_a_time_is_kept_as_written(tmp_path: Path, chrome: Path) -> None:
    text = (
        '{"profile":{"content_settings":{"exceptions":{"site_engagement":{'
        '"https://a.test,*":{"setting":{"lastEngagementTime":-5.0}},'
        '"https://b.test,*":{"setting":{"lastEngagementTime":1e999999999}},'
        '"https://c.test,*":{"setting":{"lastEngagementTime":"soon","lastShortcutLaunchTime":true}}'
        "}}}}}"
    )
    _preferences(chrome, text)

    _, rows = _run(tmp_path, chrome, "chromium_content_settings")

    parents = _parents(rows)
    assert len(parents) == 3
    assert all(not _times(rows, number) for number in parents)
    assert _details(parents[0])["unconvertible_times"] == {"last_engagement_time": "-5"}
    assert "last_engagement_time" in _details(parents[1])["unconvertible_times"]
    assert "unconvertible_times" not in _details(parents[2])


def test_values_that_are_not_objects_are_not_rows(tmp_path: Path, chrome: Path) -> None:
    _settings(
        chrome,
        {
            "exceptions": {
                "has_migrated_local_network_access": True,
                "geolocation": {"https://a.test,*": 5, "https://b.test,*": {"setting": 1}, "https://c.test,*": None},
                "empty": {},
                "list": [1],
            }
        },
    )

    context, rows = _run(tmp_path, chrome, "chromium_content_settings")

    assert _codes(context) == []
    assert [(row["content_type"], row["primary_pattern"]) for row in rows] == [("geolocation", "https://b.test")]


def test_unknown_keys_and_a_lifetime_that_is_no_integer_stay_in_the_details(tmp_path: Path, chrome: Path) -> None:
    _settings(
        chrome,
        {
            "exceptions": {
                "popups": {
                    "a,*": {"setting": 1, "decided_by_related_website_sets": True, "lifetime": 5},
                    "b,*": {"setting": 1, "lifetime": "soon"},
                    "c,*": {"setting": 1, "lifetime": True},
                }
            }
        },
    )

    _, rows = _run(tmp_path, chrome, "chromium_content_settings")

    parents = _parents(rows)
    assert (parents[0]["lifetime"], _details(parents[0])["undeclared_keys"]) == (5, {"decided_by_related_website_sets": True})
    assert (parents[1]["lifetime"], _details(parents[1])["undeclared_keys"]) == (None, {"lifetime": "soon"})
    assert (parents[2]["lifetime"], _details(parents[2])["undeclared_keys"]) == (None, {"lifetime": True})


def test_secure_preferences_is_not_read(tmp_path: Path, chrome: Path) -> None:
    _settings(chrome, {"exceptions": {"popups": {"a,*": {"setting": 1}}}}, "Secure Preferences")

    context, rows = _run(tmp_path, chrome, "chromium_content_settings")

    assert (rows, _codes(context)) == ([], [])


@pytest.mark.parametrize(
    "document", [{}, {"profile": {}}, {"profile": {"content_settings": {"pref_version": 1}}}, {"profile": {"content_settings": 1}}]
)
def test_a_file_without_exceptions_gives_no_rows(tmp_path: Path, chrome: Path, document: object) -> None:
    _preferences(chrome, json.dumps(document))

    context, rows = _run(tmp_path, chrome, "chromium_content_settings")

    assert (rows, _codes(context)) == ([], [])


@pytest.mark.parametrize("capability", ["chromium_content_settings", "chromium_permission_actions"])
def test_a_container_that_is_not_an_object_invalidates_the_file(tmp_path: Path, chrome: Path, capability: str) -> None:
    _settings(chrome, {"exceptions": [1], "permission_actions": [1]})

    context, rows = _run(tmp_path, chrome, capability)

    assert rows == []
    assert _codes(context) == ["W_BROWSER_JSON_INVALID"]


def test_a_file_that_is_not_json_is_reported(tmp_path: Path, chrome: Path) -> None:
    _preferences(chrome, "{not json")

    context, rows = _run(tmp_path, chrome, "chromium_content_settings")

    assert (rows, _codes(context)) == ([], ["W_BROWSER_JSON_INVALID"])


# ----------------------------------------------------------------------
# chromium_permission_actions
# ----------------------------------------------------------------------


def test_an_action_is_a_row_with_its_number_and_time(tmp_path: Path, chrome: Path) -> None:
    _settings(
        chrome,
        {
            "permission_actions": {
                "notifications": [
                    {"action": 0, "time": str(MODIFIED), "prompt_disposition": 4},
                    # Before M96 there is no prompt_disposition.
                    {"action": 2, "time": str(MODIFIED + 1_000_000)},
                    "junk",
                ],
                "camera_stream": [{"action": 5, "time": str(MODIFIED + 2_000_000), "prompt_disposition": 16, "future": 1}],
                "mic_stream": 3,
            },
            "exceptions": {"popups": {"a,*": {"setting": 1}}},
        },
    )

    context, rows = _run(tmp_path, chrome, "chromium_permission_actions")

    assert _codes(context) == []
    assert [(row["content_type"], row["permission_action"], row["prompt_disposition"], row["time"]) for row in rows] == [
        ("notifications", 0, 4, _iso(MODIFIED)),
        ("notifications", 2, None, _iso(MODIFIED + 1_000_000)),
        ("camera_stream", 5, 16, _iso(MODIFIED + 2_000_000)),
    ]
    assert _details(rows[2])["undeclared_keys"] == {"future": 1}
    assert [row["row_id"] for row in rows] == [0, 1, 2]


def test_a_profile_without_permission_actions_gives_no_rows(tmp_path: Path, chrome: Path) -> None:
    _settings(chrome, {"exceptions": {"popups": {"a,*": {"setting": 1}}}})

    context, rows = _run(tmp_path, chrome, "chromium_permission_actions")

    assert (rows, _codes(context)) == ([], [])


# ----------------------------------------------------------------------
# Numbers the file writes with more than a float keeps
# ----------------------------------------------------------------------


def test_setting_keeps_the_literal_of_every_number(tmp_path: Path, chrome: Path) -> None:
    text = (
        '{"profile":{"content_settings":{"exceptions":{"site_engagement":{'
        '"https://a.test,*":{"setting":{"rawScore":0.1234567890123456789,"lastEngagementTime":13363300264170953.0,"n":[1,2.50,1e999999999,-0.0e0],"s":"x"}}'
        "}}}}}"
    )
    _preferences(chrome, text)

    stored = _stored(tmp_path, chrome)

    assert stored[0]["setting"] == (
        '{"rawScore":0.1234567890123456789,"lastEngagementTime":13363300264170953.0,"n":[1,2.50,1e999999999,-0.0e0],"s":"x"}'
    )
    assert "unconvertible_times" not in json.loads(stored[0]["details"] or "{}")


@pytest.mark.parametrize("exponent", ["1e99999999999999999999", "1e-99999999999999999999", "-1e99999999999999999999"])
def test_a_number_too_large_for_decimal_is_kept_and_does_not_stop_the_run(tmp_path: Path, chrome: Path, exponent: str) -> None:
    text = (
        '{"profile":{"content_settings":{"exceptions":{"site_engagement":{'
        f'"https://a.test,*":{{"setting":{{"lastEngagementTime":{exponent}}}}},'
        '"https://b.test,*":{"setting":{"rawScore":1}}'
        "}}}}}"
    )
    _preferences(chrome, text)

    stored = _stored(tmp_path, chrome)

    assert stored[0]["setting"] == f'{{"lastEngagementTime":{exponent}}}'
    assert json.loads(stored[0]["details"])["unconvertible_times"] == {"last_engagement_time": exponent}
    assert stored[1]["setting"] == '{"rawScore":1}'


def test_a_lifetime_of_thousands_of_digits_is_kept_and_does_not_stop_the_run(tmp_path: Path, chrome: Path) -> None:
    _settings(
        chrome,
        {"exceptions": {"popups": {"a,*": {"setting": 1, "lifetime": "9" * 4301}, "b,*": {"setting": 1, "lifetime": "123"}}}},
    )

    context, rows = _run(tmp_path, chrome, "chromium_content_settings")

    assert _codes(context) == []
    parents = _parents(rows)
    assert (parents[0]["lifetime"], _details(parents[0])["undeclared_keys"]) == (None, {"lifetime": "9" * 4301})
    assert parents[1]["lifetime"] == 123
