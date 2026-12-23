# SPDX-License-Identifier: AGPL-3.0-or-later
# SPDX-FileCopyrightText: 2026 Minoru Kobayashi <unknownbit@gmail.com>
"""The pure parts of ``cyberchef.bake`` (docs/mcp/06-evidence-access.md「CyberChef」, ADR-0183).

The request's check (a recipe and one input), what its records may carry of it, the columns of the two job kinds, and the
splitting of a text output into rows. Nothing here opens a job, a case or a process: acceptance
(:mod:`atoami.mcp.adhoc_cyberchef`) and the worker (:mod:`atoami.runners.files.cyberchef_job`) build on it.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import io
import json
import string
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from atoami.runners.files.cyberchef_ops import allowed_operations, file_list_operations, fixed_choice_arguments, sanitise
from atoami.runners.memory.adhoc import AdhocParamError, ArgSpec, validate_each_argument

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping

#: The script run under Node.js: the launch check, the list of operations, and the job itself.
RUNNER_SCRIPT = Path(__file__).with_name("cyberchef_runner.mjs")

#: The catalog's name of the tool; the access log and the job's records know the program by ``TOOLS_KEY``.
TOOL = "cyberchef.bake"
TOOLS_KEY = "cyberchef"
DISPLAY_NAME = "CyberChef"

INPUT_ENCODINGS: tuple[str, ...] = ("utf8", "hex", "base64")
MAX_OPERATIONS = 32
#: The most characters one row of an analysis holds; a longer line continues in further rows (``part``). It is ``mcp.query.default_value_chars``
#: at its default, so a row is returned uncut by ``get_adhoc_result`` without arguments (ADR-0192).
MAX_ROW_CHARS = 1024
#: The largest ``offset`` or ``length``; far above any file, below what a signed 64-bit size can hold.
MAX_VALUE = 2**63 - 1

#: What a recipe operation spells its name as, and the arguments it may carry (CyberChef's own "Save recipe" form).
_OPERATION_KEYS = frozenset({"op", "args"})
#: How many unknown names, and how many characters of each, a refusal names.
_MAX_NAMED_UNKNOWN = 8
_MAX_NAME_CHARS = 100
#: How many of an argument's valid choices a refusal lists (a date format has hundreds); ``valid_choices_total`` says how many there are.
_MAX_NAMED_CHOICES = 50

#: The scalar arguments, checked by the table the other tools share. ``recipe`` and ``input`` are checked here (they are not scalars).
ARGS: dict[str, ArgSpec] = {
    "offset": ArgSpec("integer", minimum=0, maximum=MAX_VALUE),
    "length": ArgSpec("integer", minimum=1, maximum=MAX_VALUE),
    "input_encoding": ArgSpec("enum", choices=INPUT_ENCODINGS),
}
_SCALARS = frozenset(ARGS)
_OTHER_ARGUMENTS = frozenset({"recipe", "input"})

#: The columns of an analysis job's rows, and of a derivation job's one row.
ANALYSIS_COLUMNS: tuple[tuple[str, str], ...] = (("line", "integer"), ("part", "integer"), ("text", "text"))
DERIVATION_COLUMNS: tuple[tuple[str, str], ...] = (("length", "integer"), ("sha256", "text"), ("file_output", "text"))

#: The name of the one file a derivation job writes into ``files/``.
OUTPUT_FILE = "cyberchef.bin"

#: What a failed refusal of the node's own output says to do (06章「出力」): three ways out, by what the caller wants from the bytes.
NOT_TEXT_MESSAGE = (
    "the recipe's output is not text. If the bytes are text, end the recipe with Decode text "
    "(UTF-8 (65001) or UTF-16LE (1200)) to read them here. To analyze them as a binary, keep them with cyberchef.bake in "
    "start_adhoc_derivation: it registers a derived_files that the file tools read (read_evidence_file, YARA, PE information, capa, "
    "FLOSS, speakeasy, the range input of the next cyberchef). To only look at a few bytes, end the recipe with To Hex or To Hexdump"
)
#: A list of files (what ``Untar`` makes) is bytes, but no operation can turn it into text, so ``To Hex`` is not advice for it.
NOT_TEXT_LIST_MESSAGE = (
    "the recipe's output is a list of files, which is not text and cannot be made text by a later operation; "
    "use start_adhoc_derivation with cyberchef.bake to keep the files"
)
TOO_LARGE_MESSAGE = (
    "the output of an operation of the recipe is larger than the limit; narrow the input range, or change the operation that exceeds it "
    "(a later operation cannot undo it, and a derivation job has the same limit, so changing the tool does not help)"
)


class CyberchefParamError(AdhocParamError):
    """A refused request with the machine-readable facts beside the field (``details.unknown_ops``, ``details.limit``)."""

    def __init__(self, field: str, message: str, **details: Any) -> None:  # noqa: ANN401 -- the facts a refusal names
        super().__init__(field, message)
        self.details = details


@dataclass(frozen=True, slots=True)
class Limits:
    """The sizes ``mcp.adhoc.cyberchef`` bounds a request by."""

    max_input_bytes: int
    max_file_bytes: int
    max_recipe_bytes: int


@dataclass(frozen=True, slots=True)
class Request:
    """A request that passed the check: what its records may carry, and the input as the worker will get it."""

    #: The operations' names as CyberChef shows them (not as the request spelled them), and the recipe's hash and size (of its compact JSON).
    operations: tuple[str, ...]
    recipe_sha256: str
    recipe_bytes: int
    #: ``None`` for a file range; for a value, the bytes ``input`` and ``input_encoding`` give, and the encoding as the request named it.
    value: bytes | None
    input_encoding: str
    #: A file range's ``offset`` and, when the request named one, ``length``.
    offset: int
    length: int | None

    @property
    def from_file(self) -> bool:
        return self.value is None


def compact_recipe(recipe: object) -> bytes:
    """The recipe as UTF-8 compact JSON: the form its size and hash are taken of, so one recipe is one hash however it was spaced."""
    return json.dumps(recipe, ensure_ascii=False, separators=(",", ":")).encode("utf-8", errors="surrogatepass")


def _refuse(message: str, field: str, **details: Any) -> CyberchefParamError:  # noqa: ANN401 -- the facts a refusal names
    return CyberchefParamError(field, message, **details)


def _checked_recipe(recipe: object, *, allowed: Mapping[str, str], limits: Limits) -> tuple[tuple[str, ...], bytes]:
    """The recipe's operation names and compact JSON, or the refusal: 1 to 32 operations, a bounded size, only operations the version has."""
    if not isinstance(recipe, list) or not recipe:
        msg = 'recipe must be an array of 1 to 32 operations ({"op": <name>, "args": [...]})'
        raise _refuse(msg, "recipe")
    if len(recipe) > MAX_OPERATIONS:
        msg = f"recipe has {len(recipe)} operations; the most is {MAX_OPERATIONS}"
        raise _refuse(msg, "recipe", limit=MAX_OPERATIONS)
    names: list[str] = []
    for index, operation in enumerate(recipe):
        if not isinstance(operation, dict) or not isinstance(operation.get("op"), str) or not operation["op"]:
            msg = f"recipe[{index}] must be an object with an op (the operation's name) and, optionally, args"
            raise _refuse(msg, "recipe")
        if not set(operation) <= _OPERATION_KEYS or not isinstance(operation.get("args", []), list):
            msg = f"recipe[{index}] may hold only op and args, and args must be an array"
            raise _refuse(msg, "recipe")
        names.append(operation["op"])
    body = compact_recipe(recipe)
    if len(body) > limits.max_recipe_bytes:
        msg = f"recipe is {len(body)} bytes as JSON; the most is {limits.max_recipe_bytes}"
        raise _refuse(msg, "recipe", limit=limits.max_recipe_bytes)
    unknown = [name for name in names if sanitise(name) not in allowed]
    if unknown:
        shown = [name[:_MAX_NAME_CHARS] for name in unknown[:_MAX_NAMED_UNKNOWN]]
        msg = "recipe names an operation this server does not run (not in the pinned CyberChef's Node API, or one that is excluded)"
        raise _refuse(msg, "recipe", unknown_ops=shown)
    lists = file_list_operations()
    middle = [name for name in names[:-1] if sanitise(name) in lists]
    if middle:
        msg = f"{allowed[sanitise(middle[0])]} produces a list of files, which no later operation can take; put it last in the recipe"
        raise _refuse(msg, "recipe")
    _check_fixed_choices(recipe, allowed)
    return tuple(allowed[sanitise(name)] for name in names), body


def _json_type(value: object) -> str:
    """The JSON name of a value's type, as the caller wrote it."""
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    return {str: "string", list: "array", dict: "object", type(None): "null"}.get(type(value), "other")


def _check_fixed_choices(recipe: list[Any], allowed: Mapping[str, str]) -> None:
    """Refuse an argument that takes one of a fixed list of strings and holds anything else, a number for a listed string included.

    CyberChef compares it with ``===`` and does not complain: SHA2 with ``256`` instead of ``"256"`` returns a 160-round SHA-256 that is
    not SHA-256. The request is refused, never read as the string, so the caller sees what it sent.
    """
    fixed = fixed_choice_arguments()
    for index, operation in enumerate(recipe):
        values = operation.get("args", [])
        for argument in fixed.get(sanitise(operation["op"]), ()):
            position = argument.index
            if position >= len(values):
                continue
            given, choices = values[position], argument.values
            if isinstance(given, str) and given in choices:
                continue
            shown = json.dumps(given, ensure_ascii=False)[:_MAX_NAME_CHARS]
            kind = _json_type(given)
            # The message is stored in the access log, which never keeps a request's values: it names the value's type, and echoes a value
            # only when it is one of the listed choices. The value itself is in ``details.received``, which goes back to the caller only.
            hint = f', not the string "{given}"' if kind in {"number", "boolean"} and str(given) in choices else ""
            listed = ", ".join(json.dumps(value, ensure_ascii=False) for value in choices[:_MAX_NAMED_CHOICES])
            msg = (
                f"recipe[{index}] {allowed[sanitise(operation['op'])]}: args[{position}] ({argument.name}) must be one of the strings "
                f"{listed}{', ...' if len(choices) > _MAX_NAMED_CHOICES else ''}; the value given is a {kind}{hint}. CyberChef does not check it and would "
                "run another choice, so write the choice as a string"
            )
            raise _refuse(
                msg,
                "recipe",
                op=allowed[sanitise(operation["op"])],
                arg_index=position,
                arg_name=argument.name,
                received=given if len(shown) < _MAX_NAME_CHARS else shown,
                received_type=kind,
                valid_choices=list(choices[:_MAX_NAMED_CHOICES]),
                valid_choices_total=len(choices),
            )


def decode_value(value: str, encoding: str) -> bytes:
    """The bytes a request's ``input`` is, by ``input_encoding``; a value the encoding cannot read is the request's fault."""
    try:
        if encoding == "hex":
            if len(value) % 2 or any(character not in string.hexdigits for character in value):
                raise ValueError  # noqa: TRY301 -- the same refusal as the decoder's own
            return bytes.fromhex(value)
        if encoding == "base64":
            return base64.b64decode(value, validate=True)
        return value.encode("utf-8")
    except (ValueError, binascii.Error, UnicodeEncodeError):
        msg = f"input is not valid {encoding}"
        raise _refuse(msg, "input") from None


def _checked_input(args: dict[str, Any], *, path_given: bool, limits: Limits) -> tuple[bytes | None, str, int, int | None]:
    """Exactly one input: a file range (``path``, ``offset``, ``length``) or a value (``input``, ``input_encoding``, no ``path``)."""
    has_value = "input" in args
    if has_value == path_given:
        msg = (
            "give a file range (path, and offset and length in args) or a value (args.input), not both and not neither"
            if has_value
            else "the input is missing: give path (and offset and length in args) for a file range, or args.input for a value"
        )
        raise _refuse(msg, "path" if has_value else "input")
    if has_value:
        for field in ("offset", "length"):
            if field in args:
                msg = f"{field} is a file range's argument and cannot be given with args.input"
                raise _refuse(msg, field)
        value = args["input"]
        if not isinstance(value, str):
            msg = "input must be a string"
            raise _refuse(msg, "input")
        encoding = args.get("input_encoding", "utf8")
        decoded = decode_value(value, encoding)
        if len(decoded) > limits.max_input_bytes:
            msg = f"input is {len(decoded)} bytes; the most a value in the request may be is {limits.max_input_bytes}"
            raise _refuse(msg, "input", limit=limits.max_input_bytes)
        return decoded, encoding, 0, None
    if "input_encoding" in args:
        msg = "input_encoding is for args.input and cannot be given with a file range"
        raise _refuse(msg, "input_encoding")
    length = args.get("length")
    if isinstance(length, int) and length > limits.max_file_bytes:
        msg = f"length {length} is over {limits.max_file_bytes}, the most a file range may be"
        raise _refuse(msg, "length", limit=limits.max_file_bytes)
    return None, "", int(args.get("offset", 0)), None if length is None else int(length)


def validate_args(args: object, *, path_given: bool, allowed: Mapping[str, str], limits: Limits) -> Request:
    """Refuse a request the table cannot run, as :class:`CyberchefParamError` naming the argument; returns what the records may carry.

    ``allowed`` maps the sanitised names of the operations the pinned CyberChef's Node API runs, less the excluded ones, to the names
    CyberChef shows; the request's ``operations`` are those names, whatever way the request spelled them. Whether a file range lies
    inside its file is :func:`check_range`'s, which needs the file.
    """
    if not isinstance(args, dict):
        msg = "args must be an object with a recipe and an input"
        raise _refuse(msg, "args")
    for name in args:
        if name not in _SCALARS | _OTHER_ARGUMENTS:
            msg = f"{name!r} is not an argument of {TOOL}"
            raise _refuse(msg, str(name))
    scalars = {name: value for name, value in args.items() if name in _SCALARS}
    if "input_encoding" in scalars and scalars["input_encoding"] not in INPUT_ENCODINGS:
        msg = f"input_encoding must be one of {', '.join(INPUT_ENCODINGS)}; a string given as it is is utf8 (the default)"
        raise _refuse(msg, "input_encoding")
    validate_each_argument({TOOL: ARGS}, TOOL, scalars)
    if "recipe" not in args:
        msg = f"{TOOL} needs the argument 'recipe'"
        raise _refuse(msg, "recipe")
    operations, body = _checked_recipe(args["recipe"], allowed=allowed, limits=limits)
    value, encoding, offset, length = _checked_input(args, path_given=path_given, limits=limits)
    return Request(operations, hashlib.sha256(body).hexdigest(), len(body), value, encoding, offset, length)


def check_range(request: Request, size: int, *, max_file_bytes: int) -> tuple[int, int]:
    """The offset and length of a file range against its file's ``size``; a range past the end is refused, never cut.

    A request that gave no ``length`` reads to the end of the file, which must itself be within the limit.
    """
    offset = request.offset
    length = size - offset if request.length is None else request.length
    if offset > size or offset + length > size:
        msg = f"offset {offset} + length {length} is past the end of the file, which is {size} bytes; the range is not cut to fit"
        raise _refuse(msg, "args", file_size=size)
    if length > max_file_bytes:
        msg = f"the range is {length} bytes; the most a file range may be is {max_file_bytes}"
        raise _refuse(msg, "length", limit=max_file_bytes)
    return offset, length


def logged_input(request: Request, *, path: str | None) -> dict[str, Any]:
    """What the acceptance record and the access log keep of the input: a value by its hash and size, a file range by where it is."""
    if request.value is not None:
        return {
            "input_encoding": request.input_encoding,
            "input_bytes": len(request.value),
            "input_sha256": hashlib.sha256(request.value).hexdigest(),
        }
    logged: dict[str, Any] = {"path": path, "offset": request.offset}
    if request.length is not None:
        logged["length"] = request.length
    return logged


def job_summary(args: dict[str, Any], path: str | None, *, by_ref: bool = False) -> dict[str, Any]:
    """What a stored job's records may carry of it (the operations, the recipe's hash and size, the input's form), worked out from ``job.json``'s request.

    ``args`` passed acceptance, so only the shape is read again; the size limits are not applied a second time.
    """
    limits = Limits(max_input_bytes=MAX_VALUE, max_file_bytes=MAX_VALUE, max_recipe_bytes=MAX_VALUE)
    request = validate_args(args, path_given=path is not None or by_ref, allowed=allowed_operations(), limits=limits)
    if by_ref:
        return logged_recipe(request)  # the input is the job's reference, which the records keep as such
    return {**logged_recipe(request), "input": logged_input(request, path=path)}


def logged_recipe(request: Request) -> dict[str, Any]:
    """What the records keep of the recipe: the operations' names, and its hash and size (its arguments can hold keys)."""
    return {"operations": list(request.operations), "recipe_sha256": request.recipe_sha256, "recipe_bytes": request.recipe_bytes}


def rows_from_lines(lines: Iterable[str]) -> Iterator[dict[str, Any]]:
    """The rows of a text output read line by line: one row per line, a line over 1,024 characters in rows of that many (``part``).

    ``lines`` are as a file opened with ``newline="\\n"`` gives them: each ends with its ``\\n`` (the last may not), and nothing else ends
    one, so a lone CR is text. A CR is dropped only when the ``\\n`` follows it (CRLF), not at the very end of the output. Nothing is
    built ahead of what is yielded, so a caller that stops at ``max_rows`` or at a cancel has not read, or split, the rest.
    The rows of one ``line`` joined in ``part`` order are the line. An empty output has no rows; the empty line between two line
    ends is a row with no text.
    """
    for number, raw in enumerate(lines, start=1):
        terminated = raw.endswith("\n")
        line = raw.removesuffix("\n")
        if terminated:
            line = line.removesuffix("\r")
        for part, start in enumerate(range(0, max(len(line), 1), MAX_ROW_CHARS), start=1):
            yield {"line": number, "part": part, "text": line[start : start + MAX_ROW_CHARS]}


def split_rows(text: str) -> Iterator[dict[str, Any]]:
    """:func:`rows_from_lines` of a string (the same lines a file with ``newline="\\n"`` would give)."""
    return rows_from_lines(io.StringIO(text, newline="\n"))


def derivation_row(length: int, sha256: str, file_output: str = OUTPUT_FILE) -> dict[str, Any]:
    """The row of a written file of a derivation job (06章「出力」); a single output is ``cyberchef.bin``."""
    return {"length": length, "sha256": sha256, "file_output": file_output}
