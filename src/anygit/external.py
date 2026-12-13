"""External adapter protocol.

Quote this block in the docs.

An external adapter is an executable configured with repo-local git config
only (never ``--global``):

    git config --local anygit.adapter.<id>.command "<executable> [args]"
    git config --local anygit.adapter.<id>.extensions ".widget .other"

Anygit writes one UTF-8 JSON object to the executable's stdin and reads one
UTF-8 JSON object from stdout. The process is not invoked through a shell.
``parse`` and ``render`` are required. ``diff`` and ``merge`` are optional:
respond with ``{"ok": false, "error": "unsupported"}`` and Anygit uses the
built-in field-level diff and merge on the parsed documents.

Requests use ``"version": 1``.

parse:

    {"version": 1, "op": "parse", "data_b64": "<base64 file bytes>"}

    {"version": 1, "ok": true, "document": {"format_id": "<id>", "components": {"R12": {"value": "10k"}}}}

render:

    {"version": 1, "op": "render", "document": {"format_id": "<id>", "components": {}}, "original_b64": "<base64 or omitted>"}

    {"version": 1, "ok": true, "data_b64": "<base64 file bytes>"}

diff (optional):

    {"version": 1, "op": "diff", "before": {"format_id": "<id>", "components": {}}, "after": {"format_id": "<id>", "components": {}}}

    {"version": 1, "ok": true, "changes": [{"key": "R12", "field": "value", "before": "10k", "after": "4.7k"}]}

merge (optional):

    {"version": 1, "op": "merge", "base": {}, "ours": {}, "theirs": {}}

    {"version": 1, "ok": true, "document": {"format_id": "<id>", "components": {}}, "conflicts": [{"key": "R12", "field": "value", "base": "10k", "ours": "4.7k", "theirs": "1k"}]}

``before``, ``after``, ``base``, ``ours``, and ``theirs`` use the same
document object as ``parse``. Null field values on changes and conflicts are
JSON ``null``. A failure is ``{"version": 1, "ok": false, "error": "<message>"}``.

The process must exit 0. ``version`` must be the integer 1 and ``ok`` must
be a boolean. ``data_b64`` is standard base64. Missing required fields,
a repeated JSON key, a non-zero exit, a different version, or more than
8 MiB of output is an error. The whole exchange is limited to 30 seconds.

Python packages can register without an executable. The entry-point group
``anygit.adapters`` loads an Adapter instance, an Adapter subclass, or a
zero-argument factory. Package scan of ``anygit.adapters`` still runs.
"""

from __future__ import annotations

import base64
import json
import os
import selectors
import shlex
import subprocess
import time
from typing import Any

from anygit.adapter import Adapter, Conflict, Document, FieldChange, MergeResult
from anygit.registry import valid_adapter_id


class Unsupported(ValueError):
    """The executable does not implement this operation."""


PROTOCOL_VERSION = 1
MAX_OUTPUT_BYTES = 8 * 1024 * 1024
COMMAND_TIMEOUT_SECONDS = 30.0


class ExternalAdapter(Adapter):
    """Adapter that delegates to a configured executable."""

    def __init__(self, adapter_id: str, extensions: tuple[str, ...], command: str) -> None:
        if not valid_adapter_id(adapter_id):
            raise ValueError(f"unsafe adapter id {adapter_id!r}")
        self.id = adapter_id
        self.extensions = extensions
        self.command = command

    def parse(self, data: bytes) -> Document:
        response = _invoke(
            self.command,
            {"version": PROTOCOL_VERSION, "op": "parse", "data_b64": _b64(data)},
        )
        if "document" not in response:
            raise ValueError(f"{self.id}: parse response missing document")
        return document_from_json(response["document"], default_format=self.id)

    def render(self, document: Document, original: bytes | None = None) -> bytes:
        payload: dict[str, Any] = {
            "version": PROTOCOL_VERSION,
            "op": "render",
            "document": document_to_json(document),
        }
        if original is not None:
            payload["original_b64"] = _b64(original)
        response = _invoke(self.command, payload)
        if "data_b64" not in response:
            raise ValueError(f"{self.id}: render response missing data_b64")
        return _decode_b64(response["data_b64"], f"{self.id}: data_b64")

    def diff(self, before: Document, after: Document) -> list[FieldChange]:
        try:
            response = _invoke(
                self.command,
                {
                    "version": PROTOCOL_VERSION,
                    "op": "diff",
                    "before": document_to_json(before),
                    "after": document_to_json(after),
                },
            )
        except Unsupported:
            return super().diff(before, after)
        return _changes_from(response)

    def merge(self, base: Document, ours: Document, theirs: Document) -> MergeResult:
        try:
            response = _invoke(
                self.command,
                {
                    "version": PROTOCOL_VERSION,
                    "op": "merge",
                    "base": document_to_json(base),
                    "ours": document_to_json(ours),
                    "theirs": document_to_json(theirs),
                },
            )
        except Unsupported:
            return super().merge(base, ours, theirs)
        if "document" not in response:
            raise ValueError(f"{self.id}: merge response missing document")
        if "conflicts" not in response:
            raise ValueError(f"{self.id}: merge response missing conflicts")
        return MergeResult(
            document=document_from_json(response["document"], default_format=self.id),
            conflicts=_conflicts_from(response["conflicts"]),
        )


def document_to_json(document: Document) -> dict[str, Any]:
    return {
        "format_id": document.format_id,
        "components": {
            key: dict(fields) for key, fields in document.components.items()
        },
    }


def document_from_json(payload: Any, default_format: str) -> Document:
    if not isinstance(payload, dict):
        raise ValueError("document must be an object")
    if "components" not in payload:
        raise ValueError("document missing components")
    raw_components = payload["components"]
    if not isinstance(raw_components, dict):
        raise ValueError("document.components must be an object")
    components: dict[str, dict[str, str]] = {}
    for key, fields in raw_components.items():
        if not isinstance(key, str) or not key:
            raise ValueError("component key must be a string")
        if not isinstance(fields, dict):
            raise ValueError(f"component {key} must be an object")
        parsed: dict[str, str] = {}
        for name, value in fields.items():
            if not isinstance(name, str):
                raise ValueError(f"component {key} field name must be a string")
            if not isinstance(value, str):
                raise ValueError(f"component {key} field {name} must be a string")
            parsed[name] = value
        components[key] = parsed
    if "format_id" in payload and payload["format_id"] is not None:
        format_id = payload["format_id"]
        if not isinstance(format_id, str):
            raise ValueError("document format_id must be a string")
    else:
        format_id = default_format
    return Document(format_id=format_id, components=components)


def _invoke(command: str, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        raise ValueError(f"invalid adapter command: {exc}") from exc
    if not argv:
        raise ValueError("adapter command is empty")
    try:
        proc = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except FileNotFoundError as exc:
        raise ValueError(f"adapter command not found: {argv[0]}") from exc
    try:
        code, out, err = _exchange(proc, json.dumps(payload).encode("utf-8"))
    except Exception:
        _terminate(proc)
        raise
    if code != 0:
        detail = err.decode("utf-8", errors="replace").strip()
        message = f"adapter command exited {code}"
        if detail:
            message = f"{message}: {detail[:500]}"
        raise ValueError(message)
    return _parse_response(out)


def _exchange(proc: subprocess.Popen[bytes], payload: bytes) -> tuple[int, bytes, bytes]:
    stdin = proc.stdin
    stdout = proc.stdout
    stderr = proc.stderr
    if stdin is None or stdout is None or stderr is None:
        raise ValueError("adapter command pipes are unavailable")
    for stream in (stdin, stdout, stderr):
        os.set_blocking(stream.fileno(), False)
    out = bytearray()
    err = bytearray()
    offset = 0
    deadline = time.monotonic() + COMMAND_TIMEOUT_SECONDS
    selector = selectors.DefaultSelector()
    try:
        if payload:
            selector.register(stdin, selectors.EVENT_WRITE)
        else:
            stdin.close()
        selector.register(stdout, selectors.EVENT_READ, out)
        selector.register(stderr, selectors.EVENT_READ, err)
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ValueError("adapter command timed out")
            events = selector.select(remaining)
            if not events:
                raise ValueError("adapter command timed out")
            for key, _mask in events:
                if key.fileobj is stdin:
                    chunk = payload[offset : offset + 65536]
                    try:
                        written = os.write(stdin.fileno(), chunk)
                    except BlockingIOError:
                        continue
                    except BrokenPipeError:
                        _drop_stream(selector, stdin)
                        continue
                    if written <= 0:
                        continue
                    offset += written
                    if offset >= len(payload):
                        _drop_stream(selector, stdin)
                    continue
                buffer = key.data
                try:
                    block = os.read(key.fileobj.fileno(), 65536)
                except BlockingIOError:
                    continue
                if not block:
                    _drop_stream(selector, key.fileobj)
                    continue
                if len(buffer) + len(block) > MAX_OUTPUT_BYTES:
                    raise ValueError("adapter output exceeds size limit")
                buffer.extend(block)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError("adapter command timed out")
        try:
            code = proc.wait(timeout=remaining)
        except subprocess.TimeoutExpired as exc:
            raise ValueError("adapter command timed out") from exc
        return code, bytes(out), bytes(err)
    finally:
        selector.close()


def _drop_stream(selector: selectors.BaseSelector, stream: Any) -> None:
    try:
        selector.unregister(stream)
    except KeyError:
        pass
    try:
        stream.close()
    except OSError:
        pass


def _terminate(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is None:
        proc.kill()
    for stream in (proc.stdin, proc.stdout, proc.stderr):
        if stream is not None and not stream.closed:
            try:
                stream.close()
            except OSError:
                pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def _json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """Reject a repeated key so a later empty value cannot hide an earlier one."""
    values: dict[str, Any] = {}
    for key, value in pairs:
        if key in values:
            raise ValueError(f"duplicate JSON key {key!r}")
        values[key] = value
    return values


def _parse_response(out: bytes) -> dict[str, Any]:
    if not out:
        raise ValueError("adapter command returned no output")
    try:
        response = json.loads(out.decode("utf-8"), object_pairs_hook=_json_object)
    except UnicodeDecodeError as exc:
        raise ValueError("adapter returned non-UTF-8 output") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"adapter returned invalid JSON: {exc}") from exc
    if not isinstance(response, dict):
        raise ValueError("adapter response must be an object")
    if "version" not in response:
        raise ValueError("adapter response missing version")
    version = response["version"]
    if type(version) is not int or version != PROTOCOL_VERSION:
        raise ValueError(f"unsupported protocol version {version!r}")
    if "ok" not in response or type(response["ok"]) is not bool:
        raise ValueError("adapter response ok must be a boolean")
    if not response["ok"]:
        error = response.get("error", "adapter failed")
        if error == "unsupported":
            raise Unsupported("unsupported")
        if not isinstance(error, str) or not error:
            raise ValueError("adapter failed")
        raise ValueError(error)
    return response


def _changes_from(response: dict[str, Any]) -> list[FieldChange]:
    if "changes" not in response:
        raise ValueError("diff response missing changes")
    raw = response["changes"]
    if not isinstance(raw, list):
        raise ValueError("changes must be a list")
    changes: list[FieldChange] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("change must be an object")
        changes.append(
            FieldChange(
                key=_require_text(item, "key"),
                field=_require_text(item, "field"),
                before=_require_text_or_null(item, "before"),
                after=_require_text_or_null(item, "after"),
            )
        )
    return changes


def _conflicts_from(raw: Any) -> list[Conflict]:
    if not isinstance(raw, list):
        raise ValueError("conflicts must be a list")
    conflicts: list[Conflict] = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("conflict must be an object")
        conflicts.append(
            Conflict(
                key=_require_text(item, "key"),
                field=_require_text(item, "field"),
                base=_require_text_or_null(item, "base"),
                ours=_require_text_or_null(item, "ours"),
                theirs=_require_text_or_null(item, "theirs"),
            )
        )
    return conflicts


def _require_text(item: dict[str, Any], field: str) -> str:
    if field not in item:
        raise ValueError(f"missing {field}")
    value = item[field]
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    return value


def _require_text_or_null(item: dict[str, Any], field: str) -> str | None:
    if field not in item:
        raise ValueError(f"missing {field}")
    value = item[field]
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string or null")
    return value


def _decode_b64(value: Any, label: str) -> bytes:
    if not isinstance(value, str):
        raise ValueError(f"{label} must be a string")
    try:
        return base64.b64decode(value, validate=True)
    except ValueError as exc:
        raise ValueError(f"{label} is not valid base64") from exc


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")
