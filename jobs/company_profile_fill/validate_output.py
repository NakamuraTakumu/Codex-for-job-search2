#!/usr/bin/env python3
"""Validate company_profile_fill output with Pydantic models."""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORKSPACE_ROOT = HERE.parents[1]
if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))

from jobs.common.output_paths import COMPANY_PROFILE_OUTPUT_PATH
from jobs.common.validator_helpers import judgment_record_error, load_collected_output_file
from schemas.company_profile_models import CompanyProfile


def _fail(message: str) -> int:
    print(message, file=sys.stderr)
    return 1


def validate_company_profile_output(
    *,
    subcwd,
    expected_company_id,
    expected_legal_name,
):
    """Validate the collected file and raise ValueError with a repair diagnostic."""
    _, company_profile, error = load_collected_output_file(
        model_class=CompanyProfile,
        collected_output_path=COMPANY_PROFILE_OUTPUT_PATH,
        subcwd=subcwd,
    )
    if error:
        raise ValueError(error)

    if company_profile.company_id != expected_company_id:
        raise ValueError(
            "company_id must preserve input value: "
            f"expected {expected_company_id!r}, got {company_profile.company_id!r}"
        )

    if not company_profile.legal_name.strip():
        raise ValueError("legal_name must be a non-empty string")
    if company_profile.legal_name != expected_legal_name:
        raise ValueError(
            "legal_name must preserve input value: "
            f"expected {expected_legal_name!r}, got {company_profile.legal_name!r}"
        )

    # 判定・要約の項目（schemas/common_models.py の JUDGMENT_RECORD_RULE）は、根拠を1件の record にまとめさせる。
    # - 業種: 確認できなくても T_unclassifiable で1件にできるので、ちょうど1件。
    # - 事業概要: 書けないときは Missing（0件、note は SourcedMetric が必須にする）もあるので、1件以下。
    # business_overview は既存データに無いため、モデルでは省略可（default=None）にしてあり、
    # 新しい出力でだけここで項目を必須にする。
    # 既存データの再調査が済んだら、business_overview を必須にして（default を外す）、
    # record 数の検査とあわせて CompanyProfile の validator へ移し、ここからは外す。
    info = company_profile.basic_information
    errors = [
        error
        for error in (
            judgment_record_error(
                info.industry_classification_codes,
                "basic_information.industry_classification_codes",
                exactly_one=True,
                empty_hint="use T_unclassifiable when the business cannot be confirmed",
            ),
            judgment_record_error(
                info.business_overview,
                "basic_information.business_overview",
                missing_hint=(
                    "Add it as one record whose value is 1-3 sentences on the industry, the company's "
                    "position in it and how it differs from its peers; if that cannot be confirmed "
                    'from public sources, use {"records": [], "note": "<why>"}.'
                ),
            ),
        )
        if error
    ]
    if errors:
        raise ValueError("\n".join(errors))


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        return _fail("usage: validate_output.py <company_id> <legal_name>")

    expected_company_id = argv[1]
    expected_legal_name = argv[2]

    try:
        validate_company_profile_output(
            subcwd=None,
            expected_company_id=expected_company_id,
            expected_legal_name=expected_legal_name,
        )
    except ValueError as exc:
        return _fail(str(exc))

    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
