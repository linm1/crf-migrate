"""Stdlib CSV import/export for CRF-Migrate record types."""
import csv
import json
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

from src.models import AnnotationRecord, FieldRecord, MatchRecord

T = TypeVar("T", bound=BaseModel)
_LEGACY_STATUS = {"rejected": "re-pairing", "modified": "approved"}


def _export_csv(
    records: list[T],
    model_cls: type[T],
    path: Path,
    json_cols: tuple[str, ...],
    none_to_empty: tuple[str, ...] = (),
) -> None:
    fieldnames = list(model_cls.model_fields)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for record in records:
            data = record.model_dump()
            for col in json_cols:
                data[col] = json.dumps(data[col])
            for col in none_to_empty:
                if data[col] is None:
                    data[col] = ""
            writer.writerow(data)


def _import_csv(
    path: Path,
    existing: list[T],
    model_cls: type[T],
    id_field: str,
    json_cols: tuple[str, ...],
    *,
    allow_new: bool = True,
    row_fixup: Callable[[dict], None] | None = None,
) -> tuple[list[T], list[str]]:
    id_to_row: dict[str, dict] = {}
    new_rows: list[dict] = []
    # utf-8-sig: Excel writes a BOM that would otherwise corrupt the first column name.
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if id_field not in (reader.fieldnames or []):
            raise ValueError(f"CSV is missing the '{id_field}' column")
        for raw_row in reader:
            row = {k: ("" if v is None else v) for k, v in raw_row.items() if k is not None}
            for col in json_cols:
                if col in row and isinstance(row[col], str):
                    row[col] = json.loads(row[col]) if row[col] else None
            if row_fixup is not None:
                row_fixup(row)
            row_id = str(row.get(id_field, "")).strip()
            if row_id:
                id_to_row[row_id] = row
            elif allow_new:
                new_rows.append(row)

    updated = [
        model_cls.model_validate(id_to_row[getattr(rec, id_field)])
        if getattr(rec, id_field) in id_to_row
        else rec
        for rec in existing
    ]
    for row in new_rows:
        row[id_field] = str(uuid.uuid4())
        if "page" in row:
            try:
                row["page"] = int(float(row["page"]))
            except (ValueError, TypeError, OverflowError):
                row["page"] = 1
        updated.append(model_cls.model_validate(row))
    for rec in updated:
        json.dumps(rec.model_dump(), allow_nan=False)  # ValueError on NaN/inf, which a session cannot reload
    flagged = [getattr(rec, id_field) for rec in existing if getattr(rec, id_field) not in id_to_row]
    return updated, flagged


def _fixup_match_row(row: dict) -> None:
    fid = str(row.get("field_id", "")).strip()
    row["field_id"] = None if fid == "" else fid
    raw_conf = row.get("confidence", 0.0)
    row["confidence"] = float(raw_conf) if raw_conf != "" else 0.0
    if row.get("status") in _LEGACY_STATUS:
        row["status"] = _LEGACY_STATUS[row["status"]]


def export_annotations_csv(records: list[AnnotationRecord], path: Path) -> None:
    _export_csv(records, AnnotationRecord, path, ("rect", "style", "anchor_rect"))


def import_annotations_csv(
    path: Path, existing: list[AnnotationRecord]
) -> tuple[list[AnnotationRecord], list[str]]:
    return _import_csv(path, existing, AnnotationRecord, "id", ("rect", "style", "anchor_rect"))


def export_fields_csv(records: list[FieldRecord], path: Path) -> None:
    _export_csv(records, FieldRecord, path, ("rect",))


def import_fields_csv(
    path: Path, existing: list[FieldRecord]
) -> tuple[list[FieldRecord], list[str]]:
    return _import_csv(path, existing, FieldRecord, "id", ("rect",))


def export_matches_csv(records: list[MatchRecord], path: Path) -> None:
    _export_csv(records, MatchRecord, path, ("target_rect",), none_to_empty=("field_id",))


def import_matches_csv(
    path: Path, existing: list[MatchRecord]
) -> tuple[list[MatchRecord], list[str]]:
    return _import_csv(
        path, existing, MatchRecord, "annotation_id", ("target_rect",),
        allow_new=False, row_fixup=_fixup_match_row,
    )
