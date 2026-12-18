"""Build a Gemini-compatible JSON Schema subset for structured outputs.

Gemini accepts JSON Schema via ``response_json_schema`` but only supports a
subset of JSON Schema keywords.  Pydantic's ``model_json_schema()`` emits
constructs such as ``additionalProperties``, ``$defs``/``$ref`` and
``default``; passing a Pydantic model directly through the older
``response_schema`` path can also serialize ``additional_properties`` in
snake_case, which the Gemini API rejects with HTTP 400.

This module converts a Pydantic model schema into a self-contained,
deterministic schema using only Gemini-supported keywords, preserving required
fields, types, bounds, enums, titles, and descriptions.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from app.database.models import JobAnalysisResult

# JSON Schema keywords documented as supported by Gemini structured outputs.
# ``additionalProperties`` is intentionally omitted: Pydantic emits it for
# ``extra="forbid"``, and the API rejects the SDK's ``additional_properties``
# serialization; the application still enforces the model locally.
GEMINI_SCHEMA_KEYS = frozenset(
    {
        "type",
        "format",
        "title",
        "description",
        "enum",
        "items",
        "prefixItems",
        "minItems",
        "maxItems",
        "minimum",
        "maximum",
        "anyOf",
        "oneOf",
        "properties",
        "required",
    }
)


def _resolve_ref(ref: str, defs: dict[str, Any]) -> dict[str, Any]:
    for prefix in ("#/$defs/", "#/definitions/"):
        if ref.startswith(prefix):
            name = ref[len(prefix) :].replace("~1", "/").replace("~0", "~")
            target = defs.get(name)
            if not isinstance(target, dict):
                raise ValueError(f"Unresolvable JSON Schema reference: {ref}")
            return target
    raise ValueError(f"Unsupported JSON Schema reference: {ref}")


def _is_null_schema(node: Any) -> bool:
    return isinstance(node, dict) and node.get("type") == "null"


def _combine_nullable(
    node: dict[str, Any],
    non_null_branch: dict[str, Any],
    defs: dict[str, Any],
    stack: frozenset[str],
) -> dict[str, Any]:
    """Convert ``anyOf: [T, null]`` into a Gemini JSON Schema nullable type."""
    result = dict(_sanitize_schema(non_null_branch, defs, stack))
    branch_type = result.get("type")
    if isinstance(branch_type, str):
        result["type"] = [branch_type, "null"]
    elif isinstance(branch_type, list):
        if "null" not in branch_type:
            result["type"] = [*branch_type, "null"]
    else:
        # Cannot express the union as a nullable type; preserve the branches.
        fallback: dict[str, Any] = {
            "anyOf": [
                _sanitize_schema(non_null_branch, defs, stack),
                {"type": "null"},
            ]
        }
        for key in ("title", "description"):
            value = node.get(key)
            if isinstance(value, str) and value:
                fallback[key] = value
        return fallback
    for key in ("title", "description", "format"):
        value = node.get(key)
        if isinstance(value, str) and value:
            result[key] = value
    return result


def _sanitize_schema(
    node: Any,
    defs: dict[str, Any],
    stack: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    if not isinstance(node, dict):
        raise ValueError("Gemini schema nodes must be JSON Schema objects")

    if "$ref" in node:
        ref = str(node["$ref"])
        if ref in stack:
            raise ValueError(
                f"Recursive JSON Schema reference is not supported: {ref}"
            )
        target = _resolve_ref(ref, defs)
        resolved = _sanitize_schema(target, defs, stack | {ref})
        siblings = {
            key: value for key, value in node.items() if key != "$ref"
        }
        if siblings:
            resolved.update(_sanitize_schema(siblings, defs, stack))
        return resolved

    for union_key in ("anyOf", "oneOf"):
        branches = node.get(union_key)
        if isinstance(branches, list):
            null_branches = [branch for branch in branches if _is_null_schema(branch)]
            non_null_branches = [
                branch for branch in branches if not _is_null_schema(branch)
            ]
            if (
                len(null_branches) == 1
                and len(non_null_branches) == 1
                and isinstance(non_null_branches[0], dict)
            ):
                return _combine_nullable(
                    node, non_null_branches[0], defs, stack
                )

            sanitized: dict[str, Any] = {}
            clean_branches = [
                _sanitize_schema(branch, defs, stack) for branch in branches
            ]
            sanitized[union_key] = clean_branches
            for key in ("title", "description", "type"):
                if key in node and key in GEMINI_SCHEMA_KEYS:
                    sanitized[key] = node[key]
            return sanitized

    sanitized: dict[str, Any] = {}
    for key, value in node.items():
        if key not in GEMINI_SCHEMA_KEYS:
            continue
        if key == "properties":
            if not isinstance(value, dict):
                raise ValueError("Schema 'properties' must be an object")
            sanitized["properties"] = {
                prop_name: _sanitize_schema(prop_schema, defs, stack)
                for prop_name, prop_schema in value.items()
            }
        elif key == "required":
            if isinstance(value, list):
                sanitized["required"] = [str(item) for item in value]
        elif key == "items":
            if isinstance(value, dict):
                sanitized["items"] = _sanitize_schema(value, defs, stack)
            elif isinstance(value, list):
                sanitized["items"] = [
                    _sanitize_schema(item, defs, stack) for item in value
                ]
        elif key == "prefixItems":
            if isinstance(value, list):
                sanitized["prefixItems"] = [
                    _sanitize_schema(item, defs, stack) for item in value
                ]
        elif key == "enum":
            if isinstance(value, list):
                sanitized["enum"] = list(value)
        elif key == "type":
            if isinstance(value, str):
                sanitized["type"] = value
            elif isinstance(value, list):
                sanitized["type"] = [str(item) for item in value]
        elif key in {
            "format",
            "title",
            "description",
        }:
            if isinstance(value, str):
                sanitized[key] = value
        elif key in {"minimum", "maximum"}:
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                sanitized[key] = value
        elif key in {"minItems", "maxItems"}:
            if isinstance(value, int) and not isinstance(value, bool):
                sanitized[key] = value
    return sanitized


def build_gemini_response_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Build a self-contained Gemini-compatible JSON Schema for ``model``."""
    raw = model.model_json_schema()
    defs = raw.get("$defs")
    if not isinstance(defs, dict):
        defs = {}
    schema = _sanitize_schema(raw, defs)
    if schema.get("type") != "object":
        raise ValueError("Gemini response schema root must be an object schema")
    return schema


def build_gemini_job_analysis_schema() -> dict[str, Any]:
    """Return the sanitized Gemini structured-output schema for JobAnalysisResult."""
    return build_gemini_response_schema(JobAnalysisResult)
