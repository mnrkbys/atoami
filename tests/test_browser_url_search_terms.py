# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The search terms taken from visited URLs (BRW-063, ADR-0126; docs/design/10-normalized-schema.md 10.11「URLから取り出した検索語」).

The visits and URLs are made up here; the rules are those of atoami/runners/browser/search_engines.yaml.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING, Any

import pytest
import yaml

from atoami.runners.base import RunContext
from atoami.runners.browser import search_engines
from atoami.runners.browser.browser import BrowserRunner
from atoami.vocabulary import ArtifactType
from tests.fixtures.browser import synthetic as fx

if TYPE_CHECKING:
    from pathlib import Path

CHROMIUM = "chromium_url_search_terms"
FIREFOX = "firefox_url_search_terms"
CHROME_PROFILE = f"alice/{fx.CHROME_ROOT}/Default"
FIREFOX_PROFILE = f"alice/{fx.FIREFOX_ROOT}/Profiles/abcd.default"

#: ``(URL, engine, parameter, term)``; a URL that is no search has ``None`` for the engine.
URLS: list[tuple[str, str | None, str | None, str | None]] = [
    ("https://www.google.com/search?q=cat+food&hl=en", "google", "q", "cat food"),
    ("https://www.google.co.jp/search?hl=ja&q=%E7%8C%AB%E3%81%AE%E9%A4%8C", "google", "q", "猫の餌"),
    ("https://google.com.au/search?q=a%2Bb", "google", "q", "a+b"),
    ("HTTPS://WWW.GOOGLE.COM/search?q=Mixed", "google", "q", "Mixed"),
    ("https://www.google.com/search?q=first&q=second", "google", "q", "first"),
    # A parameter name is decoded like a value.
    ("https://www.google.com/search?%71=cat+food", "google", "q", "cat food"),
    ("https://www.baidu.com/s?%77d=first&word=second", "baidu", "wd", "first"),
    ("https://www.google.com/search?%71=first&q=second", "google", "q", "first"),
    ("https://www.google.com/search?%FF=x&q=ok", "google", "q", "ok"),
    ("http://www.bing.com/search?q=plain", "bing", "q", "plain"),
    ("https://cn.bing.com/search?q=cn", "bing", "q", "cn"),
    ("https://search.yahoo.co.jp/search?p=yahoo+japan", "yahoo", "p", "yahoo japan"),
    ("https://duckduckgo.com/?q=duck&t=h_", "duckduckgo", "q", "duck"),
    ("https://html.duckduckgo.com/html/?q=html", "duckduckgo", "q", "html"),
    ("https://www.baidu.com/s?word=second&wd=first", "baidu", "wd", "first"),
    ("https://www.baidu.com/s?word=only", "baidu", "word", "only"),
    ("https://yandex.com.tr/search/?text=yandex", "yandex", "text", "yandex"),
    ("https://www.ecosia.org/search?q=tree", "ecosia", "q", "tree"),
    ("https://search.naver.com/search.naver?query=naver", "naver", "query", "naver"),
    ("https://search.brave.com/search?q=brave", "brave", "q", "brave"),
    ("https://www.startpage.com/do/search?query=start&q=other", "startpage", "query", "start"),
    ("https://www.youtube.com/results?search_query=video+title", "youtube", "search_query", "video title"),
    ("https://www.amazon.co.jp/s?k=book&ref=nb", "amazon", "k", "book"),
    ("https://amazon.com.be/s?k=be", "amazon", "k", "be"),
    # Not valid UTF-8: the row stays, with no term and the value as it is.
    ("https://www.google.com/search?q=%FF%FE", "google", "q", None),
    # No search: another host that begins with the brand, an unlisted host, another path, a missing, empty or fragment parameter, other schemes.
    ("https://www.google.com.example.test/search?q=x", None, None, None),
    ("https://amazon.attacker.test/s?k=x", None, None, None),
    ("https://www.example.test/search?q=x", None, None, None),
    ("https://www.google.com/images?q=x", None, None, None),
    ("https://www.google.com/search", None, None, None),
    ("https://www.google.com/search?q=", None, None, None),
    ("https://www.google.com/search?hl=en", None, None, None),
    ("https://www.google.com/search#q=fragment", None, None, None),
    ("ftp://www.google.com/search?q=x", None, None, None),
    ("chrome://history/?q=x", None, None, None),
]


def _run(tmp_path: Path, artifact: Path, capability: str) -> tuple[RunContext, list[dict[str, Any]]]:
    context = RunContext(
        host_id="host-1", artifact_id="browser-001", artifact_type=ArtifactType.BROWSER_DIR, capability=capability, output_dir=tmp_path / capability
    )
    runner = BrowserRunner()
    db_path = runner.run(context=context, tool_path=None, artifact_path=artifact)
    json_path = tmp_path / f"{capability}.json"
    BrowserRunner.export_db_to_json(db_path=db_path, json_path=json_path, capability=capability)
    return context, json.loads(json_path.read_text(encoding="utf-8"))


def _chromium_history(path: Path) -> None:
    with closing(fx.connect(path)) as db:
        db.execute("CREATE TABLE meta (key LONGVARCHAR NOT NULL UNIQUE PRIMARY KEY, value LONGVARCHAR)")
        db.execute("INSERT INTO meta VALUES ('version', '70')")
        db.execute("CREATE TABLE urls (id INTEGER PRIMARY KEY AUTOINCREMENT, url LONGVARCHAR, title LONGVARCHAR, visit_count INTEGER)")
        db.execute(
            "CREATE TABLE visits (id INTEGER PRIMARY KEY AUTOINCREMENT, url INTEGER NOT NULL, visit_time INTEGER NOT NULL, from_visit INTEGER, transition INTEGER)"
        )
        for index, (url, *_) in enumerate(URLS, start=1):
            db.execute("INSERT INTO urls VALUES (?, ?, ?, 1)", (index, url, f"Title {index}"))
            db.execute("INSERT INTO visits VALUES (?, ?, ?, 0, ?)", (index * 10, index, fx.WEBKIT_TRAP + index, 805306368 + index))
        db.commit()


def _firefox_places(path: Path) -> None:
    with closing(fx.connect(path)) as db:
        db.execute("CREATE TABLE moz_places (id INTEGER PRIMARY KEY, url LONGVARCHAR, title LONGVARCHAR, visit_count INTEGER)")
        db.execute(
            "CREATE TABLE moz_historyvisits (id INTEGER PRIMARY KEY, from_visit INTEGER, place_id INTEGER, visit_date INTEGER, visit_type INTEGER)"
        )
        for index, (url, *_) in enumerate(URLS, start=1):
            db.execute("INSERT INTO moz_places VALUES (?, ?, ?, 1)", (index, url, f"Title {index}"))
            db.execute("INSERT INTO moz_historyvisits VALUES (?, 0, ?, ?, ?)", (index * 10, index, fx.PRTIME_SAMPLE + index, index % 9))
        db.execute("PRAGMA user_version = 41")
        db.commit()


def _expected() -> dict[int, tuple[str, str, str | None]]:
    """The rows by the visit's rowid, which is ``row_id`` and ten times the position."""
    return {index * 10: (engine, parameter, term) for index, (_, engine, parameter, term) in enumerate(URLS, start=1) if engine is not None}  # type: ignore[misc]


def _check(rows: list[dict[str, Any]]) -> None:
    assert {row["row_id"]: (row["engine"], row["search_parameter"], row["search_term"]) for row in rows} == _expected()
    by_visit = {row["visit_id"]: row for row in rows}
    for position, (url, engine, *_rest) in enumerate(URLS, start=1):
        row = by_visit.get(position * 10)
        assert (row is not None) == (engine is not None), url
        if row is not None:
            assert (row["url"], row["title"]) == (url, f"Title {position}")
    broken = next(row for row in rows if row["search_term"] is None)
    assert broken["details"] == {"undecodable_columns": {"search_term": "%FF%FE"}}
    assert all(not row["details"] or row is broken for row in rows)


def test_the_chromium_visits_that_are_searches_are_rows_joined_back_to_their_visit(tmp_path: Path) -> None:
    artifact = tmp_path / "artifact"
    fx.chromium_profile(artifact / CHROME_PROFILE)
    _chromium_history(artifact / CHROME_PROFILE / "History")

    context, rows = _run(tmp_path, artifact, CHROMIUM)

    assert context.warnings == []
    _check(rows)
    first = next(row for row in rows if row["row_id"] == 10)
    assert (first["visit_time"], first["visit_time_unix_ms"], first["transition"]) == (
        "2024-06-19T20:43:11.354560Z",
        fx.WEBKIT_TRAP_UNIX_MS,
        805306369,
    )


def test_the_firefox_visits_that_are_searches_are_rows_joined_back_to_their_visit(tmp_path: Path) -> None:
    artifact = tmp_path / "artifact"
    fx.firefox_profile(artifact / FIREFOX_PROFILE)
    _firefox_places(artifact / FIREFOX_PROFILE / "places.sqlite")

    context, rows = _run(tmp_path, artifact, FIREFOX)

    assert context.warnings == []
    _check(rows)
    first = next(row for row in rows if row["row_id"] == 10)
    assert (first["visit_date"], first["visit_type"]) == ("2023-11-14T22:13:20.123457Z", 1)


def test_a_database_without_the_visit_tables_is_an_absent_table_not_a_search(tmp_path: Path) -> None:
    artifact = tmp_path / "artifact"
    fx.chromium_profile(artifact / CHROME_PROFILE)
    with closing(fx.connect(artifact / CHROME_PROFILE / "History")) as db:
        db.execute("CREATE TABLE meta (key LONGVARCHAR, value LONGVARCHAR)")
        db.commit()

    context, rows = _run(tmp_path, artifact, CHROMIUM)

    assert rows == []
    assert [warning.split(":", 1)[0] for warning in context.warnings] == ["W_BROWSER_TABLE_ABSENT"]


def test_the_other_columns_of_a_visit_are_not_reported_for_a_search(tmp_path: Path) -> None:
    artifact = tmp_path / "artifact"
    fx.chromium_profile(artifact / CHROME_PROFILE)
    _chromium_history(artifact / CHROME_PROFILE / "History")
    with closing(sqlite3.connect(artifact / CHROME_PROFILE / "History")) as db:
        db.execute("ALTER TABLE visits ADD COLUMN future_column INTEGER")
        db.commit()

    context, rows = _run(tmp_path, artifact, CHROMIUM)

    assert context.warnings == []
    assert all("undeclared_columns" not in (row["details"] or {}) for row in rows)


def test_the_rules_are_exact_hosts_without_a_wildcard_and_google_lists_187_domains() -> None:
    document = yaml.safe_load(search_engines.RULES_PATH.read_text(encoding="utf-8"))
    hosts = {rule["name"]: rule["hosts"] for rule in document["rules"]}

    assert all("*" not in host for rule_hosts in hosts.values() for host in rule_hosts)
    assert len(hosts["google"]) == 2 * 187
    assert {"google.com", "www.google.com", "google.co.jp", "www.google.co.jp"} <= set(hosts["google"])
    assert [rule["name"] for rule in document["rules"]] == [
        "google", "bing", "yahoo", "duckduckgo", "baidu", "yandex", "ecosia", "naver", "brave", "startpage", "youtube", "amazon"
    ]  # fmt: skip
    assert set(hosts["amazon"]) >= {"amazon.com", "www.amazon.co.jp", "amazon.com.be", "www.amazon.cn"}
    assert RULES_HEADER_DATE in search_engines.RULES_PATH.read_text(encoding="utf-8")


RULES_HEADER_DATE = "2026-11-01"


@pytest.mark.parametrize(("url", "engine", "parameter", "term"), URLS)
def test_find_gives_the_same_answer_as_the_rows(url: str, engine: str | None, parameter: str | None, term: str | None) -> None:
    found = search_engines.find(url)

    assert (found is None) == (engine is None)
    if found is not None:
        assert (found.engine, found.parameter, found.term) == (engine, parameter, term)


@pytest.mark.parametrize("url", [None, "", "not a url", "https://[::1/search?q=x", "https:///search?q=x"])
def test_find_gives_nothing_for_a_value_that_is_no_url(url: str | None) -> None:
    assert search_engines.find(url) is None
