"""Compare same-shot Layout 2025 SaveSceneCopy snapshots for live Update QA."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from decimal import Decimal, DecimalException
from itertools import zip_longest
from pathlib import Path
import re

# Layout resaves can recalculate an envelope tangent by a few ulps.
NUMERIC_TOLERANCE = Decimal("1e-12")
NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
INTEGER = re.compile(r"[+-]?[0-9]+")
ITEM_ID = re.compile(r"[1-4][0-9a-fA-F]{7}")
ITEM_COMMANDS = {
    "LoadObjectLayer", "AddNullObject", "AddBone", "AddCamera", "AddLight",
}
EXACT_COMMANDS = ITEM_COMMANDS | {
    "ParentItem", "TargetItem", "GoalObject", "IKGoalItem", "PoleItem",
}


class PreservationError(ValueError):
    """A snapshot is malformed or reports a change outside the expected path."""


@dataclass(frozen=True)
class Record:
    number: int
    text: str


@dataclass(frozen=True)
class Item:
    command: str
    record_index: int
    layer: int | None = None
    reference: str | None = None


@dataclass
class Snapshot:
    records: list[Record]
    items: dict[str, Item]
    key_count: int


def _item(parts, record_index):
    command = parts[0]
    if command == "LoadObjectLayer":
        fields = parts[1].split(None, 2) if len(parts) > 1 else []
        # Layout's one-based layer number comes from the LWO's u16 index.
        if len(fields) != 3 or not fields[0].isdigit() or not 1 <= int(fields[0]) <= 65536:
            raise PreservationError("invalid LoadObjectLayer layer, ID or path")
        layer, item_id, reference = fields
        item = Item(command, record_index, int(layer), reference)
    else:
        item_id = parts[1].split(None, 1)[0] if len(parts) > 1 else ""
        item = Item(command, record_index)
    if not ITEM_ID.fullmatch(item_id):
        raise PreservationError(f"invalid item ID for {command}")
    return item_id.lower(), item


def _read_snapshot(path):
    raw = path.read_bytes()
    if b"\0" in raw or re.search(rb"\r(?!\n)", raw):
        raise PreservationError(f"{path.name} has invalid NUL or CR bytes")
    records = [
        Record(number, line.strip())
        for number, line in enumerate(raw.decode("utf-8", "surrogateescape").split("\n"), 1)
        if line.strip()
    ]
    if [record.text for record in records[:2]] != ["LWSC", "8"]:
        raise PreservationError(f"{path.name} must be an LWSC 8 SaveSceneCopy")
    items = {}
    depth, plugin, key_count = 0, False, 0
    for index, record in enumerate(records[2:], 2):
        parts = record.text.split(None, 1)
        command = parts[0]
        if command == "Key" and len(parts) > 1 and _numeric_fields(parts[1]):
            key_count += 1
        if plugin:
            plugin = command != "EndPlugin"
        elif command == "{":
            depth += 1
        elif command == "}":
            depth -= 1
            if depth < 0:
                raise PreservationError(f"{path.name}:{record.number} unexpected closing brace")
        elif command == "Plugin":
            plugin = True
        elif depth == 0 and command in ITEM_COMMANDS:
            try:
                item_id, item = _item(parts, index)
                if item_id in items:
                    raise PreservationError(f"duplicate Layout item ID {item_id}")
            except PreservationError as error:
                raise PreservationError(f"{path.name}:{record.number} {error}") from error
            items[item_id] = item
        elif depth == 0 and command.startswith("LoadObject"):
            raise PreservationError(f"{path.name}:{record.number} unsupported {command} record")
    if depth or plugin:
        raise PreservationError(f"{path.name} contains an unclosed block")
    if not items:
        raise PreservationError(f"{path.name} contains no Layout items")
    return Snapshot(records, items, key_count)


def _reference_path(reference, folder):
    if reference.startswith('"') and reference.endswith('"'):
        reference = reference[1:-1]
    if reference.startswith(":"):
        reference = "/" + reference[1:]
    return folder / reference


def _same_path(left, right):
    try:
        return left.samefile(right)
    except OSError:
        return left.resolve() == right.resolve()


def _numeric_fields(text):
    fields = text.split()
    return fields if fields and all(NUMBER.fullmatch(field) for field in fields) else []


def _numeric_equal(left, right):
    if left == right:
        return True
    if INTEGER.fullmatch(left) and INTEGER.fullmatch(right):
        return int(left) == int(right)
    try:
        return abs(Decimal(left) - Decimal(right)) <= NUMERIC_TOLERANCE
    except DecimalException:
        return False


def _line_equal(left, right):
    if left == right:
        return True
    left_head, *left_rest = left.split(None, 1)
    right_head, *right_rest = right.split(None, 1)
    if NUMBER.fullmatch(left_head) and NUMBER.fullmatch(right_head):
        left_fields, right_fields = _numeric_fields(left), _numeric_fields(right)
    elif (left_head == right_head and left_rest and right_rest
          and left_head not in EXACT_COMMANDS
          and not left_head.endswith(("Name", "Path", "File", "Tag", "Label"))):
        left_fields = _numeric_fields(left_rest[0])
        right_fields = _numeric_fields(right_rest[0])
    else:
        return False
    return bool(left_fields) and len(left_fields) == len(right_fields) and all(
        _numeric_equal(a, b) for a, b in zip(left_fields, right_fields)
    )


def compare_snapshots(before, after, *, item_id=None, new_path=None):
    """Raise PreservationError unless the only change is the specified object path.

    Omit item_id and new_path to verify an unchanged shot. This checks the
    serialization. The caller measures live selection, undo history and
    loaded LWO geometry in Layout.
    """
    if (item_id is None) != (new_path is None):
        raise PreservationError("specify both item_id and new_path")
    before, after = Path(before), Path(after)
    old, new = _read_snapshot(before), _read_snapshot(after)
    missing = [f"{key} ({old.items[key].command})" for key in sorted(old.items.keys() - new.items.keys())]
    added = [f"{key} ({new.items[key].command})" for key in sorted(new.items.keys() - old.items.keys())]
    if missing or added:
        details = []
        if missing:
            details.append("missing " + ", ".join(missing))
        if added:
            details.append("added " + ", ".join(added))
        raise PreservationError("item IDs changed. " + ". ".join(details))
    for key, previous in old.items.items():
        current = new.items[key]
        if (previous.command, previous.layer) != (current.command, current.layer):
            raise PreservationError(f"item type or object layer changed for {key}")
    if old.key_count != new.key_count:
        raise PreservationError(f"key count changed from {old.key_count} to {new.key_count}")
    if item_id is not None:
        item_id = item_id.lower()
        target = Path(new_path)
        if not target.is_absolute():
            raise PreservationError("new_path must be absolute")
        if item_id not in old.items or old.items[item_id].reference is None:
            raise PreservationError(f"missing object layer target {item_id}")
        previous, current = old.items[item_id], new.items[item_id]
        old_path = _reference_path(previous.reference, before.parent)
        actual = _reference_path(current.reference, after.parent)
        if previous.reference == current.reference or _same_path(old_path, actual):
            raise PreservationError(f"object path did not change for {item_id}")
        if not _same_path(actual, target):
            raise PreservationError(f"wrong object path for {item_id}: {current.reference!r}")
        # Keep the record in place so even a moved load record fails comparison.
        new.records[current.record_index] = Record(
            new.records[current.record_index].number, old.records[previous.record_index].text
        )
    for left, right in zip_longest(old.records, new.records):
        if left is not None and right is not None and _line_equal(left.text, right.text):
            continue
        old_text = f"line {left.number} {left.text!r}" if left else "end of scene"
        new_text = f"line {right.number} {right.text!r}" if right else "end of scene"
        raise PreservationError(f"scene changed: before {old_text}, after {new_text}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("--item-id", help="hexadecimal LoadObjectLayer item ID")
    parser.add_argument("--new-path", type=Path, help="absolute updated object file path")
    args = parser.parse_args()
    try:
        compare_snapshots(args.before, args.after, item_id=args.item_id, new_path=args.new_path)
    except (OSError, PreservationError) as error:
        print(f"FAIL: {error}")
        return 1
    print("PASS: serialized shot preserved")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


def check_prop_addition(before, after, new_path):
    """QA for a generated single-layer prop inserted into a populated shot.

    Return the new ID independently of selection. Require an exact match of
    all prior lines outside the inserted mesh block. This is a fixture check,
    not a runtime authorization to import arbitrary objects.
    """
    before, after, new_path = map(Path, (before, after, new_path))
    old, new = _read_snapshot(before), _read_snapshot(after)
    added = new.items.keys() - old.items.keys()
    if len(added) != 1 or old.items.keys() - new.items.keys():
        raise PreservationError("expected exactly one new item and all prior items")
    key, = added
    item = new.items[key]
    uses = [identity for identity, record in new.items.items()
            if record.reference and _same_path(
                _reference_path(record.reference, after.parent), new_path)]
    if not new_path.is_file() or item.layer != 1 or uses != [key]:
        raise PreservationError("expected one use of the new model on layer 1")
    prior = before.read_bytes().splitlines(keepends=True)
    current = after.read_bytes().splitlines(keepends=True)
    start = new.records[item.record_index].number - 1
    end = start + len(current) - len(prior)
    if end <= start or current[:start] + current[end:] != prior:
        raise PreservationError("existing scene data changed outside the new prop")
    block = [line.strip() for line in current[start:end] if line.strip()]
    if block[-2:] != [b"Plugin PrimitiveHandler 1 MeshPrimitive", b"EndPlugin"]:
        raise PreservationError("unexpected end of generated prop")
    return key
