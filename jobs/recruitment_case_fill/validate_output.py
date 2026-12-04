#!/usr/bin/env python3
"""Validate recruitment_case_fill output with Pydantic models."""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORKSPACE_ROOT = HERE.parents[1]
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))

from jobs.common.validator_helpers import (
    fail,
    judgment_record_error,
    load_collected_output_file,
    validate_date_retrieval,
)
from jobs.common.output_paths import RECRUITMENT_CASE_OUTPUT_PATH
from schemas.recruitment_case_models import RecruitmentCase


def validate_recruitment_case_output(
    *,
    subcwd,
    expected_company_id,
    expected_recruitment_year,
    fetched_urls=(),
    fetch_log_path=None,
):
    """Validate the collected file and raise ValueError with a repair diagnostic."""
    _, recruitment_case, error = load_collected_output_file(
        model_class=RecruitmentCase,
        collected_output_path=RECRUITMENT_CASE_OUTPUT_PATH,
        subcwd=subcwd,
    )
    if error:
        raise ValueError(error)

    validate_date_retrieval(recruitment_case, fetched_urls=fetched_urls, log_path=fetch_log_path)

    if recruitment_case.publishing_company_id != expected_company_id:
        raise ValueError(
            "publishing_company_id must preserve input value: "
            f"expected {expected_company_id!r}, "
            f"got {recruitment_case.publishing_company_id!r}"
        )

    if recruitment_case.recruitment_year != expected_recruitment_year:
        raise ValueError(
            "recruitment_year must preserve input value: "
            f"expected {expected_recruitment_year!r}, "
            f"got {recruitment_case.recruitment_year!r}"
        )

    # 枠の違いは判定・要約の項目（schemas/common_models.py の JUDGMENT_RECORD_RULE）なので、根拠は1件の record にまとめる。
    # 同じ年度の枠が1つだけのときなど、書けない枠は Missing（0件、note は SourcedMetric が必須にする）なので、1件以下。
    # slot_distinction は既存データに無いため、モデルでは省略可（default=None）にしてあり、新しい出力でだけここで項目を必須にする。
    # 既存データの再調査が済んだら、slot_distinction を必須にして（default を外す）、record 数の検査とあわせて
    # ApplicationSlot の validator へ移し、ここからは外す。
    errors = [
        error
        for index, slot in enumerate(recruitment_case.application_slots)
        if (
            error := judgment_record_error(
                slot.slot_distinction,
                f"application_slots[{index}] (slot_name={slot.slot_name!r}, "
                f"application_year={slot.application_year}).slot_distinction",
                missing_hint=(
                    "Add it as one record whose value is 1-2 sentences on how this slot differs from the "
                    "other slots of the same application_year; if this is the only slot of that year or "
                    'it cannot be confirmed, use {"records": [], "note": "<why>"}.'
                ),
            )
        )
    ]
    if errors:
        raise ValueError("\n".join(errors))


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        return fail("usage: validate_output.py <company_id> <recruitment_year>")

    expected_company_id = argv[1]
    expected_recruitment_year = int(argv[2])

    try:
        validate_recruitment_case_output(
            subcwd=None,
            expected_company_id=expected_company_id,
            expected_recruitment_year=expected_recruitment_year,
        )
    except ValueError as exc:
        return fail(str(exc))

    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
