"""Bounded parsers for the two untrusted data documents."""

import json
import re
from typing import ClassVar

import yaml
from pydantic import ValidationError
from yaml.events import AliasEvent, CollectionEndEvent, CollectionStartEvent, NodeEvent

from .contracts import ModuleDocument, SimulationError, Snapshot, Specification

MAX_YAML_BYTES = 256 * 1024
MAX_SNAPSHOT_BYTES = 8 * 1024 * 1024


def _integer(text: str) -> int:
    if len(text) > 17:
        raise ValueError("integer exceeds exact numeric range")
    value = int(text, 10)
    if abs(value) > 2**53:
        raise ValueError("integer exceeds exact numeric range")
    return value


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if type(key) is not str or key in result:
            raise ValueError("mapping keys must be unique strings")
        result[key] = value
    return result


class _Loader(yaml.SafeLoader):
    # Disable YAML 1.1 coercions (dates, yes/no, octal, merge keys, etc.).
    yaml_implicit_resolvers: ClassVar[dict] = {}

    def construct_mapping(self, node, deep=False):
        return _unique(self.construct_pairs(node, deep=deep))


for tag, pattern, initials in (
    ("bool", r"^(?:true|false)$", "tf"),
    ("null", r"^null$", "n"),
    ("int", r"^-?(?:0|[1-9][0-9]*)$", "-0123456789"),
    ("float", r"^-?(?:0|[1-9][0-9]*)(?:\.[0-9]+(?:[eE][+-]?[0-9]+)?|[eE][+-]?[0-9]+)$", "-0123456789"),
):
    _Loader.add_implicit_resolver(f"tag:yaml.org,2002:{tag}", re.compile(pattern), initials)
_Loader.add_constructor("tag:yaml.org,2002:int", lambda loader, node: _integer(loader.construct_scalar(node)))


def _bytes(raw: bytes, limit: int, location: str) -> str:
    if type(raw) is not bytes or not 0 < len(raw) <= limit:
        raise SimulationError("document_size", location, f"expected 1..{limit} bytes")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SimulationError("invalid_document", location, "expected UTF-8") from exc


def _validate(model, value, location):
    try:
        return model.model_validate(value)
    except ValidationError as exc:
        first = exc.errors(include_input=False, include_context=False, include_url=False)[0]
        path = ".".join(map(str, first["loc"]))
        raise SimulationError("invalid_schema", f"{location}.{path}", first["msg"]) from None


def _read_yaml(raw: bytes, location: str):
    text = _bytes(raw, MAX_YAML_BYTES, location)
    try:
        depth = 0
        for count, event in enumerate(yaml.parse(text, Loader=_Loader), 1):
            if count > 24_000:
                raise ValueError("too many YAML nodes")
            if isinstance(event, AliasEvent) or (
                isinstance(event, NodeEvent) and (event.anchor is not None or getattr(event, "tag", None))
            ):
                raise ValueError("YAML tags, anchors and aliases are forbidden")
            if isinstance(event, CollectionStartEvent):
                depth += 1
                if depth > 32:
                    raise ValueError("YAML nesting exceeds 32")
            elif isinstance(event, CollectionEndEvent):
                depth -= 1
        value = yaml.load(text, Loader=_Loader)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        location = f"{location}:{mark.line + 1}:{mark.column + 1}" if mark else location
        raise SimulationError("invalid_yaml", location, "malformed YAML") from None
    except ValueError as exc:
        raise SimulationError("invalid_yaml", location, str(exc)) from None
    return value


def read_spec(raw: bytes) -> Specification:
    return _validate(Specification, _read_yaml(raw, "spec"), "spec")


def read_module(raw: bytes) -> ModuleDocument:
    """Validate a standalone v1 module's DSL structure, before run-specific type checking."""
    document = _validate(ModuleDocument, _read_yaml(raw, "module"), "module")
    if not document.definition.outputs and not document.definition.contributions:
        raise SimulationError("empty_module", "module", "module produces nothing")
    return document


def _reject_constant(_: str):
    raise ValueError("non-finite JSON constants are forbidden")


def read_snapshot(raw: bytes) -> Snapshot:
    text = _bytes(raw, MAX_SNAPSHOT_BYTES, "snapshot")
    try:
        value = json.loads(
            text, object_pairs_hook=_unique, parse_int=_integer, parse_constant=_reject_constant
        )
    except (ValueError, RecursionError):
        raise SimulationError("invalid_snapshot", "snapshot", "malformed or ambiguous JSON") from None
    return _validate(Snapshot, value, "snapshot")
