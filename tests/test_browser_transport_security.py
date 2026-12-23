# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""HSTS and Expect-CT records, and the hosts their hashes name (BRW-067; ADR-0145).

Every file is synthetic; the JSON follows the formats ``net/http/transport_security_persister.cc`` writes.
"""

from __future__ import annotations

import base64
import hashlib
import json
import sqlite3
from contextlib import closing
from typing import TYPE_CHECKING, Any

import pytest

from atoami.runners.base import RunContext
from atoami.runners.browser.browser import BrowserChildTableRunner
from atoami.vocabulary import ArtifactType
from tests.fixtures.browser import synthetic as fx

if TYPE_CHECKING:
    from pathlib import Path

CHROME = f"alice/{fx.CHROME_ROOT}"
GOOGLE_HASH = "5EdUoB7YUY9zZV+2DkgVXgho8WUvp+D+6KpeUOhNQIM="
OBSERVED = 1718829791.123456


def _hash(name: str) -> str:
    """The hash Chromium stores for a host, computed here from the DNS wire format rather than by the code under test."""
    wire = b"".join(bytes([len(label)]) + label.encode() for label in name.split(".")) + b"\x00"
    return base64.b64encode(hashlib.sha256(wire).digest()).decode()


def _run(tmp_path: Path, artifact: Path) -> tuple[RunContext, list[dict[str, Any]]]:
    context = RunContext(
        host_id="host-1",
        artifact_id="browser-001",
        artifact_type=ArtifactType.BROWSER_DIR,
        capability="chromium_transport_security",
        output_dir=tmp_path / "out",
    )
    runner = BrowserChildTableRunner()
    db_path = runner.run(context=context, tool_path=None, artifact_path=artifact)
    json_path = tmp_path / "rows.json"
    BrowserChildTableRunner.export_db_to_json(db_path=db_path, json_path=json_path, capability="chromium_transport_security")
    return context, json.loads(json_path.read_text(encoding="utf-8"))


def _codes(context: RunContext) -> list[str]:
    return [warning.split(":", 1)[0] for warning in context.warnings]


def _details(row: dict[str, Any]) -> dict[str, Any]:
    details = row["details"]
    return json.loads(details) if isinstance(details, str) else (details or {})


def _parents(rows: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """The parent row of each entry by ``row_id``; its child rows (one per time) repeat the parent's columns."""
    return {row["row_id"]: row for row in rows}


@pytest.fixture
def chrome(tmp_path: Path) -> Path:
    root = tmp_path / "artifact"
    fx.chromium_tree(root)
    return root


def _profile(root: Path) -> Path:
    return root / CHROME / "Default"


def _write(root: Path, document: object, *, name: str = "Network/TransportSecurity") -> Path:
    return fx.write_text(_profile(root) / name, fx.json_dump(document))


def _sts(host: str, **changes: Any) -> dict[str, Any]:  # noqa: ANN401 -- a JSON item
    return {"host": host, "sts_include_subdomains": True, "sts_observed": OBSERVED, "expiry": OBSERVED + 3600.5, "mode": "force-https", **changes}


def _set_urls(root: Path, urls: list[str]) -> None:
    with closing(sqlite3.connect(_profile(root) / "History")) as db:
        db.execute("DELETE FROM urls")
        for number, url in enumerate(urls, start=1):
            db.execute("INSERT INTO urls VALUES (?, ?, NULL, 1, 0, 0, 0)", (number, url))
        db.commit()


def _set_cookie_hosts(path: Path, hosts: list[str]) -> None:
    with closing(sqlite3.connect(path)) as db:
        db.execute("DELETE FROM cookies")
        for number, host in enumerate(hosts):
            db.execute("INSERT INTO cookies VALUES (?, ?, ?, '', x'00', '/', 0, 1, 1, 0, 0)", (fx.WEBKIT_TRAP + number, host, f"c{number}"))
        db.commit()


# ----------------------------------------------------------------------
# The entries
# ----------------------------------------------------------------------


def test_the_hash_of_a_known_host_is_what_the_file_holds() -> None:
    assert _hash("www.google.com") == GOOGLE_HASH


def test_a_version_2_sts_item_is_a_row_with_its_times(tmp_path: Path, chrome: Path) -> None:
    _write(chrome, {"version": 2, "sts": [_sts(GOOGLE_HASH), _sts(_hash("b.test"), mode="default", sts_include_subdomains=False)], "expect_ct": []})

    context, rows = _run(tmp_path, chrome)

    assert _codes(context) == []
    parents = _parents(rows)
    first = parents[0]
    assert (first["record_kind"], first["host_hash"], first["mode"], first["sts_include_subdomains"]) == ("sts", GOOGLE_HASH, "force-https", 1)
    assert (first["source_file"].rsplit("/", 2)[-2:], first["db_version"], first["host"]) == (["Network", "TransportSecurity"], None, None)
    # Fractional seconds are kept to the microsecond and the 7th digit is dropped.
    assert {(row["time_kind"], row["timestamp"]) for row in rows if row["row_id"] == 0} == {
        ("sts_observed", "2024-06-19T20:43:11.123456Z"),
        ("expiry", "2024-06-19T21:43:11.623456Z"),
    }
    assert (parents[1]["mode"], parents[1]["sts_include_subdomains"]) == ("default", 0)


def test_a_version_2_file_gives_its_sts_items_then_its_expect_ct_items(tmp_path: Path, chrome: Path) -> None:
    expect = {
        "host": _hash("ct.test"),
        "expect_ct_observed": OBSERVED,
        "expect_ct_expiry": OBSERVED + 60,
        "expect_ct_enforce": True,
        "expect_ct_report_uri": "https://report.test/ct",
    }
    _write(
        chrome,
        {
            "version": 2,
            "sts": [_sts(_hash("a.test"))],
            "expect_ct": [
                {**expect, "nik": {"top_frame_site": "https://a.test"}},
                {**expect, "host": _hash("ct2.test"), "nak": ["https://b.test", 0]},
                {**expect, "host": _hash("both.test"), "nak": "new", "nik": "old"},
            ],
        },
    )

    context, rows = _run(tmp_path, chrome)

    assert _codes(context) == []
    parents = _parents(rows)
    assert [parents[number]["record_kind"] for number in range(4)] == ["sts", "expect_ct", "expect_ct", "expect_ct"]
    ct = parents[1]
    assert (ct["host_hash"], ct["expect_ct_enforce"], ct["expect_ct_report_uri"], ct["mode"]) == (_hash("ct.test"), 1, "https://report.test/ct", None)
    assert ct["network_anonymization_key"] == {"top_frame_site": "https://a.test"}
    assert parents[2]["network_anonymization_key"] == ["https://b.test", 0]
    # nak is the current name; an item with both keeps the other one visible instead of dropping it.
    assert parents[3]["network_anonymization_key"] == "new"
    assert _details(parents[3])["undeclared_keys"] == {"nik": "old"}
    assert {row["time_kind"] for row in rows if row["row_id"] == 1} == {"expect_ct_observed", "expect_ct_expiry"}


def test_a_version_1_key_is_one_legacy_row_with_every_mechanism_it_has(tmp_path: Path, chrome: Path) -> None:
    legacy = {
        "sts_include_subdomains": True,
        "sts_observed": OBSERVED,
        "expiry": OBSERVED + 100,
        "mode": "force-https",
        "pkp_include_subdomains": False,
        "pkp_observed": OBSERVED - 5,
        "dynamic_spki_hashes_expiry": OBSERVED + 200,
        "dynamic_spki_hashes": ["sha256/AAAA", "sha256/BBBB"],
        "report-uri": "https://report.test/pkp",
        "include_subdomains": True,
        "created": OBSERVED - 10,
        "expect_ct": {"expect_ct_observed": OBSERVED - 1, "expect_ct_expiry": OBSERVED + 300, "expect_ct_enforce": False, "nik": "k", "extra": 7},
    }
    _write(chrome, {_hash("old.test"): legacy, _hash("only-sts.test"): {"mode": "default", "expiry": OBSERVED}}, name="TransportSecurity")

    context, rows = _run(tmp_path, chrome)

    assert _codes(context) == []
    parents = _parents(rows)
    first = parents[0]
    assert (first["record_kind"], first["host_hash"], first["source_file"].rsplit("/", 1)[-1]) == ("legacy", _hash("old.test"), "TransportSecurity")
    assert (first["pkp_include_subdomains"], first["report_uri"], first["expect_ct_enforce"]) == (0, "https://report.test/pkp", 0)
    assert first["dynamic_spki_hashes"] == ["sha256/AAAA", "sha256/BBBB"]
    assert first["network_anonymization_key"] == "k"
    assert {row["time_kind"] for row in rows if row["row_id"] == 0} == {
        "sts_observed",
        "expiry",
        "pkp_observed",
        "dynamic_spki_hashes_expiry",
        "expect_ct_observed",
        "expect_ct_expiry",
    }
    # The old aliases and the keys of the Expect-CT object that no column has stay in details, under their path.
    assert _details(first)["undeclared_keys"] == {"include_subdomains": True, "created": OBSERVED - 10, "expect_ct.extra": 7}
    assert (parents[1]["record_kind"], parents[1]["mode"]) == ("legacy", "default")
    assert {row["time_kind"] for row in rows if row["row_id"] == 1} == {"expiry"}


@pytest.mark.parametrize("version", [3, 1, 0, "2", True, 2.5])
def test_a_file_of_another_version_gives_no_row_and_a_warning(tmp_path: Path, chrome: Path, version: object) -> None:
    _write(chrome, {"version": version, "sts": [_sts(GOOGLE_HASH)]})

    context, rows = _run(tmp_path, chrome)

    assert (rows, _codes(context)) == ([], ["W_BROWSER_JSON_INVALID"])


def test_both_places_of_the_file_are_read(tmp_path: Path, chrome: Path) -> None:
    _write(chrome, {"version": 2, "sts": [_sts(_hash("net.test"))]}, name="Network/TransportSecurity")
    _write(chrome, {"version": 2, "sts": [_sts(_hash("old.test"))]}, name="TransportSecurity")

    _, rows = _run(tmp_path, chrome)

    assert {(row["source_file"].rsplit("/", 1)[-1], row["host_hash"]) for row in rows} == {
        ("TransportSecurity", _hash("net.test")),
        ("TransportSecurity", _hash("old.test")),
    }
    assert {row["source_file"].endswith("Network/TransportSecurity") for row in rows} == {True, False}


def test_a_profile_without_the_file_gives_nothing_and_no_warning(tmp_path: Path, chrome: Path) -> None:
    context, rows = _run(tmp_path, chrome)

    assert (rows, _codes(context)) == ([], [])


# ----------------------------------------------------------------------
# Naming the hosts
# ----------------------------------------------------------------------


def _hosts(rows: list[dict[str, Any]]) -> dict[str, str | None]:
    return {row["host_hash"]: row["host"] for row in rows}


def test_a_hash_is_named_by_a_host_of_the_history_or_a_cookie_of_the_same_profile(tmp_path: Path, chrome: Path) -> None:
    _set_urls(chrome, ["https://Page.History.test:8443/a?b=1", "https://user@Other.History.test/"])
    _set_cookie_hosts(_profile(chrome) / "Network" / "Cookies", [".net.cookie.test", "plain.cookie.test"])
    fx.chromium_cookies(_profile(chrome) / "Cookies")
    _set_cookie_hosts(_profile(chrome) / "Cookies", [".old.cookie.test"])
    names = ["page.history.test", "other.history.test", "net.cookie.test", "plain.cookie.test", "old.cookie.test", "unknown.test"]
    _write(chrome, {"version": 2, "sts": [_sts(_hash(name)) for name in names]})

    context, rows = _run(tmp_path, chrome)

    assert _codes(context) == []
    assert _hosts(rows) == {_hash(name): (None if name == "unknown.test" else name) for name in names}


def test_a_host_with_a_trailing_dot_is_named_like_the_host_without_it(tmp_path: Path, chrome: Path) -> None:
    _set_urls(chrome, ["https://dot.test./x"])
    _set_cookie_hosts(_profile(chrome) / "Network" / "Cookies", [".cdot.test."])
    _write(chrome, {"version": 2, "sts": [_sts(_hash("dot.test")), _sts(_hash("cdot.test"))]})

    _, rows = _run(tmp_path, chrome)

    assert _hosts(rows) == {_hash("dot.test"): "dot.test", _hash("cdot.test"): "cdot.test"}


def test_only_a_name_chromium_would_hash_names_a_host(tmp_path: Path, chrome: Path) -> None:
    refused = ["a..test", "x" * 64 + ".test", "bad!.test", "é.test", "-start.test", "last.-end", ".".join(["a" * 63] * 4)]
    hashable = ["under_score.test", "a" * 63 + ".test", "single"]
    _set_urls(chrome, [f"https://{name}/" for name in [*refused, *hashable]])
    _set_cookie_hosts(_profile(chrome) / "Network" / "Cookies", [*refused, *hashable])
    _write(chrome, {"version": 2, "sts": [_sts(_hash(name)) for name in hashable]})

    _, rows = _run(tmp_path, chrome)

    assert {row["host"] for row in rows} == set(hashable)


@pytest.mark.parametrize("name", ["a..test", "x" * 64 + ".test", "bad!.test", "é.test", "UPPER!.test", "last.-end"])
def test_a_refused_name_matching_a_hash_does_not_name_it(tmp_path: Path, chrome: Path, name: str) -> None:
    # An entry whose hash is that of a name Chromium would not hash: only possible if another program wrote it, and still no host.
    wire = b"".join(bytes([len(label.encode())]) + label.encode() for label in name.lower().split(".")) + b"\x00"
    forged = base64.b64encode(hashlib.sha256(wire).digest()).decode()
    _set_cookie_hosts(_profile(chrome) / "Network" / "Cookies", [name])
    _write(chrome, {"version": 2, "sts": [_sts(forged)]})

    _, rows = _run(tmp_path, chrome)

    assert {row["host"] for row in rows} == {None}


def test_a_profile_without_history_is_still_named_by_its_cookies(tmp_path: Path, chrome: Path) -> None:
    (_profile(chrome) / "History").unlink()
    _set_cookie_hosts(_profile(chrome) / "Network" / "Cookies", [".cookie.test"])
    _write(chrome, {"version": 2, "sts": [_sts(_hash("cookie.test")), _sts(_hash("example.test"))]})

    context, rows = _run(tmp_path, chrome)

    assert _codes(context) == []
    assert _hosts(rows) == {_hash("cookie.test"): "cookie.test", _hash("example.test"): None}


def test_a_database_that_cannot_be_read_gives_no_host_and_the_other_still_does(tmp_path: Path, chrome: Path) -> None:
    _set_urls(chrome, ["https://history.test/"])
    _set_cookie_hosts(_profile(chrome) / "Network" / "Cookies", [".cookie.test"])
    _write(chrome, {"version": 2, "sts": [_sts(_hash("history.test")), _sts(_hash("cookie.test"))]})
    (_profile(chrome) / "Network" / "Cookies").write_bytes(b"this is not a database" * 100)

    context, rows = _run(tmp_path, chrome)

    assert _hosts(rows) == {_hash("history.test"): "history.test", _hash("cookie.test"): None}
    assert _codes(context) == ["W_BROWSER_DATABASE_UNREADABLE"]
    assert "Network/Cookies" in context.warnings[0]
    assert len(rows) == 4


def test_a_history_that_cannot_be_read_leaves_the_cookie_hosts(tmp_path: Path, chrome: Path) -> None:
    _set_cookie_hosts(_profile(chrome) / "Network" / "Cookies", [".cookie.test"])
    _write(chrome, {"version": 2, "sts": [_sts(_hash("cookie.test")), _sts(_hash("example.test"))]})
    (_profile(chrome) / "History").write_bytes(b"\x00" * 4096)

    context, rows = _run(tmp_path, chrome)

    assert _hosts(rows) == {_hash("cookie.test"): "cookie.test", _hash("example.test"): None}
    assert _codes(context) == ["W_BROWSER_DATABASE_UNREADABLE"]


def test_a_database_without_the_table_names_nothing_and_is_no_warning(tmp_path: Path, chrome: Path) -> None:
    with closing(sqlite3.connect(_profile(chrome) / "History")) as db:
        db.execute("DROP TABLE urls")
        db.commit()
    _set_cookie_hosts(_profile(chrome) / "Network" / "Cookies", [".cookie.test"])
    _write(chrome, {"version": 2, "sts": [_sts(_hash("example.test"))]})

    context, rows = _run(tmp_path, chrome)

    assert _codes(context) == []
    assert {row["host"] for row in rows} == {None}


def test_the_databases_are_read_only_when_there_is_an_entry(tmp_path: Path, chrome: Path) -> None:
    (_profile(chrome) / "History").write_bytes(b"not a database")
    _write(chrome, {"version": 2, "sts": [], "expect_ct": []})

    context, rows = _run(tmp_path, chrome)

    assert (rows, _codes(context)) == ([], [])


def test_the_evidence_databases_are_not_opened(tmp_path: Path, chrome: Path) -> None:
    before = {path.name: path.read_bytes() for path in (_profile(chrome) / "History", _profile(chrome) / "Network" / "Cookies")}
    _write(chrome, {"version": 2, "sts": [_sts(_hash("example.test"))]})

    _run(tmp_path, chrome)

    assert before == {path.name: path.read_bytes() for path in (_profile(chrome) / "History", _profile(chrome) / "Network" / "Cookies")}
    assert not list(_profile(chrome).rglob("*-shm"))
    assert not list(_profile(chrome).rglob("*-wal"))


def test_a_non_ascii_host_is_never_lowercased_into_an_ascii_name(tmp_path: Path, chrome: Path) -> None:
    # U+212A (the Kelvin sign) is "k" to str.lower(), but Chromium lowercases ASCII only and would not hash this name.
    _set_urls(chrome, ["https://\u212a.history.test/"])
    _set_cookie_hosts(_profile(chrome) / "Network" / "Cookies", [".\u212a.cookie.test"])
    _write(chrome, {"version": 2, "sts": [_sts(_hash("k.history.test")), _sts(_hash("k.cookie.test"))]})

    _, rows = _run(tmp_path, chrome)

    assert _hosts(rows) == {_hash("k.history.test"): None, _hash("k.cookie.test"): None}


@pytest.mark.parametrize(
    ("url", "host"),
    [
        ("https://Example.TEST:8443/p?q=1", "Example.TEST"),
        ("https://user:pw@Example.test/", "Example.test"),
        ("https://example.test./", "example.test."),
        ("https://[::1]:8080/", "[::1]"),
        ("file:///c:/x", None),
        ("about:blank", None),
    ],
)
def test_the_host_of_a_history_url_is_taken_as_written(url: str, host: str | None) -> None:
    from atoami.runners.browser.transport_security import candidate_name, url_host  # noqa: PLC0415

    assert url_host(url) == host
    assert candidate_name("\u212a.test") is None
    assert candidate_name("K.test") == "k.test"
