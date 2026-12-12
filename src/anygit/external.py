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
document object as ``parse``. Null field values are JSON ``null``. A failure
is ``{"version": 1, "ok": false, "error": "<message>"}``.

Python packages can register without an executable. The entry-point group
``anygit.adapters`` loads an Adapter instance, an Adapter subclass, or a
zero-argument factory. Package scan of ``anygit.adapters`` still runs.
"""

from __future__ import annotations

import base64
import json
import shlex
import subprocess
from typing import Any

from anygit.adapter import Adapter, Conflict, Document, FieldChange, MergeResult


class Unsupported(ValueError):
    """The executable does not implement this operation."""


class ExternalAdapter(Adapter):
    """Adapter that delegates to a configured executable."""

    def __init__(self, adapter_id: str, extensions: tuple[str, ...], command: str) -> None:
        self.id = adapter_id
        self.extensions = extensions
        self.command = command

    def parse(self, data: bytes) -> Document:
        response = _invoke(
            self.command,
            {"version": 1, "op": "parse", "data_b64": _b64(data)},
        )
        return document_from_json(response["document"], default_format=self.id)

    def render(self, document: Document, original: bytes | None = None) -> bytes:
        payload: dict[str, Any] = {
            "version": 1,
            "op": "render",
            "document": document_to_json(document),
        }
        if original is not None:
            payload["original_b64"] = _b64(original)
        response = _invoke(self.command, payload)
        try:
            return base64.b64decode(response["data_b64"])
        except (KeyError, ValueError) as exc:
            raise ValueError(f"{self.id}: render response missing data_b64") from exc

    def diff(self, before: Document, after: Document) -> list[FieldChange]:
        try:
            response = _invoke(
                self.command,
                {
                    "version": 1,
                    "op": "diff",
                    "before": document_to_json(before),
                    "after": document_to_json(after),
                },
            )
        except Unsupported:
            return super().diff(before, after)
        changes: list[FieldChange] = []
        for item in response.get("changes", []):
            changes.append(
                FieldChange(
                    key=str(item["key"]),
                    field=str(item["field"]),
                    before=_optional_str(item.get("before")),
                    after=_optional_str(item.get("after")),
                )
            )
        return changes

    def merge(self, base: Document, ours: Document, theirs: Document) -> MergeResult:
        try:
            response = _invoke(
                self.command,
                {
                    "version": 1,
                    "op": "merge",
                    "base": document_to_json(base),
                    "ours": document_to_json(ours),
                    "theirs": document_to_json(theirs),
                },
            )
        except Unsupported:
            return super().merge(base, ours, theirs)
        document = document_from_json(response["document"], default_format=self.id)
        conflicts: list[Conflict] = []
        for item in response.get("conflicts", []):
            conflicts.append(
                Conflict(
                    key=str(item["key"]),
                    field=str(item["field"]),
                    base=_optional_str(item.get("base")),
                    ours=_optional_str(item.get("ours")),
                    theirs=_optional_str(item.get("theirs")),
                )
            )
        return MergeResult(document=document, conflicts=conflicts)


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
    raw_components = payload.get("components", {})
    if not isinstance(raw_components, dict):
        raise ValueError("document.components must be an object")
    components: dict[str, dict[str, str]] = {}
    for key, fields in raw_components.items():
        if not isinstance(fields, dict):
            raise ValueError(f"component {key} must be an object")
        components[str(key)] = {
            str(name): "" if value is None else str(value) for name, value in fields.items()
        }
    format_id = payload.get("format_id") or default_format
    return Document(format_id=str(format_id), components=components)


def _invoke(command: str, payload: dict[str, Any]) -> dict[str, Any]:
    try:
        argv = shlex.split(command)
    except ValueError as exc:
        raise ValueError(f"invalid adapter command: {exc}") from exc
    if not argv:
        raise ValueError("adapter command is empty")
    try:
        completed = subprocess.run(
            argv,
            input=json.dumps(payload).encode("utf-8"),
            capture_output=True,
            check=False,
            timeout=30,
        )
    except FileNotFoundError as exc:
        raise ValueError(f"adapter command not found: {argv[0]}") from exc
    except subprocess.TimeoutExpired as exc:
        raise ValueError("adapter command timed out") from exc
    if not completed.stdout:
        detail = completed.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(detail or f"adapter command exited {completed.returncode}")
    try:
        response = json.loads(completed.stdout.decode("utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"adapter returned invalid JSON: {exc}") from exc
    if not isinstance(response, dict):
        raise ValueError("adapter response must be an object")
    if not response.get("ok", False):
        error = str(response.get("error", "adapter failed"))
        if error == "unsupported":
            raise Unsupported(error)
        raise ValueError(error)
    return response


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _optional_str(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)
