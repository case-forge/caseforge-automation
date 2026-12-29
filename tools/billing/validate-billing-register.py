#!/usr/bin/env python

from __future__ import annotations

import argparse
import csv
import sys
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path


REQUIRED_COLUMNS = [
    "record_id",
    "client_name",
    "case_ref",
    "matter_type",
    "action_date",
    "source_group",
    "source_file",
    "source_datetime",
    "direction",
    "party",
    "action_type",
    "description",
    "minutes",
    "units",
    "unit_basis",
    "rate_regime",
    "rate_code",
    "unit_rate_gbp",
    "net_amount_gbp",
    "vat_rate",
    "vat_amount_gbp",
    "gross_amount_gbp",
    "fee_earner",
    "hearing_date",
    "status",
    "checked_by",
    "checked_on",
    "validation_notes",
]


TWOPLACES = Decimal("0.01")


def quantise(value: Decimal) -> Decimal:
    return value.quantize(TWOPLACES, rounding=ROUND_HALF_UP)


def parse_decimal(raw: str, field_name: str, errors: list[str], row_num: int) -> Decimal | None:
    text = raw.strip()
    if not text:
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        errors.append(f"row {row_num}: invalid decimal in {field_name}: {raw!r}")
        return None


@dataclass(frozen=True)
class RowKey:
    client_name: str
    action_date: str
    source_file: str
    action_type: str
    net_amount_gbp: str


def validate_row(row: dict[str, str], row_num: int, errors: list[str], warnings: list[str]) -> RowKey:
    for field in ("client_name", "action_date", "source_file", "action_type", "description", "status"):
        if not row[field].strip():
            errors.append(f"row {row_num}: missing required value in {field}")

    minutes = parse_decimal(row["minutes"], "minutes", errors, row_num)
    units = parse_decimal(row["units"], "units", errors, row_num)
    unit_rate = parse_decimal(row["unit_rate_gbp"], "unit_rate_gbp", errors, row_num)
    net_amount = parse_decimal(row["net_amount_gbp"], "net_amount_gbp", errors, row_num)
    vat_rate = parse_decimal(row["vat_rate"], "vat_rate", errors, row_num)
    vat_amount = parse_decimal(row["vat_amount_gbp"], "vat_amount_gbp", errors, row_num)
    gross_amount = parse_decimal(row["gross_amount_gbp"], "gross_amount_gbp", errors, row_num)

    if minutes is not None and minutes < 0:
        errors.append(f"row {row_num}: minutes cannot be negative")
    if units is not None and units < 0:
        errors.append(f"row {row_num}: units cannot be negative")
    if unit_rate is not None and unit_rate < 0:
        errors.append(f"row {row_num}: unit_rate_gbp cannot be negative")
    if net_amount is not None and net_amount < 0:
        errors.append(f"row {row_num}: net_amount_gbp cannot be negative")

    if units is not None and unit_rate is not None and net_amount is not None:
        expected_net = quantise(units * unit_rate)
        if quantise(net_amount) != expected_net:
            errors.append(
                f"row {row_num}: net_amount_gbp {net_amount} does not match units * unit_rate_gbp ({expected_net})"
            )

    if net_amount is not None and vat_rate is not None and vat_amount is not None:
        expected_vat = quantise(net_amount * vat_rate)
        if quantise(vat_amount) != expected_vat:
            errors.append(
                f"row {row_num}: vat_amount_gbp {vat_amount} does not match net_amount_gbp * vat_rate ({expected_vat})"
            )

    if net_amount is not None and vat_amount is not None and gross_amount is not None:
        expected_gross = quantise(net_amount + vat_amount)
        if quantise(gross_amount) != expected_gross:
            errors.append(
                f"row {row_num}: gross_amount_gbp {gross_amount} does not match net + vat ({expected_gross})"
            )

    unit_basis = row["unit_basis"].strip().lower()
    if minutes is not None and units is not None and unit_basis == "minutes" and quantise(minutes) != quantise(units):
        warnings.append(
            f"row {row_num}: unit_basis is 'minutes' but minutes ({minutes}) and units ({units}) differ"
        )

    status = row["status"].strip().lower()
    if status == "review_required" and row["checked_by"].strip():
        warnings.append(f"row {row_num}: status is review_required but checked_by is populated")

    if row["rate_regime"].strip() and not row["rate_code"].strip():
        warnings.append(f"row {row_num}: rate_regime is set but rate_code is blank")

    return RowKey(
        client_name=row["client_name"].strip().lower(),
        action_date=row["action_date"].strip(),
        source_file=row["source_file"].strip().lower(),
        action_type=row["action_type"].strip().lower(),
        net_amount_gbp=row["net_amount_gbp"].strip(),
    )


def validate_csv(path: Path) -> tuple[list[str], list[str], int]:
    errors: list[str] = []
    warnings: list[str] = []
    duplicate_counter: Counter[RowKey] = Counter()
    row_count = 0

    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None:
            return [f"{path}: missing header row"], warnings, row_count

        missing = [column for column in REQUIRED_COLUMNS if column not in reader.fieldnames]
        extra = [column for column in reader.fieldnames if column not in REQUIRED_COLUMNS]
        if missing:
            errors.append(f"{path}: missing columns: {', '.join(missing)}")
        if extra:
            warnings.append(f"{path}: extra columns present: {', '.join(extra)}")
        if missing:
            return errors, warnings, row_count

        for row_num, row in enumerate(reader, start=2):
            if not any((value or "").strip() for value in row.values()):
                continue
            row_count += 1
            key = validate_row(row, row_num, errors, warnings)
            duplicate_counter[key] += 1

    for key, count in duplicate_counter.items():
        if count > 1:
            warnings.append(
                "possible duplicate rows: "
                f"{key.client_name} | {key.action_date} | {key.source_file} | {key.action_type} | {key.net_amount_gbp} "
                f"appears {count} times"
            )

    return errors, warnings, row_count


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate a billable actions CSV.")
    parser.add_argument("csv_path", help="Path to the billing CSV")
    args = parser.parse_args()

    csv_path = Path(args.csv_path)
    if not csv_path.exists():
        print(f"error: file not found: {csv_path}", file=sys.stderr)
        return 2

    errors, warnings, row_count = validate_csv(csv_path)

    print(f"Validated: {csv_path}")
    print(f"Rows checked: {row_count}")

    if warnings:
        print("Warnings:")
        for warning in warnings:
            print(f"- {warning}")

    if errors:
        print("Errors:")
        for error in errors:
            print(f"- {error}")
        return 1

    print("No validation errors found.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
