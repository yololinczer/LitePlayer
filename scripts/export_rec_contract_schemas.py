"""Export dataclass wire shapes as JSON Schema, using only the standard library.

Run from the repository root: python scripts/export_rec_contract_schemas.py.
Cross-record constraints remain normative in contract docs and codec validation.
"""

import json
import sys
from dataclasses import MISSING, fields
from enum import Enum
from pathlib import Path
from types import UnionType
from typing import get_args, get_origin, get_type_hints

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import recommendation_contracts as contracts


def annotation_schema(annotation):
    origin, args = get_origin(annotation), get_args(annotation)
    if origin is UnionType:
        return {"anyOf": [annotation_schema(item) for item in args]}
    if origin is tuple:
        return {"type": "array", "items": annotation_schema(args[0])}
    if isinstance(annotation, type) and issubclass(annotation, contracts.Record):
        return {"$ref": f"#/$defs/{annotation.__name__}"}
    if isinstance(annotation, type) and issubclass(annotation, Enum):
        return {"type": "string", "enum": [item.value for item in annotation]}
    return {
        "type": {
            str: "string",
            int: "integer",
            float: "number",
            bool: "boolean",
            type(None): "null",
        }[annotation]
    }


def schema():
    definitions = {}
    for cls in contracts.RECORD_TYPES:
        properties, required = {}, []
        hints = get_type_hints(cls)
        for item in fields(cls):
            name = item.name
            if name == "extensions_json":
                continue
            properties[name] = annotation_schema(hints[name])
            if name.endswith("_utc"):
                properties[name]["format"] = "date-time"
            if item.default is MISSING and item.default_factory is MISSING:
                required.append(name)
        definitions[cls.__name__] = {
            "type": "object",
            "properties": properties,
            "required": required,
            "additionalProperties": True,
        }
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "urn:liteplayer:recommendations:contracts:1",
        "title": "REC-CONTRACTS-0 version 1 wire records",
        "description": "Wire shape. Normative field and cross-record invariants are in ../README.md and core/recommendation_contracts.py. Unknown payload fields must remain deletable.",
        "oneOf": [
            {
                "type": "object",
                "properties": {
                    "record_type": {"const": cls.__name__},
                    "schema_version": {"const": 1},
                    "data": {"$ref": f"#/$defs/{cls.__name__}"},
                },
                "required": ["record_type", "schema_version", "data"],
                "additionalProperties": False,
            }
            for cls in contracts.RECORD_TYPES
        ],
        "$defs": definitions,
    }


if __name__ == "__main__":
    destination = (
        Path(__file__).resolve().parents[1]
        / "docs/recommendations/contracts/schemas/contracts-v1.json"
    )
    destination.write_text(json.dumps(schema(), indent=2, ensure_ascii=False) + "\n")
