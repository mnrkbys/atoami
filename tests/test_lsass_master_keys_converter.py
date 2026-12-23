# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""scripts/lsass_master_keys/to_secrets.py with synthetic Volatility JSON only (ADR-0129)."""

from __future__ import annotations

import importlib.util
import io
import json
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "lsass_master_keys" / "to_secrets.py"
_spec = importlib.util.spec_from_file_location("lsass_to_secrets", _SCRIPT)
to_secrets = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(to_secrets)

GUID_A = "0a1b2c3d-4e5f-6071-8293-a4b5c6d7e8f9"
GUID_B = "11111111-2222-3333-4444-555555555555"
KEY_A = "ab" * 64
KEY_B = "cd" * 64
SHA1_B = "ef" * 20


def _row(credtype="dpapi", masterkey=KEY_A, sha1="", guid=GUID_A):
    return {"credtype": credtype, "masterkey": masterkey, "masterkey(sha1)": sha1, "key_guid": guid}


def test_dpapi_rows_become_guid_to_key_pairs():
    text = json.dumps([_row(), _row(masterkey=KEY_B, guid=GUID_B)])
    assert to_secrets.convert(text) == {GUID_A: KEY_A, GUID_B: KEY_B}


def test_non_dpapi_rows_are_dropped_even_with_a_key_looking_value():
    rows = [
        {**_row(credtype="msv", guid="x", masterkey="y"), "NThash": "aa" * 16, "password": "secret"},
        {**_row(credtype="wdigest"), "password": "hunter2"},
        _row(),
    ]
    assert to_secrets.convert(json.dumps(rows)) == {GUID_A: KEY_A}


def test_children_are_read_and_the_guid_is_normalised():
    rows = [{"credtype": "msv", "__children": [_row(guid="{" + GUID_A.upper() + "}", masterkey=KEY_A.upper())]}]
    assert to_secrets.convert(json.dumps(rows)) == {GUID_A: KEY_A}


def test_sha1_is_used_only_when_the_full_key_is_missing():
    rows = [_row(masterkey="None", sha1=SHA1_B, guid=GUID_B), _row(masterkey=KEY_A, sha1=SHA1_B)]
    assert to_secrets.convert(json.dumps(rows)) == {GUID_B: SHA1_B, GUID_A: KEY_A}


def test_the_same_pair_twice_is_kept_once_and_a_conflict_is_refused():
    assert to_secrets.convert(json.dumps([_row(), _row()])) == {GUID_A: KEY_A}
    with pytest.raises(to_secrets.InputError, match="two different keys") as caught:
        to_secrets.convert(json.dumps([_row(), _row(masterkey=KEY_B)]))
    assert KEY_A not in str(caught.value)
    assert KEY_B not in str(caught.value)


def test_no_rows_is_an_empty_object():
    assert to_secrets.convert("[]") == {}


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "{}",
        "[1]",
        json.dumps([_row(masterkey="None")]),
        json.dumps([_row(masterkey="abcd")]),
        json.dumps([_row(guid="None")]),
        json.dumps([_row(guid=GUID_A[:-1])]),
        json.dumps([{"credtype": "dpapi"}]),
        json.dumps([{"credtype": "msv", "__children": {}}]),
    ],
)
def test_malformed_input_is_refused(text):
    with pytest.raises(to_secrets.InputError):
        to_secrets.convert(text)


def test_main_prints_the_pairs_and_refuses_bad_input(monkeypatch, capsys, tmp_path):
    source = tmp_path / "rows.json"
    source.write_text(json.dumps([_row()]), encoding="utf-8")
    assert to_secrets.main(["to_secrets.py", str(source)]) == 0
    assert json.loads(capsys.readouterr().out) == {GUID_A: KEY_A}

    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps([_row(masterkey="zz")])))
    assert to_secrets.main(["to_secrets.py"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "zz" not in captured.err

    assert to_secrets.main(["to_secrets.py", str(tmp_path / "missing.json")]) == 1
    assert "cannot read the input" in capsys.readouterr().err
