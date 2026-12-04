#!/usr/bin/env python3
"""調査結果を1つの表にまとめた自己完結型 HTML を生成する。列の説明は schemas/ の description から取る（pydantic が必要）。"""

from __future__ import annotations

import argparse
import base64
import gzip
import json
import os
import re
import calendar
import copy
import subprocess
import sys
from datetime import date, datetime, timezone, timedelta
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

WORKSPACE_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = WORKSPACE_ROOT / "data"
DEFAULT_OUTPUT = WORKSPACE_ROOT / "site" / "index.html"  # 公開用（暗号化）
DEFAULT_PLAIN_OUTPUT = WORKSPACE_ROOT / "tmp" / "viewer" / "index.html"  # ローカル確認用（平文。git 管理外であること）
MISSING = "—"
PASSWORD_ENV = "REPORT_ACCESS_PASSWORD"
ITERATIONS = 200_000  # 既存の暗号化ビューアと互換（PBKDF2-HMAC-SHA256 → AES-256-GCM）

sys.path.insert(0, str(WORKSPACE_ROOT))
from schemas.company_profile_models import BasicInformation, CompanyProfile, IndustryClassificationCode  # noqa: E402
from schemas.recruitment_case_models import ApplicationSlot, RecruitmentCase, ApplicationWindow, SelectionProcess, StartingSalary  # noqa: E402

SELECTION_FLAGS = [
    ("has_entry_sheet_submission", "ES"), ("has_web_test", "Web"),
    ("has_written_exam", "筆記"), ("has_written_assignment", "課題"),
    ("has_group_discussion", "GD"), ("has_group_interview", "集団面接"),
    ("has_interview", "面接"), ("has_case_interview", "ケース"),
    ("has_research_presentation", "研究発表"), ("has_coding_task", "コーディング"),
]
SELECTION_LABELS = [label for _f, label in SELECTION_FLAGS]
# 畳んだ「選考」列に出す、多くの枠にはない選考（表示順・1文字の記号）。ES・Web・筆記・面接は大半の枠にあるので出さない。
RARE_SELECTION = [("GD", "G"), ("集団面接", "集"), ("ケース", "ケ"), ("課題", "課"), ("研究発表", "研"), ("コーディング", "コ")]


def _num(x, scale: float, digits: int) -> str:
    s = f"{x / scale:,.{digits}f}"
    if digits and "." in s:
        s = s.rstrip("0").rstrip(".")
    return s


def fmt_money(v) -> str:
    """円の金額を億円単位の数値だけにする（例: 22,567.7, 2,903, 0.1）。0.05億円未満は「<0.1」。"""
    return "<0.1" if 0 < v < 5e6 else _num(v, 1e8, 1)


def fmt_date(v) -> str:
    """2027-03-31 -> 27/3/31。形式が違えばそのまま返す。"""
    m = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", str(v))
    return f"{m[1][2:]}/{int(m[2])}/{int(m[3])}" if m else str(v)


def fmt_date_range(v) -> str:
    """DateRange(dict) を表示用に。日 -> 26/11/15、上旬/中旬/下旬 -> 26/11上/中/下、月全体 -> 26/11、他は 26/11/5–11/20。"""
    try:
        e, l = date.fromisoformat(v["earliest"]), date.fromisoformat(v["latest"])
    except (TypeError, KeyError, ValueError):
        return str(v)
    ym = f"{e.year % 100}/{e.month}"
    if e == l:
        return f"{ym}/{e.day}"
    if (e.year, e.month) == (l.year, l.month):
        last = calendar.monthrange(e.year, e.month)[1]
        if (e.day, l.day) == (1, last):
            return ym
        part = {(1, 10): "上", (11, 20): "中", (21, last): "下"}.get((e.day, l.day))
        if part:
            return ym + part
    right = f"{l.month}/{l.day}" if l.year == e.year else f"{l.year % 100}/{l.month}/{l.day}"
    return f"{ym}/{e.day}–{right}"


def range_sort_key(v) -> str:
    """DateRange(dict) の並べ替えキー（earliest の ISO 文字列）。"""
    return str(v.get("earliest")) if isinstance(v, dict) else str(v)


def shift_range(v):
    """DateRange(dict) の earliest・latest を各々1年後ろへ（2/29 は翌年に無いので 2/28）。解釈できなければそのまま返す。"""
    try:
        out = {}
        for k in ("earliest", "latest"):
            d = date.fromisoformat(v[k])
            out[k] = (d.replace(year=d.year + 1) if not (d.month, d.day) == (2, 29) else date(d.year + 1, 2, 28)).isoformat()
    except (TypeError, KeyError, ValueError):
        return v
    return {**v, **out}


def shifted(v):
    """前年度の日付を1年後ろにずらした版: [表示文字列, ソートキー]。ずらさない版は fmt_date_range / range_sort_key。"""
    s = shift_range(v)
    return [fmt_date_range(s), range_sort_key(s)]


LEGAL_FORMS = "株式会社|有限会社|合同会社|合資会社|合名会社|[(（]株[)）]|[(（]有[)）]|[(（]合[)）]"
_LEGAL_RE = re.compile(rf"^(?:{LEGAL_FORMS})\s*|\s*(?:{LEGAL_FORMS})$")


def short_name(name: str) -> str:
    """法人格の表記（前置・後置）を除く。除いて空になる場合は元の名前のまま。"""
    return _LEGAL_RE.sub("", name).strip() or name


# 表示用の短い名前。スキーマの enum 値をキーにし、未知の値は生の値で表示する。
REMOTE_LABELS = {"full": "フル", "hybrid": "併用", "limited": "一部", "none": "なし"}
ERUBOSHI_LABELS = {"stage_1": "1段階", "stage_2": "2段階", "stage_3": "3段階", "platinum": "プラチナ"}
# 順序のある列挙値の並び（小さい方から）。並べ替えはこの順位で行い、表示ラベルとは独立。
ORDINAL = {
    "remote_work_policy": ["none", "limited", "hybrid", "full"],
    "eruboshi_certification_tier": ["stage_1", "stage_2", "stage_3", "platinum"],
}


def first_code_key(v):
    """業種コードの一覧は先頭のコードで並べ替える。"""
    return v[0] if isinstance(v, list) and v else v


def ordinal_key(field):
    order = ORDINAL[field]
    return lambda v: order.index(v) if v in order else len(order)


JSIC_NAMES = {  # 日本標準産業分類の大分類（先頭の英字）
    "A": "農林業", "B": "漁業", "C": "鉱業", "D": "建設", "E": "製造", "F": "電気・ガス",
    "G": "情報通信", "H": "運輸・郵便", "I": "卸売・小売", "J": "金融・保険", "K": "不動産",
    "L": "専門サービス", "M": "宿泊・飲食", "N": "生活関連", "O": "教育", "P": "医療・福祉",
    "Q": "複合サービス", "R": "サービス", "S": "公務", "T": "分類不能",
}
INDUSTRY_LABELS = {m.value: JSIC_NAMES[m.name[0]] for m in IndustryClassificationCode}


def enum_fmt(labels, sep=", "):
    return lambda v: sep.join(labels.get(x, str(x)) for x in (v if isinstance(v, list) else [v]))


# 初任給の表示規約（この対応の唯一の説明）。学位ごとに（学/修/博, 基本給, 固定残業代, その他）の4列。
# - 学/修/博の列は monthly_total_yen。null なら base_salary_yen で代用し、
#   「月給額の記載がなく基本給のみ」の title を付ける（並べ替えは数値のまま）。
# - 内訳列は 基本給・固定残業代・その他。その他 = monthly_total − base − (fixed or 0) で、total と base が両方分かるときだけ表示。
# - 〃：学位別の列で、左の（値のある直近の）学位と表示・印・接頭辞・title が同じなら 〃 にする。基本給のみと月給額は同額でも別物。
# - 折りたたみ列（初任給）は選択中の学位（初期値は学士）。最大を選んだ場合は同額なら低い学位で、接頭辞は学位の頭文字。
DEGREES = ["学士", "修士", "博士"]
SALARY_KEYS = {"学士": "starting_salary", "修士": "starting_salary_master", "博士": "starting_salary_doctor"}
SALARY_PARTS = ("基本給", "固定残業代", "その他")

# (field, label, formatter)。単位は列見出し（UNITS）に置き、セルは数値だけにする。
PROFILE_COLUMNS = [
    ("industry_classification_codes", "業種", enum_fmt(INDUSTRY_LABELS, "/")),
    ("average_annual_income_yen", "平均年収", lambda v: _num(v, 1e4, 0)),
    ("average_overtime_hours_per_month", "月残業", lambda v: _num(v, 1, 1)),
    ("annual_holidays_days", "年間休日", lambda v: _num(v, 1, 0)),
    ("paid_leave_usage_days", "有給取得", lambda v: _num(v, 1, 1)),
    ("remote_work_policy", "リモート制度", enum_fmt(REMOTE_LABELS)),
    ("new_graduate_turnover_rate_within_3_years_percent", "3年離職率", lambda v: _num(v, 1, 1)),
    ("average_tenure_years", "平均勤続", lambda v: _num(v, 1, 1)),
    ("average_age_years", "平均年齢", lambda v: _num(v, 1, 1)),
    ("eruboshi_certification_tier", "えるぼし", enum_fmt(ERUBOSHI_LABELS)),
    ("employee_count", "従業員数", lambda v: _num(v, 1, 0)),
    ("capital_yen", "資本金", fmt_money),
    ("research_and_development_expenses_yen", "研究開発費", fmt_money),
    ("established_year", "設立", lambda v: _num(v, 1, 0).replace(",", "")),
]
# 並べ替えの「良い順」の向き。+1 は大きいほど良い、-1 は小さいほど良い。ない列は昇順・降順のまま。
GOOD_DIRECTION = {
    **{c: 1 for c in ("初任給", "平均年収", "年間休日", "有給取得", "リモート制度", "平均勤続", "えるぼし", "研究開発費")},
    **{f"{d}{n}": 1 for d in DEGREES for n in ("初任給", "基本給", "その他")},
    **{c: -1 for c in ("月残業", "3年離職率")},
    **{f"{d}固定残業代": -1 for d in DEGREES},
}
UNITS = {
    "平均年収": "万円", "3年離職率": "%", "平均勤続": "年", "平均年齢": "歳", "月残業": "h",
    "年間休日": "日", "有給取得": "日", "設立": "年", "従業員数": "人", "資本金": "億円", "研究開発費": "億円",
    "初任給": "万円", **{f"{d}{n}": "万円" for d in DEGREES for n in ("初任給", "基本給", "固定残業代", "その他")},
}

# 表の見出しに出す短い名前。正式名（COLUMNS）と単位は見出しのポップアップ・ツールチップに出す。
SHORT = {
    "最初の募集開始": "初開", "最初の締切": "初締",
    **{f"{d}{n}": d[0] + s for d in DEGREES for n, s in (("初任給", "初"), ("基本給", "基"), ("固定残業代", "残"), ("その他", "他"))},
    "平均年収": "年収", "3年離職率": "離職", "平均勤続": "勤続", "平均年齢": "年齢",
    "月残業": "残業", "年間休日": "休日", "有給取得": "有給", "リモート制度": "リモ制", "従業員数": "社員",
    "資本金": "資本", "研究開発費": "研開",
    "業種1位": "1位", "業種2位": "2位", "業種3位": "3位",
    "集団面接": "集団", "研究発表": "研究", "コーディング": "コード",
}

# 業種は畳むと主な事業の1列、開くと1位〜3位の3列（取り出し元は同じ記録）。
INDUSTRY_POS = ["業種1位", "業種2位", "業種3位"]
COLUMNS = (
    ["配属先", "応募枠", "最初の募集開始", "最初の締切", "選考", *SELECTION_LABELS,
     "初任給"]
    + [f"{d}{n}" for d in DEGREES for n in ("初任給", *SALARY_PARTS)]
    + [x for c in PROFILE_COLUMNS for x in (c[1], *(INDUSTRY_POS if c[1] == "業種" else ()))]
    + ["採用元"]  # 行の企業情報ではないので、企業情報の後ろに独立して置く
)
COL_INDEX = {c: i for i, c in enumerate(COLUMNS)}
NUMERIC_COLUMNS = {"初任給"} | {f"{d}{n}" for d in DEGREES for n in ("初任給", *SALARY_PARTS)} | {
    c[1] for c in PROFILE_COLUMNS
    if c[0] not in ("remote_work_policy", "eruboshi_certification_tier",
                    "industry_classification_codes")
}


def fmt_bool(v) -> str:
    return "○" if v else "×"


def cell(text="—", sort=None, marks="", tip="", pre="", shift=None) -> list:
    """[表示文字列, ソートキー(数値/文字列/None), 印, (省略せず見せたい全文), (値の前に小さく出す文字), (前年度の日付を+1年した [表示文字列, ソートキー])]"""
    if shift:
        return [text, sort, marks, tip, pre, shift]
    return [text, sort, marks] + ([tip, pre] if pre else [tip] if tip else [])


MISSING_CELL = cell(MISSING)


def records(metric) -> list[dict]:
    return (metric or {}).get("records") or []


def date_retrieval_label(rec) -> str:
    retrieval = (rec or {}).get("retrieval") or {}
    if retrieval.get("method") == "host_fetch":
        return ("手動取得 " if retrieval.get("origin") == "manual" else "取得 ") + str(retrieval.get("fetched_at") or "")[:10]
    if retrieval.get("method") == "web_tool":
        label = retrieval.get("crawled_label")
        return "検索キャッシュ" + (f" ({label})" if label else "")
    return ""


def date_record_text(rec, fmt=fmt_date_range) -> str:
    provenance = date_retrieval_label(rec)
    text = fmt(rec["value"]) if rec.get("value") is not None else "後日案内"
    return text + (f"（{provenance}）" if provenance else "")


def kind_of(rec) -> str:
    return ((rec or {}).get("source") or {}).get("kind", "unofficial")


KIND_ORDER = ("official", "unofficial", "unknown")  # 候補の優先順（唯一の定義）


def _ordered(tiers):
    """tiers: [(records, tag)] を優先順（公式→非公式→不明、各々で現年→前年）に並べ、値を持つ記録だけ残す。"""
    return [([r for r in recs if kind_of(r) == kind and r.get("value") is not None], tag, kind != "official")
            for kind in KIND_ORDER for recs, tag in tiers]


def top(tiers):
    """tiers: [(records, is_prev)] を優先順に。最初に値を持つ階層の先頭の記録と印を返す（なければ None）。

    各階層は公式→非公式の順に分けて評価されるため、呼び出し側は
    (current, previous) の2要素を渡す。
    """
    for recs, prev, unofficial in _ordered(tiers):
        if not recs:
            continue
        marks = ("前" if prev else "") + ("非" if unofficial else "")
        if any(r["value"] != recs[0]["value"] for r in recs[1:]):
            marks += "+"
        return recs[0], marks
    return None


def pick(tiers, fmt, sortfn=None) -> list:
    t = top(tiers)
    if not t:
        return cell(MISSING)
    first = t[0]["value"]
    return cell(fmt(first), sortfn(first) if sortfn else first, t[1])


def num_fmt(f):
    """数値でない値（enum 値や想定外の型）は f に渡して、型が合わなければ生の値で表示する。"""
    def g(v):
        if isinstance(v, bool):
            return str(v)
        try:
            return f(v)
        except TypeError:
            return str(v)
    return g


def tiers_for(slots, getter):
    """slots: [(slot, is_prev)] 現年→前年。getter(slot) -> records"""
    return [(getter(s), prev) for s, prev in slots]


def date_tier(slots, field):
    """window_date_cell が採用する（種別, slots の添字, 値のリスト, 後日案内のリスト）。値か後日案内を持つ最初の組。なければ None。"""
    for kind in KIND_ORDER:
        for idx, (slot, _prev) in enumerate(slots):
            vals, later = [], []
            for w in (slot.get("application_windows") or {}).get("records") or []:
                if kind_of(w) != kind:
                    continue
                vals += [r["value"] for r in records(w.get(field)) if r.get("value")]
                if evidence := (w.get(field) or {}).get("announced_later"):
                    later.append(evidence)
            if vals or later:
                return kind, idx, vals, later
    return None


def window_date_cell(slots, field) -> list:
    """全応募回の field（応募開始日・締切）のうち最も早い日。"""
    if (tier := date_tier(slots, field)) is None:
        return cell(MISSING)
    kind, idx, vals, _later = tier
    prev = slots[idx][1]
    marks = ("前" if prev else "") + ("非" if kind != "official" else "")
    if vals:
        v = min(vals, key=range_sort_key)
        return cell(fmt_date_range(v), range_sort_key(v), marks, shift=shifted(v) if prev else None)
    return cell("後日案内", None, marks)


def selection_cells(slots) -> list:
    """[畳んだ「選考」セル, *SELECTION_FLAGS 順の各選考セル]。どちらも同じ pick の結果から作る。"""
    flags = {}
    for field, label in SELECTION_FLAGS:
        sp = lambda s, f=field: records(((s.get("selection_process") or {}).get(f)))
        flags[label] = pick(tiers_for(slots, sp), fmt_bool, lambda v: 2 if v else 1)  # あり > なし。不明は並べ替えで常に最後
    shown, marks = [], set()
    for label, glyph in RARE_SELECTION:
        if flags[label][0] == "○":
            shown.append((label, glyph))
            marks |= set(flags[label][2])
    folded = cell(" ".join(g for _l, g in shown), len(shown), "".join(m for m in "前非+" if m in marks),
                  "・".join(l for l, _g in shown))
    return [folded, *flags.values()]


# --- セルの詳細（値の根拠） ---------------------------------------------------
# 候補: [表示値, 年度(0=なし/1=今年度/2=前年度), 区分(公/非/?), URL, 表示対象(1/0), ラベル,
#        +1年の日付またはNone, 名前付きの表示情報（給与の種類・内訳、出典日・取得情報など）]
# 埋め込み時に URL は D.urls、note 本文は D.notes への添字へ置き換える（同文が多いため）。
# セル詳細: [候補のリスト, [[ラベル, note], ...]]。どちらも空なら None。
YEAR_LABELS = {0: "企業情報", 1: "今年度", 2: "前年度"}


def ycode(slot, year) -> int:
    return 1 if slot.get("application_year") == year else 2


def cand(text, y, rec, chosen=0, label="", shift=None, metadata=None) -> list:
    kind = {"official": "公", "unofficial": "非"}.get(((rec or {}).get("source") or {}).get("kind"), "?")
    return [text, y, kind, ((rec or {}).get("source") or {}).get("url") or "", chosen, label,
            shift[0] if shift else None, metadata or {}]


def pack(cands, notes):
    return [cands, notes] if cands or notes else None


def metric_cands(tiers, fmt, label="", metadata=None) -> list:
    """優先順に全候補を並べ、表示対象の先頭の1件に印を付ける。"""
    out = [cand(fmt(r["value"]), y, r, 0, label, metadata=metadata(r["value"]) if metadata else None)
           for recs, y, _u in _ordered(tiers) for r in recs]
    if out:
        out[0][4] = 1
    return out


def metric_notes(pairs, label="") -> list:
    """pairs: [(年度コード, metric)]。note のあるものだけ [ラベル, note] にする。"""
    return [[(label + " " if label else "") + YEAR_LABELS[y], n]
            for y, m in pairs if (n := ((m or {}).get("note") or "").strip())]


def metric_detail(slots, mget, fmt, year):
    metrics = [(ycode(s, year), mget(s)) for s, _ in slots]
    return pack(metric_cands([(records(m), y) for y, m in metrics], fmt), metric_notes(metrics))


# 列を持たない文章の項目（事業概要・枠の違い）。表の列は増やさず、右パネルとポップアップだけに出す。
# 詳細は [候補, note, 表示セル]。候補・note は列のある項目（metric_detail）と同じ形なので、JS は同じ metricBlockData でブロックにできる。
# 事業概要は企業ごと（companies[企業ID]）、枠の違いは枠ごと（行の slot）に置く。
OVERVIEW_FIELD = "business_overview"
DISTINCTION_FIELD = "slot_distinction"


def text_fact(entries) -> list | None:
    """entries: [(metric, 前年度か, 年度コード)] を現年→前年の順に。値も note も無ければ None（項目自体が無いデータ）。

    表示セルは列のある項目と同じ優先順位（top）の先頭の値。Missing（note のみ）なら「—」。
    """
    detail = pack(metric_cands([(records(m), y) for m, _prev, y in entries], str),
                  metric_notes([(y, m) for m, _prev, y in entries]))
    if not detail:
        return None
    t = top([(records(m), prev) for m, prev, _y in entries])
    return [*detail, cell(t[0]["value"], None, t[1]) if t else cell(MISSING)]


def end_meta(w, prev) -> dict:
    """候補が属する募集回の締切の終端日（「締切済みを除外」で、記録の終了を示すため）。締切の日付がない回は空。"""
    f = window_flags(w, prev)
    return {k: f[k] for k in ("end", "end1") if k in f}


def window_date_detail(slots, field, year):
    """全応募回の field を候補にし、window_date_cell が採用した値の先頭に印を付ける。"""
    chosen_cell = window_date_cell(slots, field)
    chosen = chosen_cell[1]
    cands, notes, done = [], [], False
    for kind in KIND_ORDER:
        for slot, _prev in slots:
            y = ycode(slot, year)
            for w in (slot.get("application_windows") or {}).get("records") or []:
                if kind_of(w) != kind:
                    continue
                name = w.get("window_name") or MISSING
                for r in records(w.get(field)):
                    if r.get("value"):
                        hit = int(not done and range_sort_key(r["value"]) == chosen)
                        done = done or bool(hit)
                        cands.append(cand(date_record_text(r), y, {**r, "source": r.get("source") or w.get("source")}, hit, name,
                                     shifted(r["value"]) if y == 2 else None,
                                     {"sourced_date": fmt_date_range(r["value"]), "retrieval": date_retrieval_label(r), **end_meta(w, y == 2)}))
                if later := (w.get(field) or {}).get("announced_later"):
                    hit = int(not done and chosen_cell[0] == "後日案内")
                    done = done or bool(hit)
                    cands.append(cand(date_record_text(later), y, later, hit, name,
                                      metadata={"sourced_date": "後日案内", "retrieval": date_retrieval_label(later), **end_meta(w, y == 2)}))
                notes += metric_notes([(y, w.get(field))], name)
    for slot, _prev in slots:
        notes += metric_notes([(ycode(slot, year), slot.get("application_windows"))], "募集回")
    return pack(cands, notes)


def selection_detail(slots, year):
    cands, notes = [], []
    for field, label in [("process", "工程"), *SELECTION_FLAGS]:
        ms = [(ycode(s, year), (s.get("selection_process") or {}).get(field)) for s, _ in slots]
        fmt = (lambda v: " → ".join(" ／ ".join(st.get("label", "") for st in stage.get("steps") or [])
                                    for stage in v.get("stages") or []) or "工程なし") if field == "process" else fmt_bool
        cands += metric_cands([(records(m), y) for y, m in ms], fmt, label)
        notes += metric_notes(ms, label)
    return pack(cands, notes)


def salary_metric(slot, key) -> dict:
    """学位列の値。月給額がなく基本給だけの記録は基本給で代用する（どちらかは必ずある。表示規約は SALARY_KEYS の注釈）。"""
    m = slot.get(key) or {}
    val = lambda v: v.get("monthly_total_yen") if v.get("monthly_total_yen") is not None else v.get("base_salary_yen")
    return {**m, "records": [{**r, "value": val(r.get("value") or {}), "raw": r.get("value") or {}} for r in records(m)]}


BASE_ONLY_TIP = "月給額の記載がなく基本給のみ"


def salary_fmt(v) -> str:
    return f"{v / 1e4:.1f}"


def salary_parts(v) -> dict:
    """内訳の額（円）。その他 = 月給額 − 基本給 − 固定残業代（月給額と基本給が両方あるときだけ。固定残業代の記載なしは 0 円）。"""
    total, base, fixed = v.get("monthly_total_yen"), v.get("base_salary_yen"), v.get("fixed_overtime_yen")
    other = total - base - (fixed or 0) if total is not None and base is not None else None
    return {"基本給": base, "固定残業代": fixed, "その他": other}


def salary_part_text(v, name) -> str:
    """内訳列のセル・候補の表示。固定残業代は時間数があれば「4.1万円/20時間」。額がなければ —。"""
    x = salary_parts(v)[name]
    if x is None:
        return MISSING
    hours = v.get("fixed_overtime_hours")
    return salary_fmt(x) + ("万円/" + f"{hours:g}時間" if name == "固定残業代" and hours is not None else "")


def salary_cells(slots, key) -> list:
    """1学位分の [月給額, 基本給, 固定残業代, その他] のセル。すべて同じ記録（優先順位の先頭）から作る。"""
    t = top(tiers_for(slots, lambda s: records(salary_metric(s, key))))
    if not t:
        return [cell(MISSING) for _ in range(4)]
    (rec, marks), v = t, t[0]["raw"]
    if v.get("monthly_total_yen") is None:
        out = [cell(salary_fmt(rec["value"]), rec["value"], marks, BASE_ONLY_TIP)]
    else:
        out = [cell(salary_fmt(rec["value"]), rec["value"], marks)]
    for name in SALARY_PARTS:
        x = salary_parts(v)[name]
        full = salary_part_text(v, name)
        out.append(cell(MISSING) if x is None else cell(salary_fmt(x), x, marks, full if full != salary_fmt(x) else ""))
    return out


def max_salary_cell(degree_cells) -> list:
    """学位別の月給額セルのうち最大のもの（規約は SALARY_KEYS の注釈）。印・ソートキー・title はそのセルのもの。"""
    best = None
    for i, c in enumerate(degree_cells):
        if c[1] is not None and (best is None or c[1] > degree_cells[best][1]):
            best = i
    if best is None:
        return cell(MISSING), None
    c = degree_cells[best]
    return cell(c[0], c[1], c[2], c[3] if len(c) > 3 else "", DEGREES[best][0]), best


def salary_text(v) -> str:
    """候補ポップアップ用。セルに出す額に、基本給・固定残業代の内訳があれば添える（基本給だけなら基本給と明示）。"""
    total, base = v.get("monthly_total_yen"), v.get("base_salary_yen")
    if total is None:
        return f"基本給 {salary_fmt(base)}万円"
    parts = []
    if base is not None:
        parts.append(f"基本給 {salary_fmt(base)}万円")
    if v.get("fixed_overtime_yen") is not None:
        hours = v.get("fixed_overtime_hours")
        parts.append(f"固定残業代 {salary_fmt(v['fixed_overtime_yen'])}万円" + (f"/{hours:g}時間" if hours is not None else ""))
    elif v.get("fixed_overtime_hours") is not None:
        parts.append(f"固定残業 {v['fixed_overtime_hours']:g}時間")
    return f"{salary_fmt(total)}万円" + (f"（{'・'.join(parts)}）" if parts else "")


def range_end(v) -> str | None:
    """DateRange(dict) の終端日（latest。なければ earliest）。ISO 形式（YYYY-MM-DD）でなければ None。"""
    end = (v.get("latest") or v.get("earliest")) if isinstance(v, dict) else None
    return end if isinstance(end, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", end) else None


def window_flags(w, prev) -> dict:
    """募集回1件ぶんの、「締切済みを除外」用の情報。

    end: 締切の終端日（締切の記録が複数なら最も遅い終端）。日付がない（未記載・未定・後日案内）回は付けない＝除外の対象にしない。
    end1: 前年度の回を +1 年ずらした終端日（prev のときだけ）。
    oc / dc: この回の開始日・締切のセル候補（window_date_cell と同じ表記）。日付なら [表示, ソートキー, +1年の [表示, キー]（prev のときだけ）]、後日案内なら ["後日案内", None]、なければ付けない。
    """
    def values(m):
        return [r["value"] for r in records(m) if r.get("value")]

    def candidate(m):
        vs = values(m)
        if vs:
            v = min(vs, key=range_sort_key)
            return [fmt_date_range(v), range_sort_key(v)] + ([shifted(v)] if prev else [None])
        return ["後日案内", None] if (m or {}).get("announced_later") else None

    out = {}
    deadline = w.get("application_deadline_date")
    if ends := [e for e in map(range_end, values(deadline)) if e]:
        out["end"] = max(ends)
        if prev:
            out["end1"] = max(e for e in map(range_end, map(shift_range, values(deadline))) if e)
    for key, field in (("oc", "application_open_date"), ("dc", "application_deadline_date")):
        if (c := candidate(w.get(field))) is not None:
            out[key] = c
    return out


def detail(title, slots) -> dict:
    """右パネル用の詳細（選考工程と募集回）。"""
    proc = pick(tiers_for(slots, lambda s: records((s.get("selection_process") or {}).get("process"))),
                lambda v: v)
    process = None
    if proc[0] != MISSING:
        process = {"marks": proc[2], "stages": [
            [st.get("label", "") for st in (stage.get("steps") or [])]
            for stage in (proc[0].get("stages") or [])]}
    process_notes = []
    for slot, prev in slots:
        metric = (slot.get("selection_process") or {}).get("process")
        ns = metric_notes([(2 if prev else 1, metric)], "選考補足")
        if ns:
            chosen = top([(records(metric), prev)])
            # note 自体には source がない。工程の印を使い、Missing なら年度の印だけにする。
            marks = chosen[1] if chosen else ("前" if prev else "")
            process_notes += [n + [marks] for n in ns]
    # 募集回は、表の「最初の募集開始・最初の締切」と同じ組（種別・年度）から。日付（か後日案内）を持つ回がある最初の組を優先し、
    # どの組にも日付がなければ、回を持つ最初の組（日付のない回だけの枠）を出す。
    def window_tiers():
        for kind in KIND_ORDER:
            for idx, (slot, prev) in enumerate(slots):
                ws = [w for w in (slot.get("application_windows") or {}).get("records") or [] if kind_of(w) == kind]
                if ws:
                    yield kind, idx, prev, ws

    def has_dates(w):
        return any(any(r.get("value") for r in records(w.get(f))) or (w.get(f) or {}).get("announced_later")
                   for f in ("application_open_date", "application_deadline_date"))

    tiers = list(window_tiers())
    pick_tier = next((x for x in tiers if any(has_dates(w) for w in x[3])), tiers[0] if tiers else None)
    windows, wmarks = [], ""
    if pick_tier:
        kind, idx, prev, ws = pick_tier
        wmarks = ("前" if prev else "") + ("非" if kind != "official" else "")
        for w in ws:
            j = lambda m, f=fmt_date_range: ("・".join(dict.fromkeys(date_record_text(r, f) for r in records(m) if r.get("value")))
                                            or (date_record_text(m["announced_later"]) if (m or {}).get("announced_later") else MISSING))
            win = {"name": w.get("window_name") or MISSING,
                   "open": j(w.get("application_open_date")),
                   "deadline": j(w.get("application_deadline_date"))}
            if prev:  # 前年度の枠の日付: 「前年度の日程を+1年」用に、ずらした表示文字列も持つ
                sh = lambda v: shifted(v)[0]
                win["open1"], win["deadline1"] = j(w.get("application_open_date"), sh), j(w.get("application_deadline_date"), sh)
            win.update(window_flags(w, prev))
            windows.append(win)
    # 表のセルが、右パネルの回とは別の組から採用されているとき（開始日は今年度、締切は前年度など）は、そのセルの組の回を添える。
    # 「締切済みを除外」はこの組の回でセルを選び直す（セルとの食い違いを作らない）。
    wfb = {}
    for key, field in (("oc", "application_open_date"), ("dc", "application_deadline_date")):
        tier = date_tier(slots, field)
        if tier and pick_tier and (tier[0], tier[1]) != pick_tier[:2]:
            fb_prev = slots[tier[1]][1]
            fb_ws = [w for w in (slots[tier[1]][0].get("application_windows") or {}).get("records") or [] if kind_of(w) == tier[0]]
            wfb[key] = {"m": ("前" if fb_prev else "") + ("非" if tier[0] != "official" else ""),
                        "ws": [window_flags(w, fb_prev) for w in fb_ws]}
    return {"title": title, "process": process, "process_notes": process_notes,
            "windows": windows, "wmarks": wmarks, **({"wfb": wfb} if wfb else {})}


INDUSTRY_FIELD = "industry_classification_codes"


# 略称が公式名と離れている大分類は、ツールチップに公式名を添える。
JSIC_FULL = {"専門サービス": "学術研究，専門・技術サービス業"}


def industry_cells(recs) -> list:
    """業種の4セル: 畳んだ列（先頭＝主な事業。全件はツールチップ）と 1位〜3位。印はどれも同じ記録のもの。"""
    t = top([(recs, False)])
    if not t:
        return [cell(MISSING)] * (1 + len(INDUSTRY_POS))
    v, marks = t[0]["value"], t[1]
    codes = v if isinstance(v, list) else [v]
    name = lambda c: INDUSTRY_LABELS.get(c, str(c))
    full = lambda c: name(c) + (f"（{JSIC_FULL[name(c)]}）" if name(c) in JSIC_FULL else "")
    tip = "/".join(full(c) for c in codes)
    first = cell(name(codes[0]), codes[0], marks, tip=tip if tip != name(codes[0]) else "")
    return [first] + [cell(name(codes[n]), codes[n], marks, tip=full(codes[n]) if full(codes[n]) != name(codes[n]) else "")
                      if n < len(codes) else cell(MISSING) for n in range(len(INDUSTRY_POS))]


def profile_cells(profile) -> list:
    out = []
    info = (profile or {}).get("basic_information") or {}
    for field, _label, fmt in PROFILE_COLUMNS:
        if profile is None:
            out.extend([cell(MISSING)] * (1 + (len(INDUSTRY_POS) if field == INDUSTRY_FIELD else 0)))
            continue
        if field == INDUSTRY_FIELD:
            out.extend(industry_cells(records(info.get(field))))
            continue
        f = fmt or fmt_bool
        out.append(pick([(records(info.get(field)), False)], num_fmt(f),
                        ordinal_key(field) if field in ORDINAL
                        else first_code_key if field == "industry_classification_codes" else None))
    return out


def profile_details(profile) -> dict:
    """企業情報の列番号 -> セル詳細。列の位置は COLUMNS 上のもの。列を持たない事業概要は項目名をキーにする。"""
    info = (profile or {}).get("basic_information") or {}
    out = {}
    for field, label, fmt in PROFILE_COLUMNS:
        m = info.get(field)
        d = pack(metric_cands([(records(m), 0)], num_fmt(fmt)), metric_notes([(0, m)]))
        if d:
            out[COL_INDEX[label]] = d
            if field == INDUSTRY_FIELD:
                out.update({COL_INDEX[c]: copy.deepcopy(d) for c in INDUSTRY_POS})  # 別列と同じ object を持たせない（build_html が各セル詳細を1度ずつ添字化するため）
    if overview := text_fact([(info.get(OVERVIEW_FIELD), False, 0)]):
        out[OVERVIEW_FIELD] = overview
    return out


def company_name(profiles, cid) -> str:
    return (profiles.get(cid) or {}).get("legal_name") or cid


def name_cell(full: str) -> list:
    short = short_name(full)
    return cell(short, short, "", full)


def slot_info(profiles, case, base, name, prev_only, cid, year, distinction=None) -> dict:
    """応募枠セルのポップアップ・右パネル用。この行の配属先（正式名）と、同じ枠の他の配属先、枠レベルの出典・注記、枠の違い。

    枠の違いは枠名と同じ「枠ごとの情報」。行をまとめる（merge_identical_rows）ときは比べず、まとめた行でも枠ごとに残す。
    """
    ids = ((base.get("assignment_companies") or {}).get("company_ids")) or []
    inv = case.get("application_slot_inventory") or {}
    info = {
        "name": name, "year": base.get("application_year"), "prev": prev_only, "ry": year,
        "assign": company_name(profiles, cid) if cid else None,
        "others": [company_name(profiles, i) for i in ids if i != cid],
        "src": [[r.get("application_year"), (r.get("source") or {}).get("url") or "",
                 {"source_kind": (r.get("source") or {}).get("kind") or "unknown"}]
                for r in inv.get("records") or [] if r.get("slot_name") == name],
        "note": (inv.get("note") or "").strip(),
    }
    if distinction:
        info[DISTINCTION_FIELD] = copy.deepcopy(distinction)  # 行ごとに別の object（build_html が各詳細を1度ずつ添字化するため）
    return info


def load_slot_short_names() -> dict[str, dict[str, str]]:
    """data/slot_short_names.json（{ファイル名の幹: {正式な枠名: 短い名前}}）。表示用の設定で、調査データではない。"""
    path = DATA_DIR / "slot_short_names.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


class ViewerRows(list):
    """既定の行に、ビルド時に計算した表示区分別の結果を添える。"""


def official_records(value, inherited="unofficial"):
    """非公式・不明の記録を入力から除く。日付など出典省略の子記録は親の区分を継ぐ。"""
    if isinstance(value, list):
        return [official_records(v, inherited) for v in value]
    if not isinstance(value, dict):
        return value
    kind = kind_of(value) if "source" in value else inherited
    return {k: [official_records(r, kind) for r in v
                if (kind_of(r) if "source" in r else kind) == "official"]
            if k == "records" and isinstance(v, list)
            else (None if k == "announced_later" and v and
                  (kind_of(v) if "source" in v else kind) != "official"
                  else official_records(v, kind))
            for k, v in value.items()}


def build_rows(profiles: dict[str, dict], cases: list[dict]):
    """優先順位の判定は既存のセル生成に任せ、表示区分の4通りを作る。"""
    rows, groups, companies = _build_rows(profiles, cases)
    rows = ViewerRows(rows)
    rows.variants = {}
    for previous, unofficial in ((False, False), (False, True), (True, False)):
        ps, cs = (profiles, cases) if unofficial else (official_records(profiles), official_records(cases))
        rows.variants[f"{int(previous)}{int(unofficial)}"] = _build_rows(ps, cs, previous)
    return merge_identical_rows(rows, groups, companies)


# 名前の列（応募枠・採用元・配属先）の連結名の規則。統合行は name_list_cell、会社行は JS の nameList が、payload の name_list を通して同じ値を使う。
# 単位 {unit} だけが列ごとに違う（枠・社）。
NAME_LIST = {"sep": "／", "limit": 3, "more": "{first} ほか{n}{unit}"}


def name_list_cell(items, unit, sort, marks="") -> list:
    """名前を連結したセル。items: [(表示名, 正式名)]。3つまで「／」でつなぎ、4つ以上は「先頭 ほかN<unit>」。ツールチップは全部の名前。"""
    shorts = [s for s, _ in items]
    label = (NAME_LIST["sep"].join(shorts) if len(shorts) <= NAME_LIST["limit"]
             else NAME_LIST["more"].format(first=shorts[0], n=len(shorts) - 1, unit=unit))
    tip = "\n".join(f if s == f else f"{s}（{f}）" for s, f in items)
    return cell(label, sort, marks, tip)


def merge_identical_rows(rows, groups, companies):
    """全表示区分で、応募枠以外のセル・根拠・右パネルが同じ行だけをビルド時に統合する。

    group の添字自体は枠ごとに異なるので、参照先の内容で比較する。年度は根拠の対象年度や
    前年度オフの意味を決めるため、同じ配属先・募集年度の中だけで比較する。
    """
    datasets = [(rows, groups, companies), *getattr(rows, "variants", {}).values()]
    slot_col = COL_INDEX["応募枠"]

    def signature(rs, gs, cs, index):
        r = rs[index]
        d = r[-1]
        gd, cd = gs[d["g"]], cs.get(d["p"], {})
        cells = [[c, gd.get(str(i)) or cd.get(str(i))]
                 for i, c in enumerate(r[:-1]) if i != slot_col]
        panel = {k: v for k, v in d.items() if k not in ("g", "slot", "title")}
        return [d["p"], d["slot"]["ry"], d["title"][:1], cells, panel]

    buckets = {}
    for i in range(len(rows)):
        key = json.dumps([signature(*dataset, i) for dataset in datasets],
                         ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        buckets.setdefault(key, []).append(i)
    members = list(buckets.values())  # 最初のメンバーの位置・枠の元の順序を保つ
    group_ids = list(dict.fromkeys(rows[ids[0]][-1]["g"] for ids in members))
    group_index = {g: i for i, g in enumerate(group_ids)}

    def merge(dataset, previous=True):
        rs, gs, cs = dataset
        merged = ViewerRows()
        for ids in members:
            r = copy.deepcopy(rs[ids[0]])
            d = r[-1]
            d["g"] = group_index[d["g"]]
            if len(ids) > 1:
                # 元の枠セルも保存する。正式名・短名・印・ソートキーをすべて復元できる。
                d["slots"] = [{**copy.deepcopy(rs[i][-1]["slot"]), "cell": copy.deepcopy(rs[i][slot_col])}
                              for i in ids]
                visible = [s for s in d["slots"] if previous or not s["prev"]] or d["slots"]
                r[slot_col] = name_list_cell([(s["cell"][0], s["name"]) for s in visible], "枠", r[slot_col][1],
                                             "前" if all(s["prev"] for s in visible) else "")
                d["title"] = [d["title"][0], *[s["name"] for s in visible]]
            merged.append(r)
        return merged, [gs[g] for g in group_ids], cs

    merged, groups, companies = merge(datasets[0])
    merged.variants = {mode: merge(dataset, previous=mode[0] == "1")
                       for mode, dataset in getattr(rows, "variants", {}).items()}
    return merged, groups, companies


def _build_rows(profiles: dict[str, dict], cases: list[dict], previous=True):
    """(行, 応募枠グループごとのセル詳細, 企業ごとのセル詳細) を返す。行は詳細への添字/IDだけを持つ。"""
    rows, groups, companies = [], [], {}
    slot_shorts = load_slot_short_names()
    for case in cases:
        year = case.get("recruitment_year")
        pub = case.get("publishing_company_id")
        shorts = slot_shorts.get(f"{pub}_{year}", {})
        by_name: dict[str, dict] = {}
        for slot in case.get("application_slots") or []:
            ay = slot.get("application_year")
            if ay not in (year, year - 1):
                continue
            by_name.setdefault(slot["slot_name"], {})["cur" if ay == year else "prev"] = slot
        for name, g in by_name.items():
            prev_only = "cur" not in g
            # 前年度のみの枠も、値のセルごとに「前」を付ける（応募枠名の「前」だけでは横に読んだとき気づきにくい）。
            slots = [(g[k], k == "prev") for k in ("cur", "prev") if k in g and (previous or k == "cur")]
            base = g.get("cur") or g["prev"]
            ids = ((base.get("assignment_companies") or {}).get("company_ids")) or []
            targets = ids or [None]
            pub_name = company_name(profiles, pub)
            short = shorts.get(name, name)
            pub_cell = name_cell(pub_name)
            common = [cell(short, short, "前" if prev_only else "", name if short != name else "")]
            tail = [
                window_date_cell(slots, "application_open_date"), window_date_cell(slots, "application_deadline_date"),
                *selection_cells(slots),
            ]
            ds = {COL_INDEX["最初の募集開始"]: window_date_detail(slots, "application_open_date", year),
                  COL_INDEX["最初の締切"]: window_date_detail(slots, "application_deadline_date", year),
                  COL_INDEX["選考"]: selection_detail(slots, year)}
            per_degree = []
            for deg in DEGREES:
                key = SALARY_KEYS[deg]
                per_degree.append(salary_cells(slots, key))
                # 内訳列も月給額と同じ根拠記録を持ち、種類・学位・内訳の情報を失わない。
                ms = [(ycode(s, year), salary_metric(s, key)) for s, _ in slots]
                for n, part in enumerate(("初任給", *SALARY_PARTS)):
                    fmt = salary_text if n == 0 else (lambda v, nm=part: salary_part_text(v, nm))
                    ds[COL_INDEX[deg + part]] = pack(metric_cands(
                        [([{**r, "value": r["raw"]} for r in records(m)], y) for y, m in ms], fmt,
                        metadata=lambda v, degree=deg: {
                            "degree": degree,
                            "salary_kind": "monthly_total" if v.get("monthly_total_yen") is not None else "base_only",
                            **{k: v.get(k) for k in ("monthly_total_yen", "base_salary_yen", "fixed_overtime_yen", "fixed_overtime_hours")},
                        }),
                        metric_notes([(ycode(s, year), s.get(key)) for s, _ in slots]))
            best_cell, best = max_salary_cell([c[0] for c in per_degree])
            tail.append(best_cell)
            if best is not None:
                ds[COL_INDEX["初任給"]] = copy.deepcopy(ds[COL_INDEX[DEGREES[best] + "初任給"]])  # 同じ object を共有しない（build_html が各セル詳細を1度ずつ添字化するため）
            tail += [c for cells in per_degree for c in cells]
            distinction = text_fact([(s.get(DISTINCTION_FIELD), prev, ycode(s, year)) for s, prev in slots])
            gid = len(groups)
            groups.append({str(k): v for k, v in ds.items() if v})
            for cid in targets:
                pid = pub if cid is None else cid
                prof = profiles.get(pid)
                assign_name = company_name(profiles, pid)
                if pid not in companies:
                    companies[pid] = {str(k): v for k, v in profile_details(prof).items()}
                d = detail([assign_name, name], slots)
                if pid != pub:
                    d["pub"] = pub_name
                d["g"], d["p"] = gid, pid
                d["slot"] = slot_info(profiles, case, base, name, prev_only, cid, year, distinction)
                if not previous:
                    d["slot"]["src"] = [s for s in d["slot"]["src"] if s[0] == year]
                rows.append([name_cell(assign_name), *common] + tail + profile_cells(prof) + [pub_cell, d])
    return rows, groups, {k: v for k, v in companies.items() if v}


def column_descriptions() -> dict[str, dict]:
    """列名 -> {"short": 読み手向けの短い説明, "definition": 調査での定義の段落}。

    定義の正本は schemas/ の description（調査エージェント向けの記録規則）で、そのまま折りたたんで添える。
    short は表の読み方だけを書き、定義を言い換えて重複させない。
    """
    slot, win, part = ApplicationSlot.model_fields, ApplicationWindow.model_fields, StartingSalary.model_fields
    sel = SelectionProcess.model_fields
    short = {
        "配属先": "入社後に配属される企業。右側はこの企業の情報。値・根拠が同じ枠は1行にまとめ、▸（枠数つき）のボタンで展開、▾ で収納。",
        "採用元": "募集を出している企業（応募窓口）。",
        "応募枠": "応募のコース・職種。同じ値・根拠の枠は連結（4枠以上は「ほかN枠」）。クリックで全枠名・配属先・出典を表示。",
        "最初の募集開始": "全募集回のうち最も早い応募開始日。",
        "最初の締切": "全募集回のうち最も早い締切日。",
        "初任給": "見出しで選んだ学位の月給（初期値は学士）。最大は学位別の最高額で左に学位。▸ で学位別に展開。",
        "選考": "多くの枠にはない選考のうち、あるもの。G=GD 集=集団面接 ケ=ケース 課=課題 研=研究発表 コ=コーディング。▸ で全10種。",
        "業種": "主な事業（売上最大）の業種。▸ で売上の大きい順に最大3つを列に展開。",
        **{p: f"売上が{n}番目に大きい事業の業種（なければ —）。" for n, p in zip("一二三", INDUSTRY_POS)},
        "平均年収": "従業員の平均年収。",
        "月残業": "従業員の月平均残業時間。",
        "年間休日": "年間休日の日数。",
        "有給取得": "有給休暇の年間平均取得日数。",
        "リモート制度": "会社のリモート勤務制度（なし < 一部 < 併用 < フル）。",
        "3年離職率": "新卒入社者が3年以内に辞めた割合。",
        "平均勤続": "従業員の平均勤続年数。",
        "平均年齢": "従業員の平均年齢。",
        "えるぼし": "女性活躍推進の国の認定。1〜3段階と、最上位のプラチナ。",
        "従業員数": "従業員数（原則その会社単体）。",
        "資本金": "資本金。",
        "研究開発費": "年間の研究開発費。",
        "設立": "設立年。",
    }
    definition = {label: [BasicInformation.model_fields[field].description] for field, label, _ in PROFILE_COLUMNS}
    for p in INDUSTRY_POS:
        definition[p] = definition["業種"]
    definition.update({
        "配属先": [],
        "採用元": [],
        "応募枠": [RecruitmentCase.model_fields["application_slot_inventory"].description],
        "最初の募集開始": [win["application_open_date"].description],
        "最初の締切": [win["application_deadline_date"].description],
        "初任給": [],
        "選考": [f"{label}：{sel[f].description}" for f, label in SELECTION_FLAGS],
    })
    web = {"ES": "ES提出", "Web": "Webテスト", "筆記": "筆記試験", "課題": "課題提出", "GD": "GD", "集団面接": "集団面接",
           "面接": "面接", "ケース": "ケース面接", "研究発表": "研究発表", "コーディング": "コーディング試験"}
    for field, label in SELECTION_FLAGS:
        short[label] = f"{web[label]}があるか（○あり ×なし —不明）。"
        definition[label] = [sel[field].description]
    for deg, key in SALARY_KEYS.items():
        short[deg + "初任給"] = f"{deg}の月給額（固定残業代・固定手当を含む総額）。月給額がなければ基本給で代用。▸ で内訳。"
        short[deg + "基本給"] = f"{deg}の基本給（sourceが基本給として明示する月額）。"
        short[deg + "固定残業代"] = f"{deg}の月給額に含まれる固定残業代（みなし残業代）。セルをクリックすると対応する時間も表示。"
        short[deg + "その他"] = f"{deg}の月給額 − 基本給 − 固定残業代（調整手当などの固定手当）。月給額と基本給が両方分かるときだけ表示。"
        definition[deg + "初任給"] = [slot[key].description]
        definition[deg + "基本給"] = [part["base_salary_yen"].description]
        definition[deg + "固定残業代"] = [part["fixed_overtime_yen"].description]
        definition[deg + "その他"] = []
    return {c: {"short": short[c], "definition": definition[c]} for c in short}


def item_descriptions() -> dict[str, dict]:
    """列を持たない項目（右パネルとポップアップだけに出す）の {項目名: {"label", "short", "definition"}}。定義の正本は schemas/ の description。"""
    return {
        OVERVIEW_FIELD: {
            "label": "事業概要",
            "short": "対象企業の業界、その業界での立ち位置、同業他社との違い（1〜3文）。",
            "definition": [BasicInformation.model_fields[OVERVIEW_FIELD].description],
        },
        DISTINCTION_FIELD: {
            "label": "枠の違い",
            "short": "同じ年度のほかの応募枠と比べた、この応募枠の違い（1〜2文）。同じ年度の枠が1つだけなら —。",
            "definition": [ApplicationSlot.model_fields[DISTINCTION_FIELD].description],
        },
    }


def load_dir(path: Path, model_class) -> tuple[list[dict], list[Path]]:
    """path 内の JSON を読み、現行 schema を満たすものだけ返す。(読めたもの, 読み飛ばしたファイル)"""
    loaded, skipped = [], []
    for f in sorted(path.glob("*.json")):
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
            model_class.model_validate(data)
        except (ValueError, OSError):
            skipped.append(f)
            continue
        loaded.append(data)
    return loaded, skipped


def fold_role(col) -> list:
    """折りたたみ上の役割 [種別, 学位の番号]。種別: ""=常に表示 / max=初任給(畳んだとき) / deg=学位別の月給額 / sub=内訳。"""
    if col == "初任給":
        return ["max", -1]
    for k, deg in enumerate(DEGREES):
        if col == deg + "初任給":
            return ["deg", k]
        if col in (deg + n for n in SALARY_PARTS):
            return ["sub", k]
    if col == "業種":
        return ["imax", -1]
    if col in INDUSTRY_POS:
        return ["isub", -1]
    if col == "選考":
        return ["smax", -1]
    if col in SELECTION_LABELS:
        return ["ssub", -1]
    return ["", -1]


def header_path(col) -> list:
    """多段見出しでの祖先グループ（上位から）。学位別の列は内訳を開いたとき JS が学位のグループを足す。"""
    if col in ("配属先", "応募枠"):
        return ["募集"]
    if col in ("最初の募集開始", "最初の締切"):
        return ["日程"]
    if col in SELECTION_LABELS:
        return ["選考"]
    role, k = fold_role(col)
    if role == "deg":
        return ["初任給"]
    if role == "sub":
        return ["初任給", DEGREES[k]]
    if col in INDUSTRY_POS:
        return ["企業情報", "業種"]
    if col in {c[1] for c in PROFILE_COLUMNS}:
        return ["企業情報"]
    return []


def encrypt_payload(plaintext: bytes, password: str) -> dict:
    """UTF-8 JSON を gzip 圧縮し、PBKDF2-HMAC-SHA256 → AES-256-GCM で暗号化する。"""
    if not password:
        raise ValueError(f"{PASSWORD_ENV} is required.")
    salt, iv = os.urandom(16), os.urandom(12)
    key = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=ITERATIONS).derive(password.encode("utf-8"))
    ct = AESGCM(key).encrypt(iv, gzip.compress(plaintext, compresslevel=9, mtime=0), None)
    b64 = lambda b: base64.b64encode(b).decode("ascii")
    return {"v": 2, "zip": "gzip", "alg": "AES-256-GCM", "kdf": "PBKDF2", "hash": "SHA-256",
            "iterations": ITERATIONS, "salt": b64(salt), "iv": b64(iv), "ct": b64(ct)}


_NUM = re.compile(r"-?\d[\d,]*(?:\.\d+)?")


def _decimals(text) -> int:
    m = _NUM.fullmatch(str(text))
    return len(m[0].partition(".")[2].rstrip("0")) if m else 0


def _pad(text, digits: int) -> str:
    """数値だけの文字列、または「…万円」の数値の末尾のゼロを落とし、小数 digits 桁までゼロ埋めする。"""
    def one(m):
        head, _, frac = m[0].partition(".")
        frac = frac.rstrip("0").ljust(digits, "0")
        return head + "." + frac if frac else head
    t = str(text)
    return one(_NUM.fullmatch(t)) if _NUM.fullmatch(t) else re.sub(r"-?\d[\d,]*(?:\.\d+)?(?=万円)", one, t)


def unify_decimals(rows, groups, companies) -> None:
    """数値列ごとに、表示される小数の桁数の最大に全セル・候補・ツールチップをそろえる（整数だけの列は小数なし）。
    ソートキーは変えない。基準は表のセル（候補の値は丸めの上限が同じなので、足りない桁をゼロ埋めするだけ）。"""
    for i, name in enumerate(COLUMNS):
        if name not in NUMERIC_COLUMNS:
            continue
        digits = max((_decimals(r[i][0]) for r in rows), default=0)
        for r in rows:
            c = r[i]
            c[0] = _pad(c[0], digits)
            if len(c) > 3 and c[3]:
                c[3] = _pad(c[3], digits)
        for store in (*groups, *companies.values()):
            cd = store.get(str(i)) or store.get(i)
            for cand in (cd[0] if cd else []):
                cand[0] = _pad(cand[0], digits)


def build_html(rows: list[list], groups: list[dict], companies: dict[str, dict], skipped: int = 0,
               password: str | None = None) -> str:
    """password が None または空なら平文、非空なら暗号化した閲覧ページを返す。環境変数は読まない。

    引数は変更しない（以下の桁揃え・添字化は複製に対して行う）。main は同じ入力で平文版と暗号化版を続けて作る。
    """
    rows, groups, companies = copy.deepcopy((rows, groups, companies))
    variants = getattr(rows, "variants", {})
    urls: dict[str, int] = {}
    notes: dict[str, int] = {}
    def index_detail(cd):  # [候補, note, ...] の URL と note 本文を添字へ
        for c in cd[0]:
            c[3] = urls.setdefault(c[3], len(urls)) if c[3] else -1
        for n in cd[1]:
            n[1] = notes.setdefault(n[1], len(notes))

    for rs, gs, cs in [(rows, groups, companies), *variants.values()]:
        unify_decimals(rs, gs, cs)
        for store in [*gs, *cs.values()]:
            for cd in store.values():
                index_detail(cd)
        for row in rs:
            for n in row[-1].get("process_notes", []):
                n[1] = notes.setdefault(n[1], len(notes))
            for s in (row[-1].get("slot") or {}, *row[-1].get("slots", [])):  # 枠の違いは枠ごと（統合行は枠の数だけ）
                if DISTINCTION_FIELD in s:
                    index_detail(s[DISTINCTION_FIELD])
    # 共通の URL・note を添字化してから、既定（両方オン）との差分だけを持たせる。
    def store_diff(base, other):
        return {k: other.get(k) for k in base.keys() | other.keys() if base.get(k) != other.get(k)}

    changes = {}
    for mode, (rs, gs, cs) in variants.items():
        changes[mode] = {
            "rows": {str(i): {str(j): c for j, c in enumerate(r) if c != rows[i][j]}
                     for i, r in enumerate(rs) if r != rows[i]},
            "groups": {str(i): store_diff(groups[i], g) for i, g in enumerate(gs) if g != groups[i]},
            "companies": {k: store_diff(companies.get(k, {}), cs.get(k, {}))
                          for k in companies.keys() | cs.keys() if companies.get(k) != cs.get(k)},
        }
    jst = timezone(timedelta(hours=9))
    desc = column_descriptions()
    payload = {
        "urls": list(urls), "notes": list(notes),
        "columns": COLUMNS, "headers": [SHORT.get(c, c) for c in COLUMNS],
        "full": [f"{c}（{UNITS[c]}）" if c in UNITS else c for c in COLUMNS],
        "desc": [desc[c] for c in COLUMNS], "items": item_descriptions(), "numeric": sorted(NUMERIC_COLUMNS),
        "rows": rows,
        "fold": [fold_role(c) for c in COLUMNS], "hpath": [header_path(c) for c in COLUMNS],
        "groups": groups, "companies": companies, "variants": changes,
        "skipped": skipped, "name_list": NAME_LIST,
        "built_at": datetime.now(jst).strftime("%Y-%m-%d %H:%M JST"),
    }
    plain = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if password:
        data = json.dumps(encrypt_payload(plain, password), separators=(",", ":"))
        parts = {"LOCK_CSS": LOCK_CSS, "LOCK_HTML": LOCK_HTML, "APP_HIDDEN": " hidden", "BOOT": DECRYPT_JS}
    else:
        data = plain.decode("utf-8").replace("<", "\\u003c")  # </script> や <!-- で script 要素が閉じないようにする
        parts = {"LOCK_CSS": "", "LOCK_HTML": "", "APP_HIDDEN": "", "BOOT": PLAIN_JS}
    parts |= {"STYLES": STYLES, "APP_JS": APP_JS, "DATA": data}
    # 1回の走査で差し込む。差し込んだ文字列（データを含む）の中の記号は、再び置換されない
    return _PLACEHOLDER.sub(lambda m: parts[m[1]], TEMPLATE)


def is_git_ignored(path: Path) -> bool:
    """path が WORKSPACE_ROOT の git で ignore されていれば True。リポジトリ外や git の失敗は False。"""
    try:
        r = subprocess.run(["git", "-C", str(WORKSPACE_ROOT), "check-ignore", "-q", str(path.resolve())],
                           capture_output=True)
    except OSError:
        return False
    return r.returncode == 0




def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT, help="公開用の暗号化 HTML（REPORT_ACCESS_PASSWORD 設定時のみ生成）")
    parser.add_argument("--plain-output", type=Path, default=DEFAULT_PLAIN_OUTPUT, help="ローカル確認用の平文 HTML（毎回生成。git 管理外のパスのみ可）")
    args = parser.parse_args(argv)
    if not is_git_ignored(args.plain_output):
        print(f"エラー: 平文の出力先 {args.plain_output} は git の管理外（.gitignore）ではないか、リポジトリ外にあります。"
              "平文データを誤ってコミットしないよう、何も書き込まずに終了します。", file=sys.stderr)
        return 1
    password = os.environ.get(PASSWORD_ENV, "")
    profile_list, skipped = load_dir(DATA_DIR / "companies", CompanyProfile)
    case_list, skipped_cases = load_dir(DATA_DIR / "recruitment_cases", RecruitmentCase)
    skipped += skipped_cases
    if skipped:
        print(f"現行 schema を満たさないため {len(skipped)} 件を読み飛ばした:", file=sys.stderr)
        for f in skipped:
            print(f"  {f}", file=sys.stderr)
    profiles = {p["company_id"]: p for p in profile_list}
    rows, groups, companies = build_rows(profiles, case_list)
    args.plain_output.parent.mkdir(parents=True, exist_ok=True)
    args.plain_output.write_text(build_html(rows, groups, companies, len(skipped)), encoding="utf-8")
    print(f"平文: {args.plain_output.resolve()} ({len(rows)} 行)")
    if password:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(build_html(rows, groups, companies, len(skipped), password=password), encoding="utf-8")
        print(f"暗号化: {args.output.resolve()} ({len(rows)} 行)")
    else:
        print(f"{PASSWORD_ENV} が未設定または空のため、平文のみ生成した（暗号化版は未生成）。", file=sys.stderr)
    return 0


# --- フロントエンド（viewer/ 配下）。ここでは読み込んで1枚の HTML にまとめるだけ ---
VIEWER_DIR = WORKSPACE_ROOT / "viewer"


def _asset(name: str) -> str:
    return (VIEWER_DIR / name).read_text(encoding="utf-8")


STYLES = _asset("styles.css")
APP_JS = _asset("app.js")
LOCK_CSS = _asset("lock.css")
LOCK_HTML = _asset("lock.html")
DECRYPT_JS = _asset("decrypt.js")
PLAIN_JS = "const D=JSON.parse(document.getElementById('data').textContent);\nstart(D);\n"
TEMPLATE = _asset("template.html")
_PLACEHOLDER = re.compile(r"__(STYLES|LOCK_CSS|LOCK_HTML|APP_HIDDEN|APP_JS|BOOT|DATA)__")


if __name__ == "__main__":
    raise SystemExit(main())
