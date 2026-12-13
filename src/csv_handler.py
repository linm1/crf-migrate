"""CSV import/export for CRF-Migrate record types."""
from __future__ import annotations

import copy
import csv
import json
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from src.models import AnnotationRecord, FieldRecord, MatchRecord

_T = TypeVar("_T", AnnotationRecord, FieldRecord)

_ANNOTATION_FIELDS = list(AnnotationRecord.model_fields)
_FIELD_FIELDS = list(FieldRecord.model_fields)
_MATCH_FIELDS = list(MatchRecord.model_fields)


def _write_csv(path: Path, fieldnames: list[str], rows: list[dict]) -> None:
    """Write rows to a UTF-8 CSV file with explicit header fieldnames."""
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def _read_csv_rows(path: Path) -> list[dict[str, str]]:
    """Read a UTF-8 (or UTF-8-BOM from Excel) CSV file into dicts, coercing missing/None cell values to ''."""
    with open(path, "r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        return [
            {k: ("" if v is None else v) for k, v in row.items() if k is not None}
            for row in reader
        ]


def _parse_page_or_default(value: object, default: int = 1) -> int:
    """Parse a CSV page cell via int(float(...)), falling back to default."""
    try:
        return int(float(value))  # type: ignore[arg-type]
    except (ValueError, TypeError):
        return default


def _import_id_keyed_csv(
    path: Path,
    existing: list[_T],
    model_cls: type[_T],
    unflatten_fn: Callable[[dict[str, str]], dict],
) -> tuple[list[_T], list[str]]:
    """Shared import loop for id-keyed records (AnnotationRecord / FieldRecord)."""
    csv_ids: set[str] = set()
    id_to_row: dict[str, dict] = {}
    new_rows: list[dict] = []

    for raw_row in _read_csv_rows(path):
        row_dict = unflatten_fn(raw_row)
        row_id = str(row_dict.get("id", "")).strip()
        if row_id:
            csv_ids.add(row_id)
            id_to_row[row_id] = row_dict
        else:
            new_rows.append(row_dict)

    # Build updated records from existing (preserving order)
    updated: list[_T] = []
    for record in existing:
        if record.id in id_to_row:
            updated.append(model_cls.model_validate(id_to_row[record.id]))
        else:
            # Missing from CSV -- keep in updated but flag for deletion confirmation
            updated.append(record)

    # Add new records
    for row_dict in new_rows:
        new_row = copy.deepcopy(row_dict)
        new_row["id"] = str(uuid.uuid4())
        if "page" in new_row:
            new_row["page"] = _parse_page_or_default(new_row["page"], default=1)
        updated.append(model_cls.model_validate(new_row))

    flagged = [r.id for r in existing if r.id not in csv_ids]
    return updated, flagged


# ---------------------------------------------------------------------------
# AnnotationRecord CSV support
# ---------------------------------------------------------------------------

def _flatten_record(record: AnnotationRecord) -> dict:
    """Convert AnnotationRecord to a flat dict suitable for CSV export."""
    data = record.model_dump()
    data["rect"] = json.dumps(data["rect"])
    data["style"] = json.dumps(data["style"])
    data["anchor_rect"] = json.dumps(data["anchor_rect"])
    return data


def _unflatten_row(row: dict) -> dict:
    """Convert a flat CSV row back to a dict for AnnotationRecord.model_validate."""
    result = {k: ("" if v is None else v) for k, v in row.items()}
    if "rect" in result and isinstance(result["rect"], str):
        result["rect"] = json.loads(result["rect"])
    if "style" in result and isinstance(result["style"], str):
        result["style"] = json.loads(result["style"])
    if "anchor_rect" in result and isinstance(result["anchor_rect"], str):
        result["anchor_rect"] = json.loads(result["anchor_rect"]) if result["anchor_rect"] else None
    if result.get("rotation") == "":
        result.pop("rotation", None)
    return result


def export_annotations_csv(records: list[AnnotationRecord], path: Path) -> None:
    """Export a list of AnnotationRecord to a CSV file at path."""
    _write_csv(path, _ANNOTATION_FIELDS, [_flatten_record(r) for r in records])


def import_annotations_csv(
    path: Path,
    existing: list[AnnotationRecord],
) -> tuple[list[AnnotationRecord], list[str]]:
    """Import annotations from a CSV file.

    Rules:
    - Rows with a non-empty id: update the matching existing record.
    - Rows with an empty id: create a new AnnotationRecord with a generated UUID.
    - Existing records whose id does not appear in the CSV: flagged (not deleted).

    Returns:
        (updated_records, flagged_deletion_ids)
    """
    return _import_id_keyed_csv(path, existing, AnnotationRecord, _unflatten_row)


# ---------------------------------------------------------------------------
# FieldRecord CSV support
# ---------------------------------------------------------------------------

def _flatten_field_record(record: FieldRecord) -> dict:
    """Convert FieldRecord to a flat dict suitable for CSV export."""
    data = record.model_dump()
    data["rect"] = json.dumps(data["rect"])
    return data


def _unflatten_field_row(row: dict) -> dict:
    """Convert a flat CSV row back to a dict for FieldRecord.model_validate."""
    result = {k: ("" if v is None else v) for k, v in row.items()}
    if "rect" in result and isinstance(result["rect"], str):
        result["rect"] = json.loads(result["rect"])
    for key in ("page_width", "page_height"):
        if result.get(key) == "":
            result.pop(key, None)
    return result


def export_fields_csv(records: list[FieldRecord], path: Path) -> None:
    """Export a list of FieldRecord to a CSV file at path."""
    _write_csv(path, _FIELD_FIELDS, [_flatten_field_record(r) for r in records])


def import_fields_csv(
    path: Path,
    existing: list[FieldRecord],
) -> tuple[list[FieldRecord], list[str]]:
    """Import fields from a CSV file.

    Rules:
    - Rows with a non-empty id: update the matching existing record.
    - Rows with an empty id: create a new FieldRecord with a generated UUID.
    - Existing records whose id does not appear in the CSV: flagged (not deleted).

    Returns:
        (updated_records, flagged_deletion_ids)
    """
    return _import_id_keyed_csv(path, existing, FieldRecord, _unflatten_field_row)


# ---------------------------------------------------------------------------
# MatchRecord CSV support
# ---------------------------------------------------------------------------

def _flatten_match_record(record: MatchRecord) -> dict:
    """Convert MatchRecord to a flat dict suitable for CSV export."""
    data = record.model_dump()
    data["target_rect"] = json.dumps(data["target_rect"])
    data["field_id"] = "" if data["field_id"] is None else data["field_id"]
    return data


def export_matches_csv(records: list[MatchRecord], path: Path) -> None:
    """Export a list of MatchRecord to a CSV file at path."""
    _write_csv(path, _MATCH_FIELDS, [_flatten_match_record(r) for r in records])


def import_matches_csv(
    path: Path, existing: list[MatchRecord]
) -> tuple[list[MatchRecord], list[str]]:
    """Import matches from a CSV file, updating existing records by annotation_id.

    Returns:
        (updated_records, flagged_annotation_ids)
        flagged_annotation_ids are IDs of existing records missing from the CSV.
    """
    id_to_row: dict[str, dict] = {}
    for raw_row in _read_csv_rows(path):
        row_dict: dict = dict(raw_row)
        if "target_rect" in row_dict and isinstance(row_dict["target_rect"], str):
            row_dict["target_rect"] = json.loads(row_dict["target_rect"])
        fid = str(row_dict.get("field_id", "")).strip()
        row_dict["field_id"] = None if fid == "" else fid
        row_dict["confidence"] = float(row_dict.get("confidence", 0.0))
        # Migrate legacy status values from old CSVs
        status_val = row_dict.get("status", "")
        if status_val == "rejected":
            row_dict["status"] = "re-pairing"
        elif status_val == "modified":
            row_dict["status"] = "approved"
        annot_id = str(row_dict.get("annotation_id", "")).strip()
        if annot_id:
            id_to_row[annot_id] = row_dict

    updated = [
        MatchRecord.model_validate(id_to_row[record.annotation_id])
        if record.annotation_id in id_to_row
        else record
        for record in existing
    ]
    flagged = [r.annotation_id for r in existing if r.annotation_id not in id_to_row]
    return updated, flagged
