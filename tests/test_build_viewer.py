import base64
import contextlib
import copy
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import build_viewer as bv  # noqa: E402


def dr(v):
    """Exact-day DateRange from an ISO string."""
    return {"earliest": v, "latest": v} if isinstance(v, str) else v


def rec(v, kind="official"):
    return {"value": v, "source": {"kind": kind, "url": "u"}}


def window(kind, *deadlines, opens=()):
    w = {"source": {"kind": kind, "url": "u"},
         "application_deadline_date": {"records": [rec(dr(d), kind) for d in deadlines]}}
    if opens:
        w["application_open_date"] = {"records": [rec(dr(d), kind) for d in opens]}
    return w


def slot(year, ids, salary=None, windows=(), name="S"):
    return {"slot_name": name, "application_year": year,
            "assignment_companies": {"company_ids": ids},
            "application_windows": {"records": list(windows)},
            "starting_salary": {"records": [
                rec({"monthly_total_yen": v}, k) for v, k in (salary or [])]}}


def profile(cid, name):
    return {"company_id": cid, "legal_name": name, "basic_information": {
        "employee_count": {"records": [rec(100.0)]}}}


PROFILES = {"P": profile("P", "採用元社"), "A": profile("A", "配属A"), "B": profile("B", "配属B")}
COL = {c: i for i, c in enumerate(bv.COLUMNS)}


class BuildRowsTest(unittest.TestCase):
    def rows(self, slots):
        return self.built(slots)[0]

    def built(self, slots):
        return bv.build_rows(PROFILES, [{"recruitment_year": 2028, "publishing_company_id": "P",
                                         "application_slots": slots}])

    def test_priority_and_marks(self):
        r = self.rows([slot(2028, ["A"], [(300000, "unofficial")]),
                       slot(2027, ["A"], [(250000, "official")])])[0]
        self.assertEqual(r[COL["学士初任給"]], ["25.0", 250000, "前"])
        r = self.rows([slot(2028, ["A"], [(300000, "unofficial"), (310000, "unofficial")])])[0]
        self.assertEqual(r[COL["学士初任給"]][2], "非+")
        self.assertEqual(r[COL["修士初任給"]][0], "—")

    def salary_row(self, **degrees):
        sl = slot(2028, ["A"])
        for key, v in degrees.items():
            sl[key] = {"records": [rec(v)]}
        return self.rows([sl])[0]

    def test_max_degree_column(self):
        r = self.salary_row(starting_salary={"monthly_total_yen": 240000},
                            starting_salary_master={"monthly_total_yen": 280000},
                            starting_salary_doctor={"monthly_total_yen": 260000})
        self.assertEqual(r[COL["初任給"]], ["28.0", 280000, "", "", "修"])
        self.assertEqual(r[COL["修士初任給"]][0], "28.0")

    def test_max_degree_tie_prefers_lowest_degree(self):
        r = self.salary_row(starting_salary_master={"monthly_total_yen": 280000},
                            starting_salary_doctor={"monthly_total_yen": 280000})
        self.assertEqual(r[COL["初任給"]][4], "修")
        r = self.salary_row(starting_salary={"monthly_total_yen": 280000},
                            starting_salary_doctor={"monthly_total_yen": 280000})
        self.assertEqual(r[COL["初任給"]][4], "学")
        self.assertEqual(self.rows([slot(2028, ["A"])])[0][COL["初任給"]], ["—", None, ""])

    def test_max_degree_uses_chosen_degree_marks_and_detail(self):
        sl = slot(2028, ["A"], [(240000, "official")])
        sl["starting_salary_master"] = {"records": [rec({"monthly_total_yen": 300000}, "unofficial")]}
        rows, groups, _ = self.built([sl])
        self.assertEqual(rows[0][COL["初任給"]][2], "非")
        g = groups[rows[0][-1]["g"]]
        self.assertEqual(g[str(COL["初任給"])], g[str(COL["修士初任給"])])

    def test_cell_details_are_not_shared_between_columns(self):
        # build_html は URL・note を詳細の中で添字に置き換える。列間で同じ object を共有すると二重に置き換わり、
        # ポップアップに添字そのもの（数字）が出る。
        sl = slot(2028, ["A"], [(240000, "official")])
        sl["starting_salary"]["note"] = "月給の注記"
        sl["starting_salary_master"] = {"records": [rec({"monthly_total_yen": 300000}, "unofficial")], "note": "修士の注記"}
        rows, groups, companies = self.built([sl])
        for k in ("初任給", "修士初任給"):
            self.assertIsNot(groups[rows[0][-1]["g"]][str(COL[k])], groups[rows[0][-1]["g"]][str(COL["学士初任給"])])
        p = profile("P", "採用元社")
        p["basic_information"]["industry_classification_codes"] = {"records": [rec(["E_manufacturing"])]}
        p["basic_information"]["industry_classification_codes"]["note"] = "業種の注記"
        d = bv.profile_details(p)
        self.assertIsNot(d[COL["業種1位"]], d[COL["業種"]])
        html = bv.build_html(rows, groups, {"P": {str(k): v for k, v in d.items()}})
        data = json.loads(re.search(r'<script[^>]*id="data"[^>]*>(.*?)</script>', html, re.S)[1])
        self.assertTrue(all(isinstance(x, str) for x in data["notes"] + data["urls"]))
        for store in [*data["groups"], *data["companies"].values()]:
            for cd in store.values():
                for n in cd[1]:
                    self.assertIn("注記", data["notes"][n[1]])

    def test_build_html_does_not_mutate_inputs(self):
        # main は同じ入力で平文版と暗号化版を続けて作る。入力を書き換えると2回目（暗号化版）だけ添字が二重化する。
        sl = slot(2028, ["A"], [(240000, "official")])
        sl["starting_salary"]["note"] = "月給の注記"
        rows, groups, companies = self.built([sl])
        before = json.dumps([rows, groups, companies], ensure_ascii=False, sort_keys=True)
        first = bv.build_html(rows, groups, companies)
        self.assertEqual(json.dumps([rows, groups, companies], ensure_ascii=False, sort_keys=True), before)
        second = bv.build_html(rows, groups, companies)
        strip = lambda h: re.sub(r'"built_at":"[^"]*"', "", h)
        self.assertEqual(strip(first), strip(second))

    def test_good_direction_columns(self):
        self.assertLessEqual(set(bv.GOOD_DIRECTION), set(bv.COLUMNS))
        for c in ("初任給", "学士基本給", "博士その他", "平均年収", "リモート制度", "えるぼし", "研究開発費"):
            self.assertEqual(bv.GOOD_DIRECTION[c], 1, c)
        for c in ("月残業", "3年離職率", "学士固定残業代", "修士固定残業代", "博士固定残業代"):
            self.assertEqual(bv.GOOD_DIRECTION[c], -1, c)

    def test_salary_breakdown_columns(self):
        r = self.salary_row(starting_salary={"monthly_total_yen": 245000, "base_salary_yen": 200000,
                                             "fixed_overtime_yen": 41000, "fixed_overtime_hours": 20})
        self.assertEqual(r[COL["学士基本給"]][:2], ["20.0", 200000])
        self.assertEqual(r[COL["学士固定残業代"]], ["4.1", 41000, "", "4.1万円/20時間"])
        self.assertEqual(r[COL["学士その他"]][:2], ["0.4", 4000])
        # 固定残業代の記載なしは 0 円として扱う
        r = self.salary_row(starting_salary={"monthly_total_yen": 245000, "base_salary_yen": 200000})
        self.assertEqual(r[COL["学士固定残業代"]][0], "—")
        self.assertEqual(r[COL["学士その他"]][:2], ["4.5", 45000])
        # 基本給または月給額がなければ計算しない（月給額のみ／基本給のみ）
        r = self.salary_row(starting_salary={"monthly_total_yen": 245000})
        self.assertEqual((r[COL["学士初任給"]][0], r[COL["学士基本給"]][0], r[COL["学士その他"]][0]), ("24.5", "—", "—"))
        r = self.salary_row(starting_salary={"base_salary_yen": 200000})
        self.assertEqual((r[COL["学士初任給"]][0], r[COL["学士基本給"]][0], r[COL["学士その他"]][0]), ("20.0", "20.0", "—"))

    def test_breakdown_comes_from_top_record(self):
        sl = slot(2028, ["A"])
        sl["starting_salary"] = {"records": [
            rec({"monthly_total_yen": 250000, "base_salary_yen": 200000}, "official"),
            rec({"monthly_total_yen": 300000, "base_salary_yen": 280000}, "unofficial")]}
        r = self.rows([sl])[0]
        self.assertEqual((r[COL["学士初任給"]][0], r[COL["学士基本給"]][0], r[COL["学士その他"]][0]), ("25.0", "20.0", "5.0"))

    def test_unknown_kind_ranks_after_unofficial(self):
        r = self.rows([slot(2028, ["A"], [(300000, "unknown")])])[0]
        self.assertEqual(r[COL["学士初任給"]], ["30.0", 300000, "非"])
        r = self.rows([slot(2028, ["A"], [(300000, "unknown")]),
                       slot(2027, ["A"], [(250000, "unofficial")])])[0]
        self.assertEqual(r[COL["学士初任給"]], ["25.0", 250000, "前非"])
        self.assertEqual(bv.cand("x", 1, rec(1, "unknown"))[2], "?")

    def test_previous_only_year_and_assignment(self):
        r = self.rows([slot(2027, ["A"], [(250000, "unofficial")])])[0]
        self.assertEqual(r[COL["学士初任給"]][2], "前非")
        self.assertEqual(r[COL["応募枠"]], ["S", "S", "前"])
        self.assertNotIn("年度", COL)
        self.assertEqual(r[-1]["slot"]["assign"], "配属A")
        self.assertTrue(r[-1]["slot"]["prev"])
        self.assertEqual(r[-1]["slot"]["year"], 2027)

    def test_empty_assignment_uses_publisher(self):
        r = self.rows([slot(2028, [])])[0]
        self.assertIsNone(r[-1]["slot"]["assign"])
        self.assertEqual(r[COL["配属先"]][0], "採用元社")
        self.assertEqual(r[COL["採用元"]][0], "採用元社")
        self.assertNotIn("pub", r[-1])
        self.assertEqual(r[COL["従業員数"]][0], "100")

    def test_multiple_assignments_and_missing_profile(self):
        rows = self.rows([slot(2028, ["A", "B", "Z"])])
        self.assertEqual([r[-1]["slot"]["assign"] for r in rows], ["配属A", "配属B", "Z"])
        self.assertEqual(rows[0][-1]["slot"]["others"], ["配属B", "Z"])
        self.assertEqual(rows[2][COL["従業員数"]][0], "—")

    def test_deadlines(self):
        r = self.rows([slot(2028, ["A"], windows=[window("official", "2028-03-01", "2028-01-10", opens=("2027-12-01", "2027-11-05")),
                                                   window("unofficial", "2027-01-01", opens=("2026-01-01",))])])[0]
        self.assertEqual(r[COL["最初の締切"]][0], "28/1/10")
        self.assertEqual(r[COL["最初の締切"]][1], "2028-01-10")
        self.assertEqual(r[COL["最初の募集開始"]][0], "27/11/5")

    def test_shift_range_and_leap_day(self):
        self.assertEqual(bv.shifted(dr("2027-05-05")), ["28/5/5", "2028-05-05"])
        self.assertEqual(bv.shift_range(dr("2024-02-29")), dr("2025-02-28"))
        self.assertEqual(bv.shifted({"earliest": "2027-02-01", "latest": "2027-12-31"})[0], "28/2/1–12/31")
        self.assertEqual(bv.shifted({"earliest": "2027-12-20", "latest": "2028-01-10"})[0], "28/12/20–29/1/10")

    def test_previous_year_dates_carry_shifted_variant(self):
        cur = slot(2028, ["A"], windows=[window("official", "2028-02-29")])
        prev = slot(2027, ["A"], windows=[window("official", "2027-05-05", opens=("2027-02-28",))])
        # 前年度のみ: 前の印が付く日付には +1年版（表示文字列, ソートキー）が付く
        r = self.rows([prev])[0]
        self.assertEqual(r[COL["最初の締切"]], ["27/5/5", "2027-05-05", "前", "", "", ["28/5/5", "2028-05-05"]])
        self.assertEqual(r[-1]["windows"][0]["deadline1"], "28/5/5")
        self.assertEqual(r[-1]["windows"][0]["open1"], "28/2/28")
        cands, _ = self.cell_detail([prev], "最初の締切")
        self.assertEqual(cands[0][1], 2)
        self.assertEqual(cands[0][6], "28/5/5")
        # 今年度の日付は変えない（ずらし版を持たない）
        r = self.rows([cur])[0]
        self.assertEqual(r[COL["最初の締切"]], ["28/2/29", "2028-02-29", ""])
        self.assertNotIn("deadline1", r[-1]["windows"][0])
        cands, _ = self.cell_detail([cur], "最初の締切")
        self.assertIsNone(cands[0][6])
        self.assertEqual(cands[0][7]["sourced_date"], "28/2/29")
        # 今年度が優先されるときは今年度の値のまま、前年度の候補だけがずらし版を持つ
        r = self.rows([cur, prev])[0]
        self.assertEqual(len(r[COL["最初の締切"]]), 3)
        cands, _ = self.cell_detail([cur, prev], "最初の締切")
        self.assertEqual([(c[1], c[6]) for c in cands], [(1, None), (2, "28/5/5")])

    def sel_slot(self, year, **flags):
        s = slot(year, ["A"])
        s["selection_process"] = {f: {"records": [rec(v, k)]} for f, (v, k) in flags.items()}
        return s

    def test_selection_folded_and_expanded_columns(self):
        r = self.rows([self.sel_slot(2028, has_interview=(True, "official"), has_web_test=(True, "official"),
                                     has_coding_task=(True, "official"), has_group_discussion=(True, "official"),
                                     has_case_interview=(False, "official"))])[0]
        # まれな選考だけを固定順（G 集 ケ 課 研 コ）で。ケースは「なし」、面接・Web は出さない
        self.assertEqual(r[COL["選考"]], ["G コ", 2, "", "GD・コーディング"])
        self.assertEqual([r[COL[l]][0] for l in bv.SELECTION_LABELS],
                         ["—", "○", "—", "—", "○", "—", "○", "×", "—", "○"])
        self.assertEqual(r[COL["ケース"]], ["×", 1, ""])
        self.assertEqual(r[COL["GD"]][1], 2)
        # 該当なしは空のセル（「なし」や — ではない）
        r = self.rows([self.sel_slot(2028, has_interview=(True, "official"))])[0]
        self.assertEqual(r[COL["選考"]][:2], ["", 0])
        r = self.rows([slot(2028, ["A"])])[0]
        self.assertEqual(r[COL["選考"]][:2], ["", 0])
        self.assertEqual(r[COL["ES"]][0], "—")

    def test_selection_columns_carry_badges(self):
        r = self.rows([self.sel_slot(2028, has_group_interview=(True, "unofficial")),
                       self.sel_slot(2027, has_group_interview=(True, "official"), has_case_interview=(True, "unofficial"))])[0]
        self.assertEqual(r[COL["集団面接"]][:3], ["○", 2, "前"])  # 前年度公式が今年度非公式に優先
        self.assertEqual(r[COL["ケース"]][2], "前非")
        self.assertEqual(r[COL["選考"]][0], "集 ケ")
        self.assertEqual(r[COL["選考"]][2], "前非")

    def test_header_group_metadata(self):
        path = {c: bv.header_path(c) for c in bv.COLUMNS}
        self.assertEqual(path["応募枠"], ["募集"])
        self.assertEqual(path["最初の締切"], ["日程"])
        self.assertEqual(path["選考"], [])
        self.assertEqual(path["ES"], ["選考"])
        self.assertEqual(path["初任給"], [])
        self.assertEqual(path["学士初任給"], ["初任給"])
        self.assertEqual(path["修士固定残業代"], ["初任給", "修士"])
        self.assertEqual(path["設立"], ["企業情報"])
        html = bv.build_html(*self.built([slot(2028, ["A"])]))
        self.assertIn("function buildHeader", html)
        self.assertIn('id="hd"', html)

    def test_notice_on_accuracy_and_password_sharing(self):
        html = bv.build_html(*self.built([slot(2028, ["A"])]))
        pw = "出典には再配布できない情報が含まれるため、合言葉は他人に教えたり公開したりしないでください。"
        self.assertIn("調査は AI（GPT-6 luna）が自動で行ったもので、誤りを含むことがあります。", html)
        self.assertIn(pw, html)
        self.assertIn(pw, bv.LOCK_HTML)

    def test_header_click_sorts_and_popup_has_no_sort_buttons(self):
        html = bv.build_html(*self.built([slot(2028, ["A"])]))
        self.assertIn("function sortClick", html)
        self.assertIn("if(sortCol!==i){sortCol=i;sortDir=1}else if(sortDir===1)sortDir=-1;else sortCol=-1", html)
        # 列の説明は、マウスで見出しに重ねる（250ms）か、タッチで長押し（500ms）で開く。見出しに専用のボタン（i）は置かない（列幅を増やさない）
        self.assertIn("hov=setTimeout(()=>{if(th.isConnected&&!th.querySelector(HCTL.split(',').map(s=>s+':hover').join(',')))openPop(th,headerPop(i))},250)", html)
        self.assertIn("th.addEventListener('pointerenter',e=>{if(hoverOk(e))schedule()})", html)
        self.assertIn("const HCTL='.col-exp,.head-all-tog,.degree-select'", html)  # 見出し内のボタン・セレクトの上では出さない
        self.assertIn("th.onclick=()=>{if(fired){fired=false;return}clearTimeout(hov);sortClick(i)}", html)
        self.assertNotIn("'th-i'", html)
        self.assertIsNone(re.search(r"\.th-i(?![-\w])", html))
        self.assertNotIn("ib.onclick", html)
        # 列ラベル・グループ見出しは値を持たないので、記録の欄（表示中・記録表）を出さない
        self.assertIn("function headerPop(i){return p=>columnPop(p,D.full[i],D.desc[i].short,D.desc[i].definition)}", html)
        self.assertIn("openPop(th,p=>columnPop(p,name,GINFO[name]||''))", html)
        self.assertNotIn("shown:'—（記録なし）',target:'',records:[]", html)
        self.assertIn("},500)", html)
        self.assertNotIn("良い順", html)
        # グループ見出しの「畳む」は stopPropagation で見出しのクリックに伝えない
        self.assertIn("b.onclick=e=>{e.stopPropagation();setFold(fo)}", html)
        self.assertNotIn("function tg(", html)
        self.assertNotIn("degreeButton", html)

    def test_selection_flag_candidates_available_for_columns(self):
        cands, _ = self.cell_detail([self.sel_slot(2028, has_web_test=(True, "official"))], "選考")
        self.assertEqual([c[5] for c in cands], ["Web"])

    def test_unknown_kind_window_deadline(self):
        s = slot(2028, ["A"], windows=[window("unknown", "2028-02-02")])
        r = self.rows([s])[0]
        self.assertEqual(r[COL["最初の締切"]], ["28/2/2", "2028-02-02", "非"])
        d = r[-1]
        self.assertEqual((d["wmarks"], d["windows"][0]["deadline"]), ("非", "28/2/2"))
        cands, _ = self.cell_detail([s], "最初の締切")
        self.assertEqual(cands[0][2:5], ["?", "u", 1])
        s["application_windows"]["records"].append(window("unofficial", "2028-09-09"))
        self.assertEqual(self.rows([s])[0][COL["最初の締切"]][1], "2028-09-09")

    def test_detail_priority(self):
        a = slot(2028, ["A"], windows=[window("unofficial", "2028-01-01")])
        b = slot(2027, ["A"], windows=[window("official", "2027-05-05")])
        a["selection_process"] = {"process": {"records": [rec({"stages": [{"steps": [
            {"kind": "interview", "label": "面接"}]}]}, "unofficial")]}}
        b["selection_process"] = {"process": {"records": [rec({"stages": []})]}}
        d = self.rows([a, b])[0][-1]
        self.assertEqual(d["title"], ["配属A", "S"])
        self.assertEqual(d["pub"], "採用元社")
        self.assertEqual((d["process"]["marks"], d["process"]["stages"]), ("前", []))
        self.assertEqual((d["wmarks"], d["windows"][0]["deadline"]), ("前", "27/5/5"))
        a["selection_process"]["process"]["records"][0]["source"]["kind"] = "official"
        self.assertEqual(self.rows([a, b])[0][-1]["process"]["stages"][0][0], "面接")

    def cell_detail(self, slots, col, who="g"):
        rows, groups, companies = self.built(slots)
        d = rows[0][-1]
        store = groups[d["g"]] if who == "g" else companies[d["p"]]
        return store[str(COL[col])]

    def test_salary_candidates_in_priority_order(self):
        a = slot(2028, ["A"], [(300000, "unofficial"), (310000, "official")])
        b = slot(2027, ["A"], [(250000, "official")])
        a["starting_salary"]["note"] = "今年の注記"
        b["starting_salary"]["note"] = "前年の注記"
        cands, notes = self.cell_detail([a, b], "学士初任給")
        self.assertEqual([(c[0], c[1], c[2], c[4]) for c in cands],
                         [("31.0万円", 1, "公", 1), ("25.0万円", 2, "公", 0),
                          ("30.0万円", 1, "非", 0)])
        self.assertEqual(cands[0][3], "u")
        self.assertEqual(notes, [["今年度", "今年の注記"], ["前年度", "前年の注記"]])

    def test_previous_only_slot_is_labelled_previous_year(self):
        cands, _ = self.cell_detail([slot(2027, ["A"], [(250000, "unofficial")])], "学士初任給")
        self.assertEqual((cands[0][1], cands[0][2], cands[0][4]), (2, "非", 1))

    def test_empty_cell_keeps_note_only(self):
        a = slot(2028, ["A"])
        a["starting_salary_master"] = {"records": [], "note": "確認できず"}
        cands, notes = self.cell_detail([a], "修士初任給")
        self.assertEqual((cands, notes), ([], [["今年度", "確認できず"]]))
        self.assertNotIn(str(COL["博士初任給"]), self.built([a])[1][0])

    def test_deadline_candidates_list_every_window(self):
        w1, w2 = window("official", "2028-03-01", "2028-01-10"), window("unofficial", "2027-01-01")
        w1["window_name"] = "第1回"
        w1["application_deadline_date"]["note"] = "締切注記"
        s = slot(2028, ["A"], windows=[w1, w2])
        cands, notes = self.cell_detail([s], "最初の締切")
        self.assertEqual([(c[0], c[4], c[5]) for c in cands],
                         [("28/3/1", 0, "第1回"), ("28/1/10", 1, "第1回"),
                          ("27/1/1", 0, "—")])
        self.assertEqual(notes, [["第1回 今年度", "締切注記"]])
        w1["application_open_date"] = {"records": [rec(dr("2027-12-01")), rec(dr("2027-11-05"))]}
        cands, _ = self.cell_detail([s], "最初の募集開始")
        self.assertEqual([(c[0], c[4]) for c in cands], [("27/12/1", 0), ("27/11/5", 1)])

    def test_selection_candidates_per_flag(self):
        a = slot(2028, ["A"])
        a["selection_process"] = {"has_interview": {"records": [rec(True, "unofficial")], "note": "体験談"}}
        b = slot(2027, ["A"])
        b["selection_process"] = {"has_interview": {"records": [rec(False)]}}
        cands, notes = self.cell_detail([a, b], "選考")
        self.assertEqual([(c[0], c[1], c[4], c[5]) for c in cands],
                         [("×", 2, 1, "面接"), ("○", 1, 0, "面接")])
        self.assertEqual(notes, [["面接 今年度", "体験談"]])

    def test_profile_details_are_per_company_not_per_row(self):
        p = profile("A", "配属A")
        p["basic_information"]["employee_count"] = {
            "records": [rec(100.0), rec(200.0, "unofficial")],
            "note": "連結と単体"}
        rows, groups, companies = bv.build_rows({**PROFILES, "A": p}, [{
            "recruitment_year": 2028, "publishing_company_id": "P",
            "application_slots": [slot(2028, ["A"], [(300000, "official")], name="X"),
                                  slot(2028, ["A"], [(310000, "official")], name="Y")]}])
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][-1]["p"], "A")
        cands, notes = companies["A"][str(COL["従業員数"])]
        self.assertEqual([(c[0], c[1], c[2], c[4]) for c in cands],
                         [("100", 0, "公", 1), ("200", 0, "非", 0)])
        self.assertEqual(notes, [["企業情報", "連結と単体"]])

    def test_names_are_shortened_with_full_name_kept(self):
        rows = bv.build_rows({"P": profile("P", "株式会社採用元"), "A": profile("A", "配属A(株)")}, [{
            "recruitment_year": 2028, "publishing_company_id": "P",
            "application_slots": [slot(2028, ["P", "A"])]}])[0]
        self.assertEqual([r[COL["採用元"]] for r in rows], [["採用元", "採用元", "", "株式会社採用元"]] * 2)
        self.assertEqual(rows[0][COL["配属先"]], ["採用元", "採用元", "", "株式会社採用元"])
        self.assertEqual(rows[1][COL["配属先"]][3], "配属A(株)")
        self.assertEqual([r[-1]["slot"]["assign"] for r in rows], ["株式会社採用元", "配属A(株)"])
        self.assertEqual([r[-1]["title"][0] for r in rows], ["株式会社採用元", "配属A(株)"])
        self.assertEqual(COL["採用元"], len(bv.COLUMNS) - 1)
        self.assertEqual(bv.header_path("採用元"), [])
        self.assertEqual(bv.header_path("配属先"), ["募集"])


class MergeIdenticalRowsTest(unittest.TestCase):
    def case(self, slots):
        return {"recruitment_year": 2028, "publishing_company_id": "P", "application_slots": slots}

    def raw(self):
        rows, groups, companies = bv._build_rows(PROFILES, [self.case([
            slot(2028, ["A"], [(300000, "official")], name="正式X"),
            slot(2028, ["A"], [(300000, "official")], name="正式Y")])])
        rows = bv.ViewerRows(rows)
        rows.variants = {mode: copy.deepcopy((list(rows), groups, companies)) for mode in ("00", "01", "10")}
        return rows, groups, companies

    def test_merges_at_build_time_and_preserves_first_position_and_sort_key(self):
        slots = [slot(2028, ["A"], [(300000, "official")], name="正式X"),
                 slot(2028, ["A"], [(310000, "official")], name="別枠"),
                 slot(2028, ["A"], [(300000, "official")], name="正式Y")]
        with mock.patch.object(bv, "load_slot_short_names", return_value={"P_2028": {"正式X": "X", "正式Y": "Y"}}):
            rows, groups, _ = bv.build_rows(PROFILES, [self.case(slots)])
        self.assertEqual([r[COL["応募枠"]][0] for r in rows], ["X／Y", "別枠"])
        self.assertEqual(rows[0][COL["応募枠"]][1], "X")
        self.assertEqual([s["name"] for s in rows[0][-1]["slots"]], ["正式X", "正式Y"])
        self.assertEqual(rows[0][-1]["title"], ["配属A", "正式X", "正式Y"])
        self.assertEqual(len(groups), 2)  # 統合して不要になった詳細もペイロードから除去
        for rs, gs, _ in rows.variants.values():
            self.assertEqual((len(rs), len(gs)), (2, 2))
            self.assertEqual([r[-1]["g"] for r in rs], [0, 1])

    def test_every_cell_component_and_column_is_compared_in_every_mode(self):
        for mode in ("11", "00", "01", "10"):
            for col in range(len(bv.COLUMNS)):
                if col == COL["応募枠"]:
                    continue
                for part, changed in enumerate(("違う表示", "違うキー", "非", "違う詳細", "修", ["別の日", "別のキー"])):
                    with self.subTest(mode=mode, column=bv.COLUMNS[col], part=part):
                        built = self.raw()
                        rs = built[0] if mode == "11" else built[0].variants[mode][0]
                        for r in rs:
                            r[col] = [*r[col], *([""] * max(0, 6 - len(r[col])))]
                        rs[1][col][part] = changed
                        self.assertEqual(len(bv.merge_identical_rows(*built)[0]), 2)

    def test_detail_only_differences_in_any_mode_prevent_merging(self):
        for mode in ("11", "00", "01", "10"):
            with self.subTest(mode=mode):
                built = self.raw()
                rs, gs, _ = built if mode == "11" else built[0].variants[mode]
                gs[rs[1][-1]["g"]][str(COL["学士初任給"])][1].append(["今年度", "別の注記"])
                self.assertEqual(len(bv.merge_identical_rows(*built)[0]), 2)

    def test_company_detail_only_difference_is_compared(self):
        built = self.raw()
        # セル本体は同じでも、企業側の根拠を覆う枠側の根拠が異なる場合。
        col = str(COL["従業員数"])
        built[1][1][col] = copy.deepcopy(built[2]["A"][col])
        built[1][1][col][1].append(["企業情報", "別の注記"])
        self.assertEqual(len(bv.merge_identical_rows(*built)[0]), 2)

    def test_panel_only_difference_is_not_lost(self):
        built = self.raw()
        built[0][1][-1]["windows"].append({"name": "募集回", "open": "—", "deadline": "—"})
        self.assertEqual(len(bv.merge_identical_rows(*built)[0]), 2)

    def test_different_company_ids_do_not_merge_even_if_names_match(self):
        profiles = {**PROFILES, "B": copy.deepcopy(PROFILES["A"])}
        profiles["B"]["company_id"] = "B"
        rows, _, _ = bv.build_rows(profiles, [self.case([slot(2028, ["A", "B"], name="同名枠")])])
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0][:-1], rows[1][:-1])
        self.assertEqual([r[-1]["p"] for r in rows], ["A", "B"])

    def test_different_recruitment_years_do_not_merge(self):
        a, b = self.case([slot(2028, ["A"])]), self.case([slot(2029, ["A"])])
        b["recruitment_year"] = 2029
        self.assertEqual(len(bv.build_rows(PROFILES, [a, b])[0]), 2)

    def test_detail_difference_from_real_records_does_not_merge(self):
        a, b = slot(2028, ["A"], [(300000, "official")], name="X"), slot(2028, ["A"], [(300000, "official")], name="Y")
        b["starting_salary"]["note"] = "Yだけの根拠"
        rows, _, _ = bv.build_rows(PROFILES, [self.case([a, b])])
        self.assertEqual(rows[0][COL["学士初任給"]], rows[1][COL["学士初任給"]])
        self.assertEqual(len(rows), 2)

    def test_all_names_original_cells_and_inventory_survive_abbreviation(self):
        names = ["正式X", "正式Y", "正式Z", "正式W"]
        case = self.case([slot(2028, ["A"], name=n) for n in names])
        case["application_slot_inventory"] = {"records": [
            {"slot_name": n, "application_year": 2028, "source": {"kind": "official", "url": "u" + str(i)}}
            for i, n in enumerate(names)], "note": "収録の補足"}
        shorts = dict(zip(names, ["短X", "短Y", "短Z", "短W"]))
        with mock.patch.object(bv, "load_slot_short_names", return_value={"P_2028": shorts}):
            built = bv.build_rows(PROFILES, [case])
        payload = json.loads(re.search(r'<script id="data" type="application/json">(.*?)</script>', bv.build_html(*built), re.S)[1])
        self.assertEqual(len(payload["rows"]), 1)
        r = payload["rows"][0]
        self.assertEqual(r[1][0], "短X ほか3枠")
        self.assertEqual(r[1][1], "短X")
        self.assertEqual([s["name"] for s in r[-1]["slots"]], names)
        self.assertEqual([s["cell"] for s in r[-1]["slots"]], [[shorts[n], shorts[n], "", n] for n in names])
        self.assertEqual([s["src"][0][1] for s in r[-1]["slots"]], ["u0", "u1", "u2", "u3"])
        for n in names:
            self.assertIn(n, r[1][3])
            self.assertIn(shorts[n], r[1][3])  # 既存の検索対象に、省略された短名もすべて残す
        if shutil.which("node"):
            html = bv.build_html(*built)
            text_fn = re.search(r"const text=r=>[^\n]+", html)[0]
            code = "const NC=%d,r=%s,txt=c=>c[0];%s;console.log(JSON.stringify(text(r)))" % (len(bv.COLUMNS), json.dumps(r), text_fn)
            hay = json.loads(subprocess.run(["node", "-e", code], capture_output=True, text=True, check=True).stdout)
            for n in names:
                self.assertIn(n.lower(), hay)
                self.assertIn(shorts[n].lower(), hay)

    @unittest.skipUnless(shutil.which("node"), "node is required for JS checks")
    def test_popup_lists_all_formal_names_even_without_inventory_records(self):
        names = ["正式X", "正式Y", "正式Z", "正式W"]
        built = bv.build_rows(PROFILES, [self.case([slot(2028, ["A"], name=n) for n in names])])
        blocks = EvidencePopupTest().block_data(built, "metricBlocks(r,CI('応募枠'))")
        self.assertEqual([b["shown"] for b in blocks], names)
        self.assertTrue(all(b["heading"] for b in blocks))
        self.assertTrue(all(not b["records"] for b in blocks))

    def test_previous_only_and_current_empty_slots_keep_visibility_and_names(self):
        case = self.case([slot(2027, ["A"], name="前年だけ"), slot(2028, ["A"], name="当年")])
        rows, _, _ = bv.build_rows(PROFILES, [case])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][1][0], "前年だけ／当年")
        self.assertEqual(rows[0][1][2], "")
        self.assertEqual(rows.variants["00"][0][0][1][0], "当年")
        self.assertEqual(rows.variants["00"][0][0][1][1], "前年だけ")
        self.assertEqual([s["prev"] for s in rows[0][-1]["slots"]], [True, False])


class OrdinalAndSlotTest(unittest.TestCase):
    def test_ordinal_sort_keys(self):
        k = bv.ordinal_key("eruboshi_certification_tier")
        self.assertEqual([k(v) for v in ("stage_1", "stage_2", "stage_3", "platinum")], [0, 1, 2, 3])
        k = bv.ordinal_key("remote_work_policy")
        self.assertEqual([k(v) for v in ("none", "limited", "hybrid", "full")], [0, 1, 2, 3])
        p = {"company_id": "A", "legal_name": "A", "basic_information": {
            "remote_work_policy": {"records": [rec("hybrid")]},
            "eruboshi_certification_tier": {"records": [rec("platinum")]}}}
        c = bv.profile_cells(p)
        by = dict(zip([x[0] for x in bv.PROFILE_COLUMNS[:1]] + [None] * 3 + [x[0] for x in bv.PROFILE_COLUMNS[1:]], c))
        self.assertEqual(by["remote_work_policy"][:2], ["併用", 2])
        self.assertEqual(by["eruboshi_certification_tier"][1], 3)

    def test_slot_popup_data(self):
        case = {"recruitment_year": 2028, "publishing_company_id": "P",
                "application_slot_inventory": {"records": [
                    {"application_year": 2028, "slot_name": "S", "source": {"kind": "official", "url": "http://x"}},
                    {"application_year": 2028, "slot_name": "T", "source": {"kind": "official", "url": "http://y"}}],
                    "note": "注"},
                "application_slots": [slot(2028, ["A", "B"])]}
        rows = bv.build_rows(PROFILES, [case])[0]
        s = rows[0][-1]["slot"]
        self.assertEqual((s["name"], s["year"], s["prev"], s["assign"], s["others"]),
                         ("S", 2028, False, "配属A", ["配属B"]))
        self.assertEqual(s["src"], [[2028, "http://x", {"source_kind": "official"}]])
        self.assertEqual(s["note"], "注")
        self.assertEqual(rows[1][-1]["slot"]["assign"], "配属B")


class FormatTest(unittest.TestCase):
    def test_salary_falls_back_to_base(self):
        m = {"records": [{"value": {"monthly_total_yen": None, "base_salary_yen": 408500}},
                         {"value": {"monthly_total_yen": 250000, "base_salary_yen": 230000}}]}
        self.assertEqual([r["value"] for r in bv.salary_metric({"starting_salary": m}, "starting_salary")["records"]],
                         [408500, 250000])

    def test_salary_text_shows_breakdown(self):
        self.assertEqual(bv.salary_text({"monthly_total_yen": 307000, "base_salary_yen": 250000,
                                         "fixed_overtime_yen": 57000, "fixed_overtime_hours": 20}),
                         "30.7万円（基本給 25.0万円・固定残業代 5.7万円/20時間）")
        self.assertEqual(bv.salary_text({"monthly_total_yen": 250000}), "25.0万円")
        self.assertEqual(bv.salary_text({"monthly_total_yen": None, "base_salary_yen": 408500}), "基本給 40.9万円")

    def test_short_name(self):
        for full, short in [("株式会社ソニー", "ソニー"), ("ソニー株式会社", "ソニー"),
                            ("（株）ABC", "ABC"), ("ABC(株)", "ABC"), ("有限会社 X", "X"),
                            ("合同会社X", "X"), ("株式会社", "株式会社"), ("株式会社日立製作所", "日立製作所"),
                            ("東京株式会社支店", "東京株式会社支店")]:
            self.assertEqual(bv.short_name(full), short)

    def test_date_and_money(self):
        self.assertEqual(bv.fmt_date("2027-03-31"), "27/3/31")
        self.assertEqual(bv.fmt_date("随時"), "随時")
        for v, t in [(2256770000000, "22,567.7"), (290300000000, "2,903"), (5.5e8, "5.5"),
                     (1e7, "0.1"), (500, "<0.1"), (0, "0")]:
            self.assertEqual(bv.fmt_money(v), t)

    def test_enum_labels_fall_back_to_raw_value(self):
        f = {c[0]: c[2] for c in bv.PROFILE_COLUMNS}
        self.assertEqual(f["remote_work_policy"]("limited"), "一部")
        self.assertEqual(f["eruboshi_certification_tier"]("platinum"), "プラチナ")
        self.assertEqual(f["eruboshi_certification_tier"]("stage_2"), "2段階")
        self.assertEqual(f["industry_classification_codes"](
            ["L_scientific_research_professional_technical_services", "E_manufacturing"]), "専門サービス/製造")
        self.assertEqual(f["remote_work_policy"]("new_value"), "new_value")

    def test_profile_cell_applies_enum_labels_and_ignores_type_mismatch(self):
        p = profile("P", "採用元社")
        p["basic_information"]["remote_work_policy"] = {"records": [rec("hybrid")]}
        p["basic_information"]["employee_count"] = {"records": [rec("多数")]}
        cells = dict(zip(bv.COLUMNS[bv.COL_INDEX["業種"]:], bv.profile_cells(p)))
        self.assertEqual(cells["リモート制度"][0], "併用")
        self.assertEqual(cells["従業員数"][0], "多数")

    def test_industry_collapsed_is_first_code_and_expanded_has_three_positions(self):
        sci, man = "L_scientific_research_professional_technical_services", "E_manufacturing"
        p = profile("P", "採用元社")
        p["basic_information"]["industry_classification_codes"] = {"records": [rec([sci, man])]}
        cells = dict(zip(bv.COLUMNS[bv.COL_INDEX["業種"]:], bv.profile_cells(p)))
        self.assertEqual(cells["業種"][0], "専門サービス")
        self.assertEqual(cells["業種"][3], "専門サービス（学術研究，専門・技術サービス業）/製造")
        self.assertEqual(cells["業種1位"][3], "専門サービス（学術研究，専門・技術サービス業）")
        self.assertEqual(len(cells["業種2位"]), 3)
        self.assertEqual([cells[c][0] for c in bv.INDUSTRY_POS], ["専門サービス", "製造", "—"])
        self.assertEqual(bv.fold_role("業種")[0], "imax")
        self.assertEqual(bv.fold_role("業種2位")[0], "isub")
        self.assertEqual(bv.header_path("業種2位"), ["企業情報", "業種"])
        self.assertEqual(bv.header_path("業種"), ["企業情報"])
        d = bv.profile_details(p)
        self.assertEqual(d[bv.COL_INDEX["業種3位"]], d[bv.COL_INDEX["業種"]])
        none = dict(zip(bv.COLUMNS[bv.COL_INDEX["業種"]:], bv.profile_cells(profile("Q", "社"))))
        self.assertEqual([none[c][0] for c in ("業種", *bv.INDUSTRY_POS)], ["—"] * 4)

    def test_decimals_are_uniform_per_column(self):
        def row(income, tenure):
            r = [bv.cell(MISSING_) for MISSING_ in ["—"] * len(bv.COLUMNS)]
            r[bv.COL_INDEX["平均勤続"]] = bv.cell(bv._num(tenure, 1, 1), tenure)
            r[bv.COL_INDEX["平均年収"]] = bv.cell(bv._num(income, 1e4, 0), income)
            return r
        rows = [row(5000000, 30.0), row(6000000, 30.7), row(7000000, 18)]
        cands = [["30", 0, "公", -1, True, ""], ["30.7", 0, "公", -1, False, ""]]
        groups = [{str(bv.COL_INDEX["平均勤続"]): [cands, []]}]
        bv.unify_decimals(rows, groups, {})
        t = bv.COL_INDEX["平均勤続"]
        self.assertEqual([r[t][0] for r in rows], ["30.0", "30.7", "18.0"])
        self.assertEqual([r[t][1] for r in rows], [30.0, 30.7, 18])
        self.assertEqual([c[0] for c in cands], ["30.0", "30.7"])
        self.assertEqual([r[bv.COL_INDEX["平均年収"]][0] for r in rows], ["500", "600", "700"])
        self.assertEqual(bv._pad("30.0万円（基本給 25.5万円）/20時間", 1), "30.0万円（基本給 25.5万円）/20時間")
        self.assertEqual(bv._pad("<0.1", 1), "<0.1")

    def test_every_industry_code_has_a_label(self):
        self.assertTrue(all(v in bv.JSIC_NAMES.values() for v in bv.INDUSTRY_LABELS.values()))
        self.assertEqual(len(bv.INDUSTRY_LABELS), 20)

    def test_numbers_only_in_cells_and_units_in_headers(self):
        f = {c[0]: c[2] for c in bv.PROFILE_COLUMNS}
        self.assertEqual(f["average_annual_income_yen"](12000000), "1,200")
        self.assertEqual(f["average_tenure_years"](7.1), "7.1")
        self.assertEqual(f["established_year"](1950), "1950")
        self.assertEqual(bv.UNITS["平均年収"], "万円")
        self.assertEqual(bv.UNITS["資本金"], "億円")
        self.assertTrue(set(bv.SHORT) <= set(bv.COLUMNS))
        self.assertEqual(len(set(bv.SHORT.get(c, c) for c in bv.COLUMNS)), len(bv.COLUMNS))

    def test_descriptions_come_from_schema(self):
        from schemas.company_profile_models import BasicInformation
        d = bv.column_descriptions()
        self.assertEqual(set(d), set(bv.COLUMNS))
        for field, label, _ in bv.PROFILE_COLUMNS:
            self.assertEqual(d[label]["definition"][0], BasicInformation.model_fields[field].description)
        self.assertEqual(d["平均年収"]["definition"][0], "社員の平均年収（年額）。会社の給与水準を比べるために使う。")
        self.assertIn("最低額", d["学士初任給"]["definition"][0])
        self.assertIn("最も早い", d["最初の締切"]["short"])

    def test_short_descriptions_are_short(self):
        d = bv.column_descriptions()
        for c in bv.COLUMNS:
            self.assertTrue(d[c]["short"])
            self.assertLessEqual(len(d[c]["short"]), 70 if c == "選考" else 60, c)

    def test_selection_descriptions_exist(self):
        d = bv.column_descriptions()
        for label in bv.SELECTION_LABELS:
            self.assertIn("（○あり ×なし —不明）", d[label]["short"])
            self.assertEqual(len(d[label]["definition"]), 1)
        self.assertIn("コ=コーディング", d["選考"]["short"])
        self.assertEqual(len(d["選考"]["definition"]), 10)


class DittoTest(unittest.TestCase):
    """学位別の月給・内訳で同額を 〃 にする表示（JS の dittoSrc）。データは変えず、表示だけ。"""

    def salary_slot(self, **by_key):
        sl = slot(2028, ["A"])
        for key, (v, kind) in by_key.items():
            sl[key] = {"records": [rec({"monthly_total_yen": v, "base_salary_yen": v - 40000}, kind)]}
        return sl

    def _row(self, record):
        sl = slot(2028, ["A"])
        sl["starting_salary"] = {"records": [rec(record, "official")]}
        return bv.build_rows(PROFILES, [{"recruitment_year": 2028, "publishing_company_id": "P",
                                         "application_slots": [sl]}])[0][0]

    def salary_row_base_only(self):
        return self._row({"base_salary_yen": 200000})

    def salary_row_total_only(self):
        return self._row({"monthly_total_yen": 200000})

    def run_ditto(self, sl, shown_cols=None):
        rows, groups, companies = bv.build_rows(PROFILES, [{"recruitment_year": 2028, "publishing_company_id": "P",
                                                           "application_slots": [sl]}])
        html = bv.build_html(rows, groups, companies)
        fn = re.search(r"function dittoSrc\(r,i\)\{.*?\n return -1\}", html, re.S).group(0)
        cols = bv.COLUMNS
        script = ("const D=%s;const DEGREE_NAMES=['学士','修士','博士'];const CI=n=>D.columns.indexOf(n);"
                  "const SH=%s;const shown=i=>SH===null||SH.includes(D.columns[i]);%s;"
                  "const r=D.rows[0];console.log(JSON.stringify(D.columns.map((_,i)=>dittoSrc(r,i))))"
                  % (json.dumps({"columns": cols, "fold": [bv.fold_role(c) for c in cols], "rows": rows}, ensure_ascii=False),
                     json.dumps(shown_cols, ensure_ascii=False), fn))
        out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout
        return dict(zip(cols, json.loads(out)))

    def test_same_amount_repeats_become_ditto(self):
        sl = self.salary_slot(starting_salary=(307000, "official"), starting_salary_master=(307000, "official"),
                              starting_salary_doctor=(307000, "official"))
        d = self.run_ditto(sl)
        COLS = bv.COLUMNS
        self.assertEqual(d["学士初任給"], -1)
        self.assertEqual(d["修士初任給"], COLS.index("学士初任給"))
        self.assertEqual(d["博士初任給"], COLS.index("修士初任給"))
        self.assertEqual(d["修士固定残業代"], -1)  # 固定残業代の記載なしは「—」
        for part in ("基本給", "その他"):
            self.assertEqual(d["修士" + part], COLS.index("学士" + part))
        self.assertEqual(d["初任給"], -1)  # 畳んだ最大値の列は対象外

    def test_different_amount_or_marks_are_not_ditto(self):
        sl = self.salary_slot(starting_salary=(307000, "official"), starting_salary_master=(330000, "official"),
                              starting_salary_doctor=(330000, "unofficial"))
        d = self.run_ditto(sl)
        self.assertEqual((d["修士初任給"], d["博士初任給"]), (-1, -1))  # 額が違う／印（非）が違う

    def test_compares_with_nearest_degree_that_has_a_value(self):
        sl = self.salary_slot(starting_salary_master=(307000, "official"), starting_salary_doctor=(307000, "official"))
        d = self.run_ditto(sl)
        self.assertEqual(d["博士初任給"], bv.COLUMNS.index("修士初任給"))
        self.assertEqual(d["修士初任給"], -1)  # 左に値のある学位がない
        self.assertEqual(d["学士初任給"], -1)  # 「—」は 〃 にならない

    def test_hidden_breakdown_column_is_not_a_source(self):
        sl = self.salary_slot(starting_salary=(307000, "official"), starting_salary_master=(307000, "official"))
        shown = [c for c in bv.COLUMNS if c not in ("学士基本給",)]
        d = self.run_ditto(sl, shown)
        self.assertEqual(d["修士基本給"], -1)
        self.assertEqual(d["修士初任給"], bv.COLUMNS.index("学士初任給"))

    def test_ditto_keeps_real_value_in_data_and_legend(self):
        sl = self.salary_slot(starting_salary=(307000, "official"), starting_salary_master=(307000, "official"))
        rows, groups, companies = bv.build_rows(PROFILES, [{"recruitment_year": 2028, "publishing_company_id": "P",
                                                           "application_slots": [sl]}])
        self.assertEqual(rows[0][COL["修士初任給"]][:2], ["30.7", 307000])  # ソート・絞り込み用の値は元のまま
        html = bv.build_html(rows, groups, companies)
        self.assertIn("〃</span>: 左と同額", html)  # 凡例フッター
        self.assertIn("と同額（", html)

    def test_base_only_cell_is_marked_and_sorts_by_number(self):
        r = self.salary_row_base_only()
        c = r[COL["学士初任給"]]
        self.assertEqual(c[:2], ["20.0", 200000])
        self.assertEqual(c[3:], ["月給額の記載がなく基本給のみ"])
        total = self.salary_row_total_only()[COL["学士初任給"]]
        self.assertEqual(len(total), 3)  # 月給額のセルには接頭辞も title もない
        # 畳んだ最大値の列は学位の頭文字のまま、title だけ基本給のみを示す
        m = r[COL["初任給"]]
        self.assertEqual((m[1], m[3], m[4]), (200000, "月給額の記載がなく基本給のみ", "学"))
        self.assertEqual(len(total_row_max := self.salary_row_total_only()[COL["初任給"]]), 5)
        self.assertEqual(total_row_max[3], "")

    def test_base_only_is_not_ditto_with_total_of_same_number(self):
        t = self
        sl = slot(2028, ["A"])
        sl["starting_salary"] = {"records": [rec({"monthly_total_yen": 200000}, "official")]}
        sl["starting_salary_master"] = {"records": [rec({"base_salary_yen": 200000}, "official")]}
        sl["starting_salary_doctor"] = {"records": [rec({"base_salary_yen": 200000}, "official")]}
        d = t.run_ditto(sl)
        self.assertEqual(d["修士初任給"], -1)  # 同額でも 月給額 と 基本給のみ は別物
        self.assertEqual(d["博士初任給"], bv.COLUMNS.index("修士初任給"))  # 基本給のみ同士は 〃

    def test_base_only_legend(self):
        rows, groups, companies = bv.build_rows(PROFILES, [])
        html = bv.build_html(rows, groups, companies)
        self.assertNotIn("基</span> 基本給のみ", html)
        self.assertNotIn("「基」付き", html)


class DisplayModesTest(unittest.TestCase):
    def built(self):
        cur = slot(2028, ["A"], [(300000, "unofficial"), (310000, "unofficial")],
                   [window("unofficial", "2028-04-01")])
        prev = slot(2027, ["A"], [(250000, "official")], [window("official", "2027-03-01")])
        cur["starting_salary_master"] = {"records": [rec({"monthly_total_yen": 280000})]}
        cur["starting_salary_doctor"] = {"records": [rec({"monthly_total_yen": 400000}, "unknown")]}
        prev["starting_salary_doctor"] = {"records": [rec({"base_salary_yen": 350000})]}
        profiles = {**PROFILES, "A": profile("A", "配属A")}
        profiles["A"]["basic_information"]["employee_count"] = {"records": [rec(200, "unknown")]}
        return bv.build_rows(profiles, [{"recruitment_year": 2028, "publishing_company_id": "P",
                                        "application_slots": [cur, prev, slot(2027, ["A"], name="前年だけ")]}])

    def modes(self):
        built = self.built()
        return {"11": built, **built[0].variants}

    def test_four_priority_combinations_and_details(self):
        expected = {"11": (250000, "前"), "01": (300000, "非+"),
                    "10": (250000, "前"), "00": (None, "")}
        for mode, (rows, groups, _) in self.modes().items():
            c = rows[0][COL["学士初任給"]]
            self.assertEqual((c[1], c[2]), expected[mode])
            cd = groups[0].get(str(COL["学士初任給"]))
            candidates = cd[0] if cd else []
            self.assertEqual(sum(c[4] for c in candidates), int(c[1] is not None))
            if mode[0] == "0":
                self.assertTrue(all(c[1] != 2 for c in candidates))
            if mode[1] == "0":
                self.assertTrue(all(c[2] == "公" for c in candidates))
                self.assertEqual(rows[0][COL["従業員数"]][0], "—")

    def test_max_salary_recomputed_after_exclusion(self):
        for mode, (rows, groups, _) in self.modes().items():
            expected = 350000 if mode[0] == "1" else 400000 if mode[1] == "1" else 280000
            self.assertEqual(rows[0][COL["初任給"]][1], expected)
            self.assertEqual(rows[0][COL["初任給"]][4], "修" if mode == "00" else "博")
            self.assertTrue(groups[0][str(COL["初任給"])][0][0][4])

    def test_date_cells_and_candidates_follow_mode(self):
        for mode, (rows, groups, _) in self.modes().items():
            c = rows[0][COL["最初の締切"]]
            self.assertEqual(c[0], "27/3/1" if mode[0] == "1" else "28/4/1" if mode[1] == "1" else "—")
            self.assertEqual(len(c) == 6, mode[0] == "1")
            cd = groups[0].get(str(COL["最初の締切"]))
            if mode[0] == "0":
                self.assertTrue(all(c[1] != 2 for c in cd[0]) if cd else True)

    def test_previous_only_rows_are_hidden_by_render(self):
        built = self.built()
        html = bv.build_html(*built)
        condition = re.search(r"const available=D.rows.filter\((.*?)\);", html)[1]
        script = "const NC=%d,D={rows:%s};for(const previous of [true,false]){const view={previous};console.log(D.rows.filter(%s).length)}" % (
            len(bv.COLUMNS), json.dumps(built[0]), condition)
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
        self.assertEqual(result.stdout.split(), ["2", "1"])

    def test_payload_deltas_reconstruct_cells_and_details(self):
        built = self.built()
        data = json.loads(re.search(r'<script id="data" type="application/json">(.*?)</script>',
                                   bv.build_html(*built), re.S)[1])
        for mode, values in self.modes().items():
            rows, groups, companies = copy.deepcopy(values)
            bv.unify_decimals(rows, groups, companies)
            patch = data["variants"].get(mode, {}).get("rows", {})
            for i, r in enumerate(rows):
                actual = list(data["rows"][i])
                for j, c in patch.get(str(i), {}).items():
                    actual[int(j)] = c
                self.assertEqual(actual[:len(bv.COLUMNS)], r[:len(bv.COLUMNS)])
            for field, expected in (("groups", dict(enumerate(groups))), ("companies", companies)):
                delta = data["variants"].get(mode, {}).get(field, {})
                for k, store in expected.items():
                    base = data[field][k] if field == "groups" else data[field].get(k, {})
                    actual = copy.deepcopy({**base, **delta.get(str(k), {})})
                    actual = {k: cd for k, cd in actual.items() if cd is not None}
                    for cd in actual.values():
                        for c in cd[0]:
                            c[3] = data["urls"][c[3]] if c[3] >= 0 else ""
                        for n in cd[1]:
                            n[1] = data["notes"][n[1]]
                    self.assertEqual(actual, store)
        self.assertNotIn("11", data["variants"])

    def test_expanded_degree_hides_monthly_column(self):
        html = bv.build_html(*self.built())
        expression = re.search(r"const shown=i=>\{(.*?)\};", html)[1]
        script = "const D={fold:%s},fold={e:true,d:[false,false,true]};const shown=i=>{%s};console.log(JSON.stringify(D.fold.map((_,i)=>shown(i))))" % (
            json.dumps([bv.fold_role(c) for c in bv.COLUMNS]), expression)
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
        shown = json.loads(result.stdout)
        self.assertFalse(shown[COL["博士初任給"]])
        self.assertTrue(shown[COL["博士基本給"]])
        self.assertTrue(shown[COL["修士初任給"]])
        self.assertIn("DEGREE_NAMES.indexOf(name)", html)  # 表示中のグループ見出しに閉じる操作がある

    def test_degree_switch_lives_in_the_column_heading_and_the_panel_not_the_toolbar(self):
        html = bv.build_html(*self.built())
        toolbar = re.search(r'<div class="toolbar".*?<div class="layout"', html, re.S)[0]
        for gone in ("degree-seg", "data-degree", "初任給", "cols-btn", "cols-menu", "表示列", "toggle-all-btn"):
            self.assertNotIn(gone, toolbar)
        self.assertNotIn("segBtns", html)
        self.assertNotIn("function degreeButton", html)
        self.assertIn("見出しで選んだ学位", bv.column_descriptions()["初任給"]["short"])  # 説明の文言は Python 側（既存仕様）
        # 見出し2行目（単位の枠）のセレクトと、右パネル KPI のセレクトは同じ部品。view.degree と同期し、操作は伝播させない
        self.assertIn("function degreeSelect(cls){", html)
        self.assertIn("u2.append(degreeSelect('degree-select'),el('span','万円'))", html)
        self.assertIn("lab.append(el('span',n));if(n==='初任給')lab.append(degreeSelect('panel-degree-select'))", html)
        self.assertIn("s.onchange=()=>setDegree(s.value)", html)
        self.assertIn("['click','mousedown','pointerdown','keydown','dblclick'].forEach(t=>s.addEventListener(t,e=>e.stopPropagation()))", html)
        self.assertIn("[...DEGREE_NAMES,'最大'].forEach(d=>{const o=el('option',d)", html)
        self.assertNotIn("label+' ('+view.degree+')'", html)  # 1行目は「初任給」だけ。学位は2行目のセレクト
        self.assertIn(".degree-select,.panel-degree-select{height:20px;", bv.STYLES)
        self.assertIn("font-size:11px", re.search(r"\.degree-select,\.panel-degree-select\{[^}]*\}", bv.STYLES)[0])

    @unittest.skipUnless(shutil.which("node"), "node is required for JS checks")
    def test_degree_switch_changes_the_summary_column_and_the_panel_value(self):
        built = self.built()
        html = bv.build_html(*built)
        fn = re.search(r"function applyDegree\(\)\{[^\n]+\}", html)[0]
        rows = built[0]
        m = COL["初任給"]
        for degree in ("学士", "修士", "博士", "最大"):
            script = ("const D={columns:%s,rows:%s},view={degree:%s},CI=n=>D.columns.indexOf(n);D.rows.forEach(r=>{r.maxCell=r[%d]});%s;"
                      "applyDegree();console.log(JSON.stringify(D.rows[0][%d]))"
                      % (json.dumps(bv.COLUMNS, ensure_ascii=False), json.dumps(rows, ensure_ascii=False),
                         json.dumps(degree, ensure_ascii=False), m, fn, m))
            out = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
            self.assertEqual(out, rows[0][m] if degree == "最大" else rows[0][COL[degree + "初任給"]])
        # 学位の切替は displayRows（行・会社行・キャッシュの作り直し）を通さず、要約列の <td> だけ差し替える
        body = html.split("function setDegree(d){", 1)[1].split("const SHT=", 1)[0]
        self.assertNotIn("displayRows()", body)
        self.assertNotIn("rowCache.clear()", body)
        self.assertIn("tr.replaceChild(buildCell(r,m,tr),tr.cells[pos])", body)

    def test_shift_switch_is_page_wide_in_toolbar(self):
        cur = slot(2028, ["A"])
        prev = slot(2027, ["A"], windows=[window("official", "2027-04-01", opens=["2027-03-01"])])
        built = bv.build_rows(PROFILES, [{"recruitment_year": 2028, "publishing_company_id": "P",
                                         "application_slots": [cur, prev]}])
        shifted_columns = {bv.COLUMNS[i] for r in built[0] for i, c in enumerate(r[:-1]) if len(c) > 5}
        self.assertEqual(shifted_columns, {"最初の募集開始", "最初の締切"})
        self.assertTrue(all(bv.header_path(c) == ["日程"] for c in shifted_columns))
        html = bv.build_html(*built)
        toolbar = re.search(r'<div class="toolbar".*?<div class="layout"', html, re.S)[0]
        self.assertIn('id="shift"', toolbar)
        self.assertIn('id="shift-wrap"', toolbar)
        self.assertIn('title="前年度の募集枠の行と値を表示"', toolbar)
        self.assertIn("document.getElementById('shift-wrap').hidden=!view.previous", html)
        self.assertIn("shx.onchange=()=>setView(()=>{view.shift=shx.checked})", html)
        self.assertNotIn("shiftToggle", html)
        self.assertNotIn("header-shift", html)
        self.assertIn("右パネルも同じ日程", html)

    def test_panel_window_dates_shift_independently(self):
        html = bv.build_html(*self.built())
        fn = re.search(r"function windowDate\(w,k\)\{[^\n]+\}", html)[0]
        script = """
let shiftOn=false;
%s
const w={open:'後日案内',open1:'後日案内',deadline:'27/4/1',deadline1:'28/4/1'};
const off=['open','deadline'].map(k=>windowDate(w,k));shiftOn=true;
const on=['open','deadline'].map(k=>windowDate(w,k));
console.log(JSON.stringify({off,on,onlyDeadline:windowDate({deadline:'27/5/1',deadline1:'28/5/1'},'deadline'),
 current:windowDate({open:'28/3/1'},'open'),missing:windowDate({},'deadline')}));
""" % fn
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout), {
            "off": [["後日案内", False], ["27/4/1", False]],
            "on": [["後日案内", False], ["28/4/1", True]],
            "onlyDeadline": ["28/5/1", True], "current": ["28/3/1", False], "missing": [None, False]})
        self.assertIn("[['開始','open'],['締切','deadline']]", html)
        self.assertIn("const [t,on]=windowDate(w,k)", html)
        self.assertIn("v.append(valNode(c))", html)
        self.assertIn("v.append(vnode(c))", html)

    def test_official_filter_inherits_window_source(self):
        w = window("official", "2028-03-01")
        del w["application_deadline_date"]["records"][0]["source"]
        self.assertEqual(len(bv.official_records(w)["application_deadline_date"]["records"]), 1)
        w["source"]["kind"] = "unknown"
        self.assertEqual(bv.official_records({"records": [w]})["records"], [])


class EvidencePopupTest(unittest.TestCase):
    def built(self, sl=None):
        return bv.build_rows(PROFILES, [{"recruitment_year": 2028, "publishing_company_id": "P",
                                        "application_slots": [sl or slot(2027, ["A"], [(307000, "official")])]}])

    def html(self):
        return bv.build_html(*self.built())

    def node(self, script):
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
        return json.loads(result.stdout)

    def test_salary_evidence_keeps_named_kind_degree_and_breakdown(self):
        sl = slot(2027, ["A"])
        sl["starting_salary"] = {"records": [rec({"monthly_total_yen": 307000, "base_salary_yen": 250000,
                                                 "fixed_overtime_yen": 57000, "fixed_overtime_hours": 20})]}
        rows, groups, companies = self.built(sl)
        metadata = groups[0][str(COL["学士初任給"])][0][0][7]
        self.assertEqual(metadata, {"degree": "学士", "salary_kind": "monthly_total", "monthly_total_yen": 307000,
                                    "base_salary_yen": 250000, "fixed_overtime_yen": 57000, "fixed_overtime_hours": 20})
        self.assertEqual(groups[0][str(COL["初任給"])][0][0][7], metadata)
        self.assertEqual(groups[0][str(COL["学士固定残業代"])][0][0][7], metadata)
        payload = json.loads(re.search(r'<script id="data" type="application/json">(.*?)</script>',
                                      bv.build_html(rows, groups, companies), re.S)[1])
        self.assertEqual(payload["groups"][0][str(COL["学士初任給"])][0][0][7], metadata)

    def test_base_only_and_missing_breakdown_are_not_invented(self):
        sl = slot(2027, ["A"])
        sl["starting_salary"] = {"records": [rec({"base_salary_yen": 408500})]}
        metadata = self.built(sl)[1][0][str(COL["学士初任給"])][0][0][7]
        self.assertEqual(metadata["salary_kind"], "base_only")
        self.assertIsNone(metadata["monthly_total_yen"])
        self.assertIsNone(metadata["fixed_overtime_yen"])
        self.assertIsNone(metadata["fixed_overtime_hours"])
        # 企業指標には応募枠の年度や推測した測定年を付けない。
        candidate = bv.profile_details(PROFILES["A"])[COL["従業員数"]][0][0]
        self.assertEqual((candidate[1], candidate[7]), (0, {}))

    def test_shifted_date_keeps_sourced_date_and_retrieval(self):
        w = window("official", "2027-03-15")
        w["application_deadline_date"]["records"][0]["retrieval"] = {
            "method": "host_fetch", "fetched_at": "2026-10-11T00:00:00Z"}
        candidate = self.built(slot(2027, ["A"], windows=[w]))[1][0][str(COL["最初の締切"])][0][0]
        self.assertEqual(candidate[6], "28/3/15")
        self.assertIn("27/3/15", candidate[0])
        self.assertIn("取得 2026-10-11", candidate[0])
        self.assertEqual(candidate[7], {"sourced_date": "27/3/15", "retrieval": "取得 2026-10-11", "end": "2027-03-15", "end1": "2028-03-15"})  # 募集回の終端日も持つ（締切済みの除外で使う）
        html = self.html()
        self.assertIn("予想 ", html)
        self.assertIn("を+1年・未確定", html)
        self.assertNotIn("li.append(el('span','採用'", html)

    def test_popup_structure_and_slot_remote_removal(self):
        html = self.html()
        self.assertIn("p.before(h)", html)  # 固定ヘッダーはスクロール本文の兄弟
        self.assertIn("#pop .pb{min-height:0;overflow:auto", html)
        self.assertIn("new ResizeObserver(()=>{measureNotes();placePop()}).observe(pop)", html)
        self.assertIn("pop.addEventListener('toggle',()=>{measureNotes();placePop()},true)", html)
        self.assertIn("document.addEventListener('scroll'", html)
        self.assertIn("max-height:calc(100dvh - 16px)", html)
        self.assertIn("['値','対象','種類','出典']", html)
        self.assertIn("定義 ▸", html)
        self.assertIn("width:500px;max-width:calc(100vw - 16px)", html)
        for obsolete in ("function slotPop", "function selectionPop", "function evidenceGrid", "function otherRecords",
                         "#pop .shown", "#pop .egrid", "sel-evidence", "表示した結果"):
            self.assertNotIn(obsolete, html)
        blocks = html.split("function metricBlocks", 1)[1].split("function cellPop", 1)[0]
        self.assertNotIn("リモート", blocks)
        self.assertIn("blocks.forEach(b=>renderMetricBlock(p,b))", html)
        self.assertIn("if(j===5)", html)
        self.assertIn("if(record.chosen)line.append(el('span','✓ ','chk-mark'))", html)  # 採用レコードはチェック印＋淡い背景
        self.assertIn("#pop .record-table tr.chosen td{background:var(--accent-soft)}", html)
        self.assertIn("el('span','↗','src-arrow')", html)  # 出典リンクの外部リンク記号（切れないよう別の要素）
        self.assertIn("el('span',u.hostname.replace(/^www\\./,''),'src-host')", html)
        self.assertNotIn("record.chosen?'● '", html)
        self.assertNotIn("リモート", bv.column_descriptions()["応募枠"]["short"])
        self.assertNotIn("リモート", str(bv.column_descriptions()["応募枠"]["definition"]))
        self.assertNotIn("remote", self.built()[1][0])
        self.assertIn("リモート制度", bv.COLUMNS)
        self.assertIn("売上が一番目に大きい", bv.column_descriptions()["業種1位"]["short"])

    def test_header_definition_is_inline_and_opens_below_title(self):
        fn = self.html().split("function popHead", 1)[1].split("// 列ラベル", 1)[0]
        result = self.node("""
class Element {
 constructor(tag,text,cls){this.tag=tag;this.textContent=text;this.cls=cls;this.children=[];this.attrs={}}
 append(...xs){this.children.push(...xs)}
 before(e){this.header=e}
 setAttribute(k,v){this.attrs[k]=v}
}
const el=(...args)=>new Element(...args),pop=el('div');let placed=0;
const placePop=()=>placed++,closePop=()=>{};
function popHead%s
const p=el('div');popHead(p,'初任給','会社 ・ 枠',['定義本文']);
const t=p.header.children[0],row=t.children[1],button=row.children[1],definition=t.children[2];
const initial={context:t.children[0].textContent,title:row.children[0].textContent,
 rowClass:row.cls,button:button.textContent,hidden:definition.hidden,expanded:button.attrs['aria-expanded']};
button.onclick();const opened={hidden:definition.hidden,expanded:button.attrs['aria-expanded'],text:definition.children[0].textContent};
button.onclick();const closed=definition.hidden;
const plain=el('div');popHead(plain,'列ラベル');
console.log(JSON.stringify({initial,opened,closed,placed,plainCount:plain.header.children[0].children[0].children.length}));
""" % fn)
        self.assertEqual(result["initial"], {"context": "会社 ・ 枠", "title": "初任給", "rowClass": "title-row",
                                             "button": "定義 ▸", "hidden": True, "expanded": "false"})
        self.assertEqual(result["opened"], {"hidden": False, "expanded": "true", "text": "定義本文"})
        self.assertTrue(result["closed"])
        self.assertEqual((result["placed"], result["plainCount"]), (2, 1))

    def test_notes_measure_rendered_lines_and_toggle_without_text_heuristics(self):
        html = self.html()
        fn = html.split("function measureNotes", 1)[1].split("function selectionTypes", 1)[0]
        result = self.node("""
const el=()=>({setAttribute(k,v){this[k]=v},remove(){this.parent.button=null}});
let placed=0;const placePop=()=>placed++,getComputedStyle=()=>({lineHeight:'20px'});
function note(height,width=200){const classes=new Set(),parent={button:null,querySelector(){return this.button}};
 return {dataset:{},parentElement:parent,height,width,
 classList:{remove(c){classes.delete(c)},toggle(c,on){on?classes.add(c):classes.delete(c)},contains(c){return classes.has(c)}},
 getBoundingClientRect(){return {width:this.width,height:this.width?(classes.has('clamped')?40:this.height):0}},
 after(button){parent.button=button;button.parent=parent}}}
// 同じ文字数でも実測が違えば異なる扱い。非表示ブロックは幅0。
const short=note(40),long=note(60),hidden=note(80,0),notes=[short,long,hidden];
const pop={querySelectorAll(){return notes}};
function measureNotes%s
measureNotes();const initial={shortButton:!!short.parentElement.button,longClamped:long.classList.contains('clamped'),
 label:long.parentElement.button.textContent,hiddenMeasured:!!hidden.dataset.measuredWidth};
long.parentElement.button.onclick();const opened={clamped:long.classList.contains('clamped'),label:long.parentElement.button.textContent};
measureNotes();const staysOpen=!long.classList.contains('clamped');long.parentElement.button.onclick();
const closed={clamped:long.classList.contains('clamped'),label:long.parentElement.button.textContent};
hidden.width=200;measureNotes();const newlyVisible=hidden.classList.contains('clamped');
long.width=300;long.height=40;short.width=100;short.height=60;measureNotes();
console.log(JSON.stringify({initial,opened,staysOpen,closed,newlyVisible,placed,
 resizedShort:short.classList.contains('clamped'),resizedLongButton:!!long.parentElement.button}));
""" % fn)
        self.assertEqual(result["initial"], {"shortButton": False, "longClamped": True, "label": "続き ▸", "hiddenMeasured": False})
        self.assertEqual(result["opened"], {"clamped": False, "label": "閉じる ▴"})
        self.assertEqual(result["closed"], {"clamped": True, "label": "続き ▸"})
        self.assertTrue(result["staysOpen"])
        self.assertTrue(result["newlyVisible"])
        self.assertTrue(result["resizedShort"])
        self.assertFalse(result["resizedLongButton"])
        self.assertEqual(result["placed"], 2)
        self.assertIn("pop.hidden=false;measureNotes();placePop()", html)
        self.assertIn("-webkit-line-clamp:2", html)

    def test_target_words_use_case_year_not_calendar_year(self):
        fn = re.search(r"function targetOf\(r,y\)\{[^\n]+\}", self.html())[0]
        grad = re.search(r"const gradYear=[^\n]+", self.html())[0]
        result = self.node("const NC=0,r=[{slot:{ry:2028}}];" + grad + fn +
                           ";console.log(JSON.stringify([0,1,2].map(y=>targetOf(r,y))))")
        self.assertEqual(result, ["", "28卒", "27卒・前年度"])

    def test_selection_focus_is_the_clicked_types_and_empty_title_is_not_used(self):
        html = self.html()
        fn = html.split("function selectionTypes", 1)[1].split("function metricBlockData", 1)[0]
        script = "const D=%s,CI=n=>D.columns.indexOf(n);const r=D.columns.map(()=>['—']);%s;" % (
            json.dumps({"columns": bv.COLUMNS, "fold": [bv.fold_role(c) for c in bv.COLUMNS]}),
            "function selectionTypes" + fn)
        result = self.node(script + "const empty=selectionTypes(r,CI('選考'));r[CI('ケース')]=['○'];r[CI('ES')]=['○'];"
                           "console.log(JSON.stringify({empty,rare:selectionTypes(r,CI('選考')),es:selectionTypes(r,CI('ES'))}))")
        self.assertEqual(result, {"empty": [], "rare": ["ケース"], "es": ["ES"]})
        self.assertIn("popHead(p,selection?'選考':blocks[0].name", html)
        self.assertNotIn("D.full[i]+'：'+", html)
        self.assertIn("b.collapsed=focus.length?!focus.includes(n):j>0", html)
        self.assertIn("names=['工程',...D.columns.filter", html)

    def block_data(self, built, expression, shift=False):
        html = bv.build_html(*built)
        payload = json.loads(re.search(r'<script id="data" type="application/json">(.*?)</script>', html, re.S)[1])
        functions = html.split("const SOURCE_WORDS=", 1)[1].split("function cellPop", 1)[0]
        cell_detail = html.split("function cellDetail", 1)[1].split("function safeUrl", 1)[0]
        return self.node("const D=" + json.dumps(payload, ensure_ascii=False) + ";const NC=D.columns.length,r=D.rows[0],"
                         "CI=n=>D.columns.indexOf(n),unitOf=i=>{const m=/（(.+)）$/.exec(D.full[i]);return m?m[1]:''},"
                         "view={degree:'学士'},shiftOn=" + str(shift).lower() + ";"
                         "const sv=c=>shiftOn&&c[5]?c[5]:null,txt=c=>(sv(c)||c)[0];"
                         "function cellDetail" + cell_detail + "const SOURCE_WORDS=" + functions +
                         ";console.log(JSON.stringify(" + expression + "))")

    def test_common_block_salary_notes_and_company_target(self):
        sl = slot(2027, ["A"])
        sl["starting_salary"] = {"records": [rec({"base_salary_yen": 307000})], "note": "前年の記録"}
        built = self.built(sl)
        salary, company = self.block_data(built, "[metricBlocks(r,CI('初任給'))[0],metricBlocks(r,CI('従業員数'))[0]]")
        self.assertEqual(salary["shown"], "30.7 万円/月")
        self.assertEqual(salary["target"], "27卒・前年度")
        self.assertEqual(salary["records"][0]["value"], "30.7 万円/月")
        self.assertEqual(salary["records"][0]["kind"], "公式")
        self.assertTrue(salary["records"][0]["chosen"])
        self.assertIn("基本給のみ", salary["records"][0]["extra"][0])
        self.assertIn("記載なし", salary["records"][0]["extra"][1])
        self.assertEqual(salary["notes"], [["27卒・前年度について", "前年の記録"]])
        self.assertEqual(company["target"], "")
        self.assertEqual(company["records"][0]["target"], "")
        self.assertEqual(company["records"][0]["value"], "100 人")
        current_slot = slot(2028, ["A"])
        current_slot["starting_salary"] = {"records": [rec({"base_salary_yen": 307000})], "note": "当年の記録"}
        current = self.block_data(self.built(current_slot), "metricBlocks(r,CI('初任給'))[0]")
        self.assertEqual(current["notes"], [["28卒について", "当年の記録"]])
        # 基本給・固定残業代・時間のすべてが「記載なし」なら、冗長な内訳の行は出さない（1つでも値があれば出す）
        total_only = slot(2027, ["A"])
        total_only["starting_salary"] = {"records": [rec({"monthly_total_yen": 307000})]}
        block = self.block_data(self.built(total_only), "metricBlocks(r,CI('初任給'))[0]")
        self.assertEqual(block["records"][0]["extra"], [])
        with_overtime = slot(2027, ["A"])
        with_overtime["starting_salary"] = {"records": [rec({"monthly_total_yen": 307000, "fixed_overtime_yen": 57000})]}
        block = self.block_data(self.built(with_overtime), "metricBlocks(r,CI('初任給'))[0]")
        self.assertEqual(len(block["records"][0]["extra"]), 2)

    def test_common_date_rows_are_sourced_even_when_shown_value_is_prediction(self):
        w = window("official", "2027-03-15")
        w["window_name"] = "春募集"
        w["application_deadline_date"]["records"][0]["retrieval"] = {
            "method": "host_fetch", "fetched_at": "2026-10-11T00:00:00Z"}
        built = self.built(slot(2027, ["A"], windows=[w]))
        block = self.block_data(built, "metricBlocks(r,CI('最初の締切'))[0]", shift=True)
        self.assertEqual(block["shown"], "予想 28/3/15（27/3/15 を+1年・未確定）")
        self.assertEqual(block["records"][0]["value"], "27/3/15")
        self.assertEqual(block["records"][0]["extra"], ["募集回：春募集", "取得 2026-10-11"])
        later = {"source": {"kind": "official", "url": "u"}, "window_name": "夏募集",
                 "application_deadline_date": {"announced_later": {
                     "source": {"kind": "official", "url": "u"},
                     "retrieval": {"method": "host_fetch", "fetched_at": "2026-10-11T00:00:00Z"}}}}
        block = self.block_data(self.built(slot(2027, ["A"], windows=[later])),
                                "metricBlocks(r,CI('最初の締切'))[0]", shift=True)
        self.assertEqual(block["shown"], "後日案内")
        self.assertEqual(block["records"][0]["value"], "後日案内")
        self.assertTrue(block["records"][0]["chosen"])

    def test_selection_blocks_keep_process_records_and_clicked_type_first(self):
        sl = slot(2027, ["A"])
        sl["selection_process"] = {
            "process": {"records": [rec({"stages": [{"steps": [{"label": "ES"}]},
                                                   {"steps": [{"label": "ケース面接"}]}]})], "note": "工程の補足"},
            "has_case_interview": {"records": [rec(True), rec(False, "unofficial")], "note": "ケースの補足"}}
        blocks = self.block_data(self.built(sl), "metricBlocks(r,CI('ケース'))")
        self.assertEqual(len(blocks), 11)
        self.assertEqual(blocks[0]["name"], "ケース面接")
        self.assertFalse(blocks[0]["collapsed"])
        self.assertEqual(blocks[0]["shown"], "あり")
        self.assertEqual([r["value"] for r in blocks[0]["records"]], ["あり", "なし"])
        self.assertTrue(all(b["collapsed"] for b in blocks[1:]))
        process = next(b for b in blocks if b["name"] == "選考工程")
        self.assertEqual(process["shown"], "ES → ケース面接")
        self.assertEqual(process["records"][0]["value"], "ES → ケース面接")
        self.assertEqual(process["notes"], [["工程 27卒・前年度について", "工程の補足"]])
        self.assertEqual(next(b for b in blocks if b["name"] == "ES提出")["shown"], "—（記録なし）")

    def test_shared_renderer_keeps_five_rows_and_collapses_remainder(self):
        fn = self.html().split("function renderMetricBlock", 1)[1].split("function selectionTypes", 1)[0]
        result = self.node("""
class Element {
 constructor(tag,text,cls){this.tag=tag;this.text=text;this.cls=cls;this.children=[]}
 append(...xs){this.children.push(...xs)}
 cloneNode(deep){const e=new Element(this.tag,this.text,this.cls);if(deep)e.children=this.children.map(x=>x.cloneNode(true));return e}
}
const el=(tag,text,cls)=>new Element(tag,text,cls),sourceLink=url=>el('a',url);
function renderMetricBlock%s
const p=el('div'),record={value:'値',target:'28卒',kind:'公式',url:'https://example.org',extra:['基本給 記載なし','固定残業代 記載なし']};
renderMetricBlock(p,{name:'指標',shown:'値',target:'',records:Array.from({length:8},(_,j)=>({...record,chosen:j===0})),notes:[['対象年度','本文']]});
const walk=(e,tag)=>[...(e.tag===tag?[e]:[]),...e.children.flatMap(c=>typeof c==='string'?[]:walk(c,tag))];
const tables=walk(p,'table'),details=walk(p,'details'),chosen=walk(p,'tr').filter(e=>e.cls==='chosen');
const empty=el('div');renderMetricBlock(empty,{name:'指標',shown:'—（記録なし）',target:'',records:[],notes:[],collapsed:true});
const merged=el('div');renderMetricBlock(merged,{name:'応募枠',shown:'ビジネス職',target:'28卒',heading:true,merged:true,records:[],notes:[]});
console.log(JSON.stringify({rows:tables.map(t=>walk(t,'tbody')[0].children.length),headers:tables.map(t=>walk(t,'th').map(x=>x.text)),
 summary:walk(details[0],'summary')[0].text,chosen:chosen.length,mark:chosen[0].children[0].children[0].children.map(x=>typeof x==='string'?x:x.text).join(''),
 headings:walk(p,'h3').map(e=>e.text),extra:walk(p,'div').filter(e=>e.cls==='record-extra')[0].text,emptyTag:empty.children[0].tag,emptyValue:walk(empty,'td')[0].text,
 displayed:walk(p,'div').filter(e=>e.cls==='displayed').length,mergedHeadings:walk(merged,'h3').map(e=>e.text),
 mergedDisplayed:walk(merged,'div').filter(e=>e.cls==='displayed').length}));
""" % fn)
        self.assertEqual(result["headings"], [])
        self.assertEqual(result["rows"], [5, 3])
        self.assertEqual(result["headers"], [["値", "対象", "種類", "出典"]] * 2)
        self.assertEqual(result["summary"], "ほか 3件 ▸")
        self.assertEqual((result["chosen"], result["mark"]), (1, "✓ 値"))
        self.assertEqual(result["extra"], "基本給 記載なし・固定残業代 記載なし")
        self.assertEqual((result["emptyTag"], result["emptyValue"]), ("details", "—（記録なし）"))
        self.assertEqual(result["displayed"], 1)
        # 統合行の枠は見出しに年度を含め、「表示中」を重ねて出さない
        self.assertEqual(result["mergedHeadings"], ["応募枠：ビジネス職（28卒）"])
        self.assertEqual(result["mergedDisplayed"], 0)

    def test_inventory_uses_same_block_with_formal_names_and_assignment_only(self):
        sl = slot(2027, ["A", "missing-profile"], name="正式なコース")
        case = {"recruitment_year": 2028, "publishing_company_id": "P", "application_slots": [sl],
                "application_slot_inventory": {"records": [
                    {"application_year": 2027, "slot_name": "正式なコース", "source": {"kind": "official", "url": "https://example.org"}},
                    {"application_year": 2028, "slot_name": "正式なコース", "source": {"kind": "unofficial", "url": "https://other.example"}}],
                    "note": "収録の理由"}}
        block = self.block_data(bv.build_rows(PROFILES, [case]), "metricBlocks(r,CI('応募枠'))[0]")
        self.assertEqual([r["target"] for r in block["records"]], ["27卒・前年度", "28卒"])
        self.assertEqual(block["target"], "27卒・前年度")
        self.assertEqual([r["value"] for r in block["records"]], ["正式なコース", "正式なコース"])
        self.assertEqual([r["chosen"] for r in block["records"]], [True, False])
        self.assertEqual(block["extra"], "配属先：配属A、missing-profile")
        self.assertEqual(block["notes"], [["応募枠の収録について", "収録の理由"]])
        self.assertNotIn("remote", str(block))

    def test_viewport_clamp_content_resize_and_out_of_view_anchor(self):
        fn = self.html().split("function placePop(){", 1)[1].split("function closePop", 1)[0]
        result = self.node("""
let innerWidth=1440,innerHeight=720,closed=0;
let rect={left:1430,right:1460,top:650,bottom:670};
const pop={hidden:false,offsetWidth:420,offsetHeight:704,style:{}},
 popAnchor={isConnected:true,getBoundingClientRect(){return rect},closest(){return null}};
function narrow(){return false}function closePop(){closed++;pop.hidden=true}
function placePop(){%s
placePop();const first={...pop.style};pop.offsetHeight=350;placePop();const changed={...pop.style};
rect={left:0,right:40,top:721,bottom:740};placePop();
console.log(JSON.stringify({first,changed,closed}));
""" % fn)
        self.assertEqual(result, {"first": {"left": "1012px", "top": "8px"},
                                  "changed": {"left": "1012px", "top": "296px"}, "closed": 1})

    def test_row_cache_reuses_nodes_and_preserves_selection_column(self):
        html = self.html()
        select = html.split("function selectRow(tr){", 1)[1].split("const hd=", 1)[0]
        render = html.split("function render(){", 1)[1].split("function buildRow", 1)[0]
        result = self.node(r"""
const NC=2,a=[["A",2],["a",0],{slot:{prev:false}}],b=[["B",1],["b",0],{slot:{prev:false}}];
a.hay='a';b.hay='b';const D={rows:[a,b],built_at:'test'},view={previous:true};
let selected=a,selCol=1,selTd=null,selTr=null,sortCol=-1,sortDir=1,query='',industry='',builds=0;
const rowCache=new Map(),info={},visPos=[0,1],tb={rows:[],ops:[],get children(){return this.rows},removeChild(x){this.ops.push(['rm',x]);this.rows.splice(this.rows.indexOf(x),1)},
 insertBefore(x,ref){this.ops.push(['ins',x]);const i=this.rows.indexOf(x);if(i>=0)this.rows.splice(i,1);const k=ref?this.rows.indexOf(ref):-1;if(k<0)this.rows.push(x);else this.rows.splice(k,0,x)},
 replaceChildren(...xs){this.ops.push(['all']);this.rows=xs}};
function closePop(){}function updateHeaderSort(){}function updateAllToggle(){}function updateDegreeSelects(){}function updateExcludePastToggles(){}function renderPanel(){}function narrow(){return false}
let hoverTr=null;function refreshHover(){} // 帯の描画は DOM が要るので、ここでは行の再利用・選択だけを見る
function groupRows(rows){return rows}const homeOf=new Map();function markRows(){}function applySpans(){}  // 会社行への収納・配属先セルの結合は別のテスト
function key(c){return c[1]}function cmp(a,b){return a-b}
function buildRow(r){builds++;return {r,cells:[0,1].map(()=>({classList:{values:new Set(),
 add(v){this.values.add(v)},remove(v){this.values.delete(v)}}})),removeAttribute(){delete this.className}}}
function selectRow(tr){%s
function render(){%s
render();const first=tb.rows[0];sortCol=0;render();const reused=tb.rows[1]===first;
query='b';render();const moved=selected===b&&selTd===tb.rows[0].cells[1]&&!first.cells[1].classList.values.has('selc');
query='';render();selCol=-1;selectRow(first);const noCell=selTd===null;
console.log(JSON.stringify({builds,reused,moved,noCell,oldRowUnselected:!tb.rows[0].className}));
""" % (select, render))
        self.assertEqual(result, {"builds": 2, "reused": True, "moved": True,
                                  "noCell": True, "oldRowUnselected": True})

    def test_cell_click_avoids_render_and_content_changes_invalidate_cache(self):
        html = self.html()
        handler = html.split("tr.onclick=e=>", 1)[1].split("visCols.forEach", 1)[0]
        self.assertNotIn("render();", handler)
        self.assertIn("closePop();", handler)
        self.assertIn("selectRow(sel);renderPanel();", handler)
        for begin, end in [("function setFold", "// --- 多段見出し"),
                           ("function displayRows", "function setView")]:
            self.assertIn("rowCache.clear()", html.split(begin, 1)[1].split(end, 1)[0])

    def test_popup_closes_on_pointer_leave_and_also_by_outside_click_esc_and_close_button(self):
        """マウスでアンカーとポップアップの両方から離れたら250ms後に閉じる。外側クリック・Esc・右上の × でも閉じる。"""
        html = self.html()
        self.assertIn("leaveTimer=setTimeout(closePop,250)", html)
        self.assertIn("anchor.addEventListener('pointerleave',leaveClose)", html)
        self.assertIn("pop.addEventListener('pointerleave',leaveClose)", html)
        self.assertIn("if(e.pointerType==='mouse')cancelLeave()", html)
        self.assertIn("if(e.pointerType!=='mouse'||narrow())return;", html)  # タッチ・スマホ幅では離脱で閉じない
        self.assertIn("if(!pop.hidden&&!pop.contains(e.target))closePop()", html)  # 外側クリック
        self.assertIn("if(e.key==='Escape'){if(!pop.hidden)closePop()", html)  # Esc
        self.assertIn("x.onclick=closePop", html)  # 右上の ×
        self.assertNotIn("popMode", html)

    @unittest.skipUnless(shutil.which("node"), "node is required for JS checks")
    def test_leave_close_timing_with_fake_timers(self):
        html = self.html()
        region = html.split("let popAnchor=null,leaveTimer=0;", 1)[1].split("// 本文のスクロールは独立。", 1)[0]
        close = "function closePop(){" + html.split("function closePop(){", 1)[1].split("function popHead", 1)[0]
        result = self.node("""
let now=0,timers=[],narrowNow=false;const setTimeout=(f,ms)=>{timers.push({f,at:now+ms,live:true});return timers.length},clearTimeout=id=>{if(timers[id-1])timers[id-1].live=false};
const advance=ms=>{now+=ms;timers.forEach(t=>{if(t.live&&t.at<=now){t.live=false;t.f()}})};
const narrow=()=>narrowNow,measureNotes=()=>{},placePop=()=>{};
const mk=()=>({listeners:{},addEventListener(k,f){this.listeners[k]=f},removeEventListener(k,f){if(this.listeners[k]===f)delete this.listeners[k]},
 replaceChildren(){},append(){},hidden:true});
const pop=mk(),el=()=>mk();let popAnchor=null,leaveTimer=0;
function cancelLeave(){clearTimeout(leaveTimer);leaveTimer=0}
%s
%s
const a=mk(),b=mk(),mouse={pointerType:'mouse'},touch={pointerType:'touch'};const log=[];
openPop(a,()=>{});log.push(['open',pop.hidden]);
a.listeners.pointerleave(mouse);advance(200);log.push(['before250',pop.hidden]);advance(60);log.push(['after250',pop.hidden]);
openPop(a,()=>{});a.listeners.pointerleave(mouse);advance(100);pop.listeners.pointerenter(mouse);advance(500);log.push(['intoPop',pop.hidden]);   // ポップアップへ移れば閉じない（出典リンクをクリックできる）
pop.listeners.pointerleave(mouse);advance(249);log.push(['popLeave249',pop.hidden]);advance(2);log.push(['popLeave251',pop.hidden]);
openPop(a,()=>{});a.listeners.pointerleave(mouse);advance(100);a.listeners.pointerenter(mouse);advance(500);log.push(['backToAnchor',pop.hidden]);       // アンカーに戻れば閉じない
openPop(a,()=>{});a.listeners.pointerleave(touch);advance(500);log.push(['touch',pop.hidden]);                                                        // タッチは離脱で閉じない
narrowNow=true;a.listeners.pointerleave(mouse);advance(500);log.push(['narrow',pop.hidden]);narrowNow=false;
a.listeners.pointerleave(mouse);closePop();advance(500);log.push(['closeCancels',pop.hidden,Object.keys(a.listeners).length]);                     // 閉じたあとはアンカーのリスナーも外れる
openPop(a,()=>{});openPop(b,()=>{});log.push(['switch',Object.keys(a.listeners).length,Object.keys(b.listeners).length]);                             // 別のアンカーに移ると、前のアンカーのリスナーは外す
console.log(JSON.stringify(log))
""" % (region, close))
        self.assertEqual(result, [["open", False], ["before250", False], ["after250", True], ["intoPop", False], ["popLeave249", False],
                                  ["popLeave251", True], ["backToAnchor", False], ["touch", False], ["narrow", False],
                                  ["closeCancels", True, 0], ["switch", 0, 2]])


@unittest.skipUnless(shutil.which("node"), "node is required for JS checks")
class CompanyCollapseTest(unittest.TestCase):
    """配属先ごとの会社行への収納・展開。ブラウザーの代わりに node で、実際の描画・会社行・ポップアップの関数に最小限の DOM を与えて確かめる。"""

    ALL_OPEN = "{getItem(){return '[\"P\",\"Q\",\"R\",\"T\",\"U\"]'},setItem(){}}"

    PROFILES = {**PROFILES, **{k: profile(k, "採用元" + k) for k in "FGQRTU"}, "S": profile("S", "株式会社採用元S")}

    @staticmethod
    def sal(name, yen=None, deadline=None, url="u", to="A"):
        sl = slot(2028, [to], name=name, windows=[window("official", deadline)] if deadline else ())
        if yen:
            sl["starting_salary"] = {"records": [{"value": {"monthly_total_yen": yen}, "source": {"kind": "official", "url": url}}]}
        return sl

    @staticmethod
    def case(pub, *slots):
        return {"recruitment_year": 2028, "publishing_company_id": pub, "application_slots": list(slots)}

    def built(self, *cases):
        with mock.patch.object(bv, "load_slot_short_names", return_value={}):
            return bv.build_rows(self.PROFILES, list(cases))

    def main_built(self):
        s = self.sal  # 配属先は採用元と同じ会社（P, Q, R, T, U の5つ）
        return self.built(
            self.case("P", s("甲", 300000, to="P"), s("乙", 250000, to="P"), s("丙", 350000, to="P")),
            self.case("Q", s("Q甲", 280000, to="Q"), s("Q乙", 400000, to="Q")),
            self.case("R", s("R甲", 270000, to="R")),
            self.case("T", s("T甲", to="T"), s("T乙", 220000, to="T")),
            self.case("U", s("U甲", deadline="2028-04-01", to="U"), s("U乙", deadline="2028-05-01", to="U")))

    def filter_built(self):
        s = self.sal  # 配属先は A だけ。甲コースと乙コースは月給の値・根拠が同じで、締切だけが違う（統合されない）
        return self.built(self.case("F", s("甲コース", 300000, "2028-04-01"), s("乙コース", 300000, "2028-05-01"),
                                    s("丙別枠", 350000)))

    def values_built(self):
        s = self.sal  # 配属先ごとに同じ月給の枠が2つ（G1:30 G2:20 G3:25）、月給が混ざる配属先（G4:30と10）、1行だけの配属先（G5:15）
        return self.built(
            self.case("F", s("G1a", 300000, "2028-04-01", to="G1"), s("G1b", 300000, "2028-05-01", to="G1")),
            self.case("G", s("G2a", 200000, "2028-04-01", to="G2"), s("G2b", 200000, "2028-05-01", to="G2")),
            self.case("Q", s("G3a", 250000, "2028-04-01", to="G3"), s("G3b", 250000, "2028-05-01", to="G3")),
            self.case("R", s("G4a", 300000, "2028-04-01", to="G4"), s("G4b", 100000, "2028-05-01", to="G4")),
            self.case("T", s("G5a", 150000, to="G5")))

    VALUES_OPEN = "{getItem(){return '[\"G1\",\"G2\",\"G3\",\"G4\"]'},setItem(){}}"

    def publishers_built(self, *pubs):
        s = self.sal  # 配属先は A だけ。採用元が複数（親会社の募集で子会社に配属される枠など）
        return self.built(*[self.case(p, s(p + "枠", 300000 + 10000 * i)) for i, p in enumerate(pubs)])

    def run_js(self, built, body, storage="{getItem(){return null},setItem(){}}"):
        html = bv.build_html(*built)
        payload = re.search(r'<script id="data" type="application/json">(.*?)</script>', html, re.S)[1]
        region = html[html.index("// --- 会社ごとの収納・展開 ---"):html.index("// --- 会社ごとの収納・展開ここまで ---")]
        cut = lambda text, start, end: text.split(start, 1)[1].split(end, 1)[0]
        pieces = {
            "__PAYLOAD__": payload, "__STORAGE__": storage, "__REGION__": region, "__BODY__": body,
            "__TEXT__": re.search(r"const text=r=>[^\n]+", html)[0],
            "__MK__": re.search(r"const MK=[^\n]+", html)[0], "__SHT__": re.search(r"const SHT=[^\n]+", html)[0],
            "__CHEV__": "const CHEV=" + cut(html, "const CHEV=", "// 値の印は"),
            "__VNODE__": re.search(r"function vnode\(c\)\{[^\n]+\}", html)[0],
            "__SELECT__": "function selectRow(tr){" + cut(html, "function selectRow(tr){", "const hd="),
            "__SORT__": "function key(c,i){" + cut(html, "function key(c,i){", "// --- 〃"),
            "__RENDER__": "function render(){" + cut(html, "function render(){", "function buildRow"),
            "__BUILD__": "function buildRow(r){" + cut(html, "function buildRow(r){", "// --- 会社ごとの収納・展開 ---"),
            "__CELL__": "function cellDetail" + cut(html, "function cellDetail", "function safeUrl"),
            "__POPUP__": "const SOURCE_WORDS=" + cut(html, "const SOURCE_WORDS=", "function renderNotes"),
        }
        script = r"""
const D=__PAYLOAD__;
const NC=D.columns.length,CI=n=>D.columns.indexOf(n),unitOf=i=>{const m=/（(.+)）$/.exec(D.full[i]);return m?m[1]:''};
let view={previous:true,unofficial:true,shift:false,degree:'学士'},shiftOn=false;
const sv=c=>shiftOn&&c[5]?c[5]:null,txt=c=>(sv(c)||c)[0],numeric=new Set(D.numeric),startCols=new Set();
__TEXT__
D.rows.forEach(r=>r.hay=text(r));
let lastFocus=null;
class N{constructor(t){this.tag=t;this.children=[];this.className='';this.attrs={};this.dataset={};this.s=new Set();
 this.classList={add:c=>this.s.add(c),remove:c=>this.s.delete(c),contains:c=>this.s.has(c)}}
 addEventListener(){}focus(){lastFocus=this}querySelector(s){return this.children.find(c=>'.'+c.className===s)||null}replaceChildren(...xs){this.children=xs}append(...xs){this.children.push(...xs)}prepend(...xs){this.children.unshift(...xs)}appendChild(x){this.children.push(x);return x}
 setAttribute(k,v){this.attrs[k]=v}removeAttribute(){this.className=''}get cells(){return this.children}}
const elements={},document={createElement:t=>new N(t),createTextNode:s=>({text:s}),createDocumentFragment:()=>({rows:[],appendChild(tr){this.rows.push(tr)}}),
 getElementById:id=>elements[id]||(elements[id]={scrollTop:0,scrollIntoView(){},attrs:{},setAttribute(k,v){this.attrs[k]=v}})};
function el(t,txt,cls){const e=document.createElement(t);if(txt!==undefined)e.textContent=txt;if(cls)e.className=cls;return e}
__CHEV__
__MK__
__SHT__
__VNODE__
const rowCache=new Map(),info={},visCols=D.columns.map((_,i)=>i),visPos=[...visCols],tb={rows:[],ops:[],get children(){return this.rows},removeChild(x){this.ops.push(['rm',x]);this.rows.splice(this.rows.indexOf(x),1)},
 insertBefore(x,ref){this.ops.push(['ins',x]);const i=this.rows.indexOf(x);if(i>=0)this.rows.splice(i,1);const k=ref?this.rows.indexOf(ref):-1;if(k<0)this.rows.push(x);else this.rows.splice(k,0,x)},
 replaceChildren(...xs){this.ops.push(['all']);this.rows=xs}};
let selected=null,selCol=-1,selTd=null,selTr=null,sortCol=-1,sortDir=1,query='',industry='',popups=[],panels=0;
function closePop(){}function updateHeaderSort(){}function updateAllToggle(){}function updateDegreeSelects(){}function updateExcludePastToggles(){}function renderPanel(){panels++}function narrow(){return false}
function panelTop(){}function requestAnimationFrame(f){f()}function rowAt(){return null}
let hoverTr=null;function refreshHover(){} // ホバーの帯は DOM が要るので、ここでは行・選択だけを見る
function openPop(anchor,build){popups.push([anchor,build])}function dittoSrc(){return -1}
const localStorage=__STORAGE__;
__REGION__
__CELL__
__POPUP__
__SELECT__
__SORT__
__RENDER__
__BUILD__
const shown=()=>tb.rows.map(tr=>[...rowCache].find(([r,t])=>t===tr)[0]);
const label=r=>(r[NC].members?'会社:':'')+r[1][0];
const btn=tr=>tr.children[0].children.filter(c=>c.className==='ct').map(c=>({className:c.className,textContent:c.children.map(x=>x.dataset.dir||x.textContent).join('')}));   // 配属先セルの開閉の表示（right=閉じている＋枠数／down=開いている。記号は SVG のシェブロン）
const clickCell=(i,col=0)=>{const tr=tb.rows[i],td=tr.children[col];td.cellIndex=col;tr.onclick({target:{closest:()=>td}})};
// 配属先の開閉は .ct ボタンだけ（detail===0 はキーボード由来の click）
const toggleBtn=(i,detail=1)=>{const b=tb.rows[i].children[0].children.find(c=>c.className==='ct');b.onclick({stopPropagation(){},detail})};
const c0=i=>{const td=tb.rows[i].children[0];return [td.rowSpan,!!td.hidden,btn(tb.rows[i]).map(b=>b.textContent)]};
__BODY__
"""
        for k in [k for k in pieces if k != "__BODY__"] + ["__BODY__"]:  # 本文は最後に置換する
            script = script.replace(k, pieces[k])
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr[-2000:])
        return json.loads(result.stdout)

    # --- 会社行のセル ---
    def test_cells_are_the_shared_value_or_a_comparable_summary_with_all_values_listed(self):
        out = self.run_js(self.main_built(), """
render();const rows=shown(),by=Object.fromEntries(rows.map(r=>[r[NC].p,r]));
const cell=(p,col)=>by[p][CI(col)];
const names=rows.filter(r=>r[NC].members).flatMap(r=>[0,1,NC-1].map(i=>r[i][0]));
console.log(JSON.stringify({labels:rows.map(label),
 P:{sal:cell('P','学士初任給'),assign:cell('P','配属先')[0],pub:cell('P','採用元')[0],emp:cell('P','従業員数')[0],slot:cell('P','応募枠')},
 U:{sal:cell('U','学士初任給')[0],deadline:cell('U','最初の締切')},T:cell('T','学士初任給'),
 noNotEqualInNames:!names.includes('≠'),
 rIsOriginalRow:rows.find(r=>r[NC].p==='R')===D.rows.find(r=>r[NC].p==='R')}))
""")
        self.assertEqual(out["labels"], ["会社:甲／乙／丙", "会社:Q甲／Q乙", "R甲", "会社:T甲／T乙", "会社:U甲／U乙"])
        self.assertEqual(out["P"]["sal"], ["25–35", 350000, "", "30／25／35", "", None, "range"])  # 数値列は 最小–最大。全文欄に値の一覧。並べ替えは最大値
        self.assertEqual(out["P"]["assign"], "採用元社")  # 全メンバーが同じ値ならその値
        self.assertEqual(out["P"]["pub"], "採用元社")
        self.assertEqual(out["P"]["emp"], "100")
        self.assertEqual(out["T"], ["22", 220000, "", "—／22", "", None, "more"])  # 値ありと値なしが混ざれば、その値に 〜（並べ替えもできる）
        self.assertEqual(out["U"]["sal"], "—")  # 全部「記録なし」ならそのまま
        self.assertEqual(out["U"]["deadline"][:2], ["28/4/1", "2028-04-01"])  # 日付は最も早い日
        self.assertEqual(out["U"]["deadline"][6], "more")  # 後ろに 〜 を添える
        self.assertEqual(out["P"]["slot"][0], "甲／乙／丙")
        self.assertTrue(out["noNotEqualInNames"])  # 名前の列は ≠ にしない
        self.assertTrue(out["rIsOriginalRow"])  # 1行の配属先は元の行のまま

    def test_numeric_dates_and_selection_cells_stay_comparable_when_members_differ(self):
        html = bv.build_html(*self.main_built())
        low = re.search(r"const LOW_BEST=new Set\(\[(.*?)\]\)", html)[1]
        self.assertEqual(set(re.findall(r"'([^']+)'", low)),  # 月残業・3年離職率は小さいほど良いので最小値で並べる
                         {c for c, d in bv.GOOD_DIRECTION.items() if d < 0 and c in {x[1] for x in bv.PROFILE_COLUMNS}})
        rare = re.search(r"RARE_ORDER=\[(.*?)\]", html)[1]
        self.assertEqual(re.findall(r"'([^']+)'", rare), [g for _l, g in bv.RARE_SELECTION])
        self.assertEqual(re.search(r"DATE_COLS=new Set\(\[(.*?)\]\)", html)[1].count("'") // 2, 2)
        out = self.run_js(self.main_built(), """
const num=(t,k,m='')=>[t,k,m],f=(i,cs)=>sameCell(cs,columnDiff(i));
const col=CI('学士初任給'),low=CI('月残業'),dl=CI('最初の締切'),sel=CI('選考');
const shifted=(t,k,s)=>[t,k,'前','','',s],pair=[shifted('26/11/6','2026-11-06',['27/11/6','2027-11-06']),['27/3/1','2027-03-01','']];
const byShift=[true,false].map(on=>{shiftOn=on;const c=f(dl,pair);return [txt(c),c[6]]});shiftOn=false;
console.log(JSON.stringify({
 range:f(col,[num('28.0',280000),num('32.0',320000),num('30.0',300000)]),
 rangeLow:f(low,[num('10.0',10),num('20.0',20)]),
 same:f(col,[num('30.0',300000),num('30.0',300000,'非')]),
 partial:f(col,[num('30.0',300000),['—',null,''],num('30.0',300000)]),
 onlyMissing:f(col,[['—',null,''],['—',null,'']]),
 notNumeric:f(CI('リモート制度'),[['併用',1,''],['なし',0,'']]),
 earliest:f(dl,[['26/11/6','2026-11-06',''],['26/10/1','2026-10-01','非'],['後日案内',null,''],['—',null,'']]),
 byShift,
 noDate:f(dl,[['後日案内',null,''],['—',null,'']]),
 union:f(sel,[['集',1,'前','集団面接'],['G 集',2,'非','GD・集団面接'],['',0,'']]),
 keys:[key(f(col,[num('28.0',280000),num('32.0',320000)]),col),key(f(low,[num('10.0',10),num('20.0',20)]),low),key(f(dl,[['26/11/6','2026-11-06',''],['26/10/1','2026-10-01','']]),dl)]}))
""")
        self.assertEqual(out["range"], ["28.0–32.0", 320000, "", "28.0／32.0／30.0", "", None, "range"])
        self.assertEqual(out["rangeLow"][:2], ["10.0–20.0", 10])  # 月残業は最小値がキー
        self.assertEqual(out["same"], ["30.0", 300000, "非"])  # 表示が同じなら値（印は和集合）
        self.assertEqual(out["partial"][:2] + out["partial"][6:], ["30.0", 300000, "more"])  # 他に値なしの枠があれば 〜
        self.assertEqual(out["onlyMissing"][0], "—")
        self.assertEqual(out["notNumeric"][0], "≠")  # 文字列の列は ≠
        self.assertEqual(out["earliest"][:3], ["26/10/1", "2026-10-01", "非"])  # 最も早い日付（その枠の印）
        self.assertEqual(out["earliest"][6], "more")
        self.assertEqual(out["earliest"][3], "26/11/6／26/10/1／後日案内／—")
        self.assertEqual(out["byShift"], [["27/3/1", "more"], ["26/11/6", "more"]])  # 前年度の日付は「日程+1年」に従って比べる
        self.assertEqual(out["noDate"][0], "≠")
        self.assertEqual(out["union"], ["G 集", 2, "前非", "GD・集団面接"])  # まれな選考の記号の和集合（順は固定）
        self.assertEqual(out["keys"], [320000, 10, "2026-10-01"])  # 畳んだ状態でも並べ替えの値を持つ

    def test_same_display_keeps_marks_and_any_visible_difference_is_not_equal(self):
        out = self.run_js(self.main_built(), """
const f=(...cs)=>sameCell(cs);
console.log(JSON.stringify([
 f(['30.0',30,'前'],['30.0',30,'非']),            // 表示が同じなら値。印は和集合（前非+ の順）
 f(['30.0',30,'非+'],['30.0',30,'前']),
 f(['30.0',30,''],['30.0',30,'','基本給のみ']),    // 全文が違う
 f(['30.0',30,'',' ','学'],['30.0',30,'','','修']), // 前置（学位）が違う
 f(['4.1',4.1,'','4.1万円/20時間'],['4.1',4.1,'','4.1万円/30時間']),
 f(['—',null,''],['—',null,'']),
 f(['26/3/1',1,'',' ',' ',['27/3/1','2027']],['26/3/1',1,''])  // ずらした表示かどうか
].map(c=>c.slice(0,4))))
""")
        self.assertEqual(out[0], ["30.0", 30, "前非"])
        self.assertEqual(out[1], ["30.0", 30, "前非+"])
        self.assertEqual(out[2][0], "≠")
        self.assertEqual(out[3][0], "≠")
        self.assertEqual(out[4], ["≠", None, "", "4.1（4.1万円/20時間）／4.1（4.1万円/30時間）"])  # 全文が違うので値の一覧にも全文を添える
        self.assertEqual(out[5][0], "—")

    def test_name_columns_are_joined_with_the_slot_rule_and_never_not_equal(self):
        for pubs, expected_label, expected_tip in (
                (("P", "Q", "S"), "採用元社／採用元Q／採用元S", ["採用元社", "採用元Q", "採用元S（株式会社採用元S）"]),
                (("P", "Q", "S", "R"), "採用元社 ほか3社", ["採用元社", "採用元Q", "採用元S（株式会社採用元S）", "採用元R"])):
            out = self.run_js(self.publishers_built(*pubs), """
render();const cr=shown()[0],c=cr[NC-1],a=cr[0],s=cr[1];
console.log(JSON.stringify({n:shown().length,label:label(cr),pub:c,assign:a,slot:s[0],title:cr[NC].title,pubLine:cr[NC].pub,sal:cr[CI('学士初任給')][0]}))
""")
            self.assertEqual(out["n"], 1)
            self.assertEqual(out["pub"][0], expected_label)  # 採用元は違うので、枠と同じ規則で名前を並べる
            self.assertEqual(out["pub"][3].split("\n"), expected_tip)  # ツールチップには全部の名前
            self.assertEqual(out["pub"][1], "採用元社")
            self.assertEqual(out["assign"][0], "配属A")  # 配属先は常に同じ
            self.assertEqual(out["title"][0], "配属A")
            full = {"P": "採用元社", "Q": "採用元Q", "S": "株式会社採用元S", "R": "採用元R"}
            self.assertEqual(out["pubLine"], "、".join(full[p] for p in pubs))  # 右パネルの採用元は全部の正式名
            self.assertEqual(out["sal"], f"30–{29 + len(pubs)}")  # 月給は枠ごとに違うので 最小–最大
        self.assertEqual(out["slot"], "P枠 ほか3枠")

    def test_name_list_rule_is_shared_between_python_and_js_for_every_unit(self):
        # 統合行（Python）・応募枠セル・採用元と配属先の連結（JS）が、同じ規則・同じ定数を使う
        for unit in ("枠", "社"):
            for n in (1, 2, 3, 4, 6):
                items = [[f"短{i}", f"短{i}" if i % 2 else f"正式{i}"] for i in range(n)]
                out = self.run_js(self.main_built(), "console.log(JSON.stringify(nameList(%s,%s,'k','前')))"
                                  % (json.dumps(items, ensure_ascii=False), json.dumps(unit, ensure_ascii=False)))
                self.assertEqual(out, bv.name_list_cell([tuple(x) for x in items], unit, "k", "前"), (unit, n))
        self.assertEqual(bv.name_list_cell([("a", "a"), ("b", "B")] * 2, "社", 1)[0], "a ほか3社")
        self.assertEqual(bv.name_list_cell([("a", "A")] * 4, "枠", 1)[0], "a ほか3枠")
        self.assertEqual(bv.NAME_LIST, {"sep": "／", "limit": 3, "more": "{first} ほか{n}{unit}"})
        for n in (2, 3, 4, 6):  # 統合行そのもの（slot セルの連結）とも一致する
            names = [f"正式{i}" for i in range(n)]
            shorts = {nm: f"短{i}" for i, nm in enumerate(names)}
            case = self.case("P", *[slot(2028, ["A"], name=nm) for nm in names])
            with mock.patch.object(bv, "load_slot_short_names", return_value={"P_2028": shorts}):
                built = bv.build_rows(self.PROFILES, [case])
            self.assertEqual(len(built[0]), 1)
            row = built[0][0]
            out = self.run_js(built, "console.log(JSON.stringify(slotCell(%s,%s)))" % (
                json.dumps(row[-1]["slots"], ensure_ascii=False), json.dumps(row[1][1])))
            self.assertEqual(out, row[1], n)

    def test_slot_cell_deduplicates_names_that_repeat_across_members(self):
        # 同じ応募枠名が採用元違いで複数のメンバーにあっても、連結名・「ほかN枠」は枠名の重複を数えない
        built = self.built(*[self.case(p, *[slot(2028, ["A"], [(300000 + 10000 * i, "official")], name=f"枠{i}") for i in range(5)])
                             for p in "PQ"])
        out = self.run_js(built, "render();const c=shown()[0];console.log(JSON.stringify({cell:c[1],rows:D.rows.length}))")
        self.assertEqual(out["rows"], 10)  # 同じ5枠を2社が募集し、どちらも配属先は A
        self.assertEqual(out["cell"][0], "枠0 ほか4枠")
        self.assertEqual(out["cell"][2], "")
        self.assertEqual(out["cell"][3].split("\n"), [f"枠{i}" for i in range(5)])

    # --- 収納・展開、行 ---
    def test_collapsed_by_default_with_the_state_in_the_assignment_cell_and_no_toggle_for_a_single_row(self):
        out = self.run_js(self.main_built(), """
render();const trs=tb.rows,rows=shown();
const attrs=i=>{const td=trs[i].children[0],b=td.children.find(c=>c.className==='ct');return [b?b.attrs['aria-expanded']:null,b?b.title:null,td.tabIndex??null,td.className.includes(' gtog'),td.title]};
console.log(JSON.stringify({n:trs.length,matched:info.textContent,
 toggles:rows.map((r,i)=>[label(r),btn(trs[i]).map(b=>b.textContent)]),keys:groupKeys,
 rangeCell:[trs[0].children[CI('学士初任給')].className.includes(' range'),trs[0].children[CI('学士初任給')].className.includes(' na')],
 plain:trs.every(tr=>tr.children.every(td=>!td.className.includes(' ne')&&!td.className.includes(' co'))),
 slots:trs.map(tr=>tr.children[0].children[0].className),oneCell:trs.every(tr=>tr.children[0].rowSpan===1&&!tr.children[0].hidden),
 company:attrs(0),single:attrs(2),
 pubCellHasNoButton:trs.every(tr=>tr.children[NC-1].children.every(c=>c.tag!=='button'))}))
""")
        self.assertEqual(out["n"], 5)
        self.assertEqual(out["matched"], "5社・10枠")  # 配属先の数と表の行数
        self.assertEqual(out["toggles"], [["会社:甲／乙／丙", ["right3"]], ["会社:Q甲／Q乙", ["right2"]], ["R甲", []],  # +N は会社行にまとめているメンバー行の数
                                          ["会社:T甲／T乙", ["right2"]], ["会社:U甲／U乙", ["right2"]]])
        self.assertEqual(out["keys"], ["P", "Q", "T", "U"])
        self.assertEqual(out["slots"], ["ct", "ct", "ct0", "ct", "ct"])  # 開閉できない行（1行だけの配属先）も同じ幅の空きを置く
        self.assertTrue(out["oneCell"])  # 収納時の会社行と1行だけの配属先は1行1セル
        # 開閉するのは .ct ボタンだけ。状態（title・aria-expanded）はボタンが持ち、セル（td）自体は開閉に関わらない（gtog・tabIndex・onkeydown なし）
        self.assertEqual(out["company"], ["false", "この配属先の3行を展開", None, False, "採用元社"])
        self.assertEqual(out["single"], [None, None, None, False, "採用元R"])
        self.assertEqual(out["rangeCell"], [True, False])  # 最小–最大の月給は .range。「≠」と違って控えめな色にはしない
        self.assertTrue(out["plain"])  # 会社行だけの背景・「≠」専用のスタイルはない
        self.assertTrue(out["pubCellHasNoButton"])
    def test_clicking_the_cell_expands_and_collapses_and_selects_the_row(self):
        out = self.run_js(self.main_built(), """
render();const before=label(selected);
const td=i=>tb.rows[i].children[0],ctOf=i=>td(i).children.find(c=>c.className==='ct'),attr=i=>[ctOf(i).attrs['aria-expanded'],ctOf(i).title];
const collapsedAttr=attr(1);
toggleBtn(1);                                      // Q の会社行の ▸ ボタンをクリック：展開し、最初のメンバー行を選ぶ
const open={labels:shown().map(label),glyphs:tb.rows.map(tr=>btn(tr).map(b=>b.textContent)),popups:popups.length,selected:label(selected),
 attr:attr(1),panels,sel:tb.rows.findIndex(tr=>tr.className==='sel')};
toggleBtn(1);                                      // 結合したセルの ▾ ボタンをクリック：収納し、会社行を選ぶ
const closed={labels:shown().map(label),glyphs:tb.rows.map(tr=>btn(tr).map(b=>b.textContent)),selected:label(selected),
 sel:tb.rows.findIndex(tr=>tr.className==='sel')};
clickCell(0,CI('学士初任給'));                      // 開閉のセル以外は今までどおり（行の選択とポップアップ）
console.log(JSON.stringify({before,collapsedAttr,open,closed,clickPopups:popups.length,clickSelected:label(selected),selCol:selCol===CI('学士初任給')}))
""")
        self.assertEqual(out["collapsedAttr"], ["false", "この配属先の2行を展開"])
        self.assertEqual(out["open"]["labels"], ["会社:甲／乙／丙", "Q甲", "Q乙", "R甲", "会社:T甲／T乙", "会社:U甲／U乙"])  # 会社行は出ない
        self.assertEqual(out["open"]["glyphs"], [["right3"], ["down"], [], [], ["right2"], ["right2"]])  # 「−」は結合したセルに1つだけ
        self.assertEqual(out["open"]["attr"], ["true", "この配属先の枠を会社行に収納"])  # 記号・title・aria-expanded は状態に合わせる
        self.assertEqual(out["open"]["popups"], 0)  # 開閉ではポップアップを開かない
        self.assertEqual(out["open"]["selected"], "Q甲")  # 開閉と同時に行を選ぶ（右パネルも更新される）
        self.assertEqual(out["open"]["sel"], 1)
        self.assertEqual(out["closed"]["labels"], ["会社:甲／乙／丙", "会社:Q甲／Q乙", "R甲", "会社:T甲／T乙", "会社:U甲／U乙"])
        self.assertEqual(out["closed"]["glyphs"], [["right3"], ["right2"], [], ["right2"], ["right2"]])
        self.assertEqual((out["closed"]["selected"], out["closed"]["sel"]), ("会社:Q甲／Q乙", 1))
        self.assertEqual(out["clickPopups"], 1)
        self.assertEqual(out["clickSelected"], "会社:甲／乙／丙")
        self.assertTrue(out["selCol"])

    def test_clicking_the_company_name_selects_the_row_and_never_toggles(self):
        out = self.run_js(self.main_built(), """
render();const n=shown().length,p0=panels,writes0=localStorage.writes;
clickCell(0);                                         // 会社行の社名（配属先セルの ▸ ボタン以外）をクリック
const company={n:shown().length,selected:label(selected),selCol,panels:panels-p0,writes:localStorage.writes-writes0,sel:tb.rows.findIndex(tr=>tr.className==='sel')};
clickCell(1);toggleBtn(1);                           // 別の行を選んでから、その行の ▸ ボタンで開閉
const open=shown().length;
clickCell(2);                                         // 展開後のメンバー行（結合セルの2行目）の社名
console.log(JSON.stringify({n,company,open,afterName:shown().length,selected:label(selected),hasButton:tb.rows[3].children[0].children.some(c=>c.className==='ct'),
 tdKeys:tb.rows[0].children[0].onkeydown===undefined,tab:tb.rows[0].children[0].tabIndex??null}))
""", "{writes:0,getItem(){return null},setItem(){this.writes++}}")
        self.assertEqual(out["company"], {"n": 5, "selected": "会社:甲／乙／丙", "selCol": 0, "panels": 1, "writes": 0, "sel": 0})  # 選択して右パネルを更新。開閉しない（保存も走らない）
        self.assertEqual((out["n"], out["open"], out["afterName"]), (5, 6, 6))  # ▸ ボタンで展開。展開後に社名をクリックしても収納しない
        self.assertEqual(out["selected"], "Q乙")
        self.assertTrue(out["tdKeys"])  # セル自体には onkeydown・tabIndex を持たせない（ボタンが担う）
        self.assertIsNone(out["tab"])

    def test_assignment_toggle_button_works_by_click_and_keyboard_and_keeps_focus_on_keyboard_only(self):
        out = self.run_js(self.main_built(), """
render();const stops=[];
const btnOf=i=>tb.rows[i].children[0].children.find(c=>c.className==='ct');
const press=(i,detail)=>btnOf(i).onclick({stopPropagation(){stops.push(1)},detail});
press(0,1);const afterMouse={n:shown().length,focus:lastFocus&&lastFocus.className};   // マウス: focus は戻さない
press(0,0);const afterKey={n:shown().length,focus:lastFocus&&lastFocus.className};     // キーボード（Enter・Space の click は detail===0）: 新しい行の ▸ ボタンへ
console.log(JSON.stringify({afterMouse,afterKey,stops:stops.length,tag:btnOf(0).tag,type:btnOf(0).type,expanded:btnOf(0).attrs['aria-expanded']}))
""")
        self.assertEqual(out["afterMouse"], {"n": 7, "focus": None})
        self.assertEqual(out["afterKey"], {"n": 5, "focus": "ct"})
        self.assertEqual((out["tag"], out["type"], out["stops"]), ("button", "button", 2))  # <button type="button">。クリックは行に伝えない
        self.assertEqual(out["expanded"], "false")
    def test_only_adjacent_rows_of_the_same_assignment_are_merged_after_sorting(self):
        out = self.run_js(self.main_built(), """
const spans=()=>shown().map((r,i)=>[label(r),...c0(i)]);
const col=CI('学士初任給');
render();const natural=spans();
sortCol=col;sortDir=1;render();const asc=spans();
sortDir=-1;render();const desc=spans();
sortCol=-1;render();const cleared=spans();
console.log(JSON.stringify({natural,asc,desc,cleared,cells:tb.rows.every(tr=>tr.children.length===NC)}))
""", self.ALL_OPEN)
        T, F = True, False
        natural = [["甲", 3, F, ["down"]], ["乙", 1, T, []], ["丙", 1, T, []], ["Q甲", 2, F, ["down"]], ["Q乙", 1, T, []],
                   ["R甲", 1, F, []],  # 1行だけの配属先は1行1セルで記号なし
                   ["T甲", 2, F, ["down"]], ["T乙", 1, T, []], ["U甲", 2, F, ["down"]], ["U乙", 1, T, []]]
        self.assertEqual(out["natural"], natural)
        # 並べ替えは表に出ている行そのもの。隣り合った同じ配属先だけ結合し、離れた行はそれぞれ別のセル（それぞれに「−」）
        self.assertEqual(out["asc"], [
            ["T乙", 1, F, ["down"]], ["乙", 1, F, ["down"]], ["R甲", 1, F, []], ["Q甲", 1, F, ["down"]], ["甲", 2, F, ["down"]], ["丙", 1, T, []],
            ["Q乙", 1, F, ["down"]], ["T甲", 1, F, ["down"]], ["U甲", 2, F, ["down"]], ["U乙", 1, T, []]])  # 値のない行は末尾（元の順）
        self.assertEqual(out["desc"], [
            ["Q乙", 1, F, ["down"]], ["丙", 2, F, ["down"]], ["甲", 1, T, []], ["Q甲", 1, F, ["down"]], ["R甲", 1, F, []], ["乙", 1, F, ["down"]],
            ["T乙", 2, F, ["down"]], ["T甲", 1, T, []], ["U甲", 2, F, ["down"]], ["U乙", 1, T, []]])
        self.assertEqual(out["cleared"], natural)  # 並べ替えを解除すると元の順に戻り、また結合される
        self.assertTrue(out["cells"])  # セルの数（列番号）は変えない。結合は rowSpan と非表示で行う
    def test_cached_rows_get_their_merge_reset_when_neighbours_change(self):
        out = self.run_js(self.filter_built(), """
render();toggleBtn(0);
const open=[0,1,2].map(c0),nodes=tb.rows.slice();
// 乙だけに絞ると、隠れていた乙のセルが1行1セルに戻る（記号が同じ「なし」なのでノードは作り直さずに使い回す）
query='乙コース';render();const single=[c0(0),tb.rows[0]===nodes[1]];
// 戻すと、乙は再び隠れ、先頭の甲が結合する
query='';render();const back=[0,1,2].map(c0);
// 丙が先頭に来る並べ替え：丙のノード（結合なし）が結合の先頭になり、甲のノード（元は先頭）は隠れる
sortCol=CI('学士初任給');sortDir=-1;render();const desc=[0,1,2].map(c0);const order=shown().map(label);
sortDir=1;render();const asc=[0,1,2].map(c0);
// 配属先を収納して会社行だけにする
toggleBtn(0);const collapsed=[c0(0),shown().length];
console.log(JSON.stringify({open,single,back,desc,order,asc,collapsed}))
""")
        T, F = True, False
        self.assertEqual(out["open"], [[3, F, ["down"]], [1, T, []], [1, T, []]])
        self.assertEqual(out["single"], [[1, F, []], True])
        self.assertEqual(out["back"], [[3, F, ["down"]], [1, T, []], [1, T, []]])
        self.assertEqual(out["order"], ["丙別枠", "甲コース", "乙コース"])
        self.assertEqual(out["desc"], [[3, F, ["down"]], [1, T, []], [1, T, []]])
        self.assertEqual(out["asc"], [[3, F, ["down"]], [1, T, []], [1, T, []]])
        self.assertEqual(out["collapsed"], [[1, F, ["right3"]], 1])

    def test_cache_survives_sorting_that_splits_and_rejoins_an_assignment(self):
        out = self.run_js(self.values_built(), """
const g4=()=>shown().map((r,i)=>[label(r),...c0(i)]).filter(x=>x[0].startsWith('G4'));
render();const natural=g4(),nodes=new Map(shown().map((r,i)=>[label(r),tb.rows[i]]));
sortCol=CI('学士初任給');sortDir=1;render();const split=g4();                // G4b(10) と G4a(30) が離れる
sortCol=-1;render();const joined=g4();                                      // 元の順に戻ると隣り合って結合される
const reusedA=tb.rows[shown().findIndex(r=>label(r)==='G4a')]===nodes.get('G4a');   // 「−」の持ち主は同じ行（G4a）なのでノードを使い回す
console.log(JSON.stringify({natural,split,joined,reusedA}))
""", self.VALUES_OPEN)
        T, F = True, False
        self.assertEqual(out["natural"], [["G4a", 2, F, ["down"]], ["G4b", 1, T, []]])
        self.assertEqual(out["split"], [["G4b", 1, F, ["down"]], ["G4a", 1, F, ["down"]]])  # 離れた同じ配属先は別のセル。どちらにも「−」
        self.assertEqual(out["joined"], out["natural"])
        self.assertTrue(out["reusedA"])
    def test_assignment_name_starts_at_the_same_place_in_every_row_and_the_cell_looks_clickable(self):
        html = bv.build_html(*self.main_built())
        self.assertIn("td.c0[rowspan]:not([rowspan=\"1\"]){vertical-align:top}", html)
        self.assertIn(".ct,.ct0{", html)
        self.assertIn("--col0-w:176px;--col1-w:176px", html)  # 配属先 176px・応募枠 176px（スマホの配属先は136px）
        self.assertIn(":root{--col0-w:136px", html)
        self.assertIn("padding-left:8px;padding-right:10px}", re.search(r"\.c0\{[^}]*\}", html)[0])  # 配属先セルの左右余白はタイト
        self.assertIn(".c0{left:0;width:var(--col0-w);min-width:var(--col0-w);max-width:var(--col0-w)", html)  # 固定表示（sticky）の左端の列
        self.assertIn(".c1{left:var(--col0-w);width:var(--col1-w)", html)
        self.assertIn("const hint=i===0?groupSlot(td,r,tr.glyph):''", html)
        # 開閉できるのは .ct ボタンだけ。ボタンが押せると分かる見た目（ポインター・ホバー・フォーカス）で、社名のクリックとの境が分かる。社名は --link（外部出典リンク専用）にしない
        self.assertIn("button.ct{border:0;border-radius:6px;background:none;", html)
        self.assertIn("cursor:pointer}", re.search(r"button\.ct\{[^}]*\}", html)[0])
        self.assertIn("button.ct:hover,button.ct:focus-visible{background:var(--accent-soft);box-shadow:inset 0 0 0 1px var(--accent-border);color:var(--accent)}", html)
        self.assertNotIn("td.gtog", html)  # セル全体を押せる見た目にはしない
        self.assertNotIn("color:var(--link)", re.search(r"\.c0\{[^}]*\}", html)[0])
        self.assertIn("color:var(--text-primary)", re.search(r"\.c0\{[^}]*\}", html)[0])
        self.assertNotIn("td.tgl", html)
        self.assertNotIn("gtog", bv.APP_JS)
        out = self.run_js(self.main_built(), """
render();const kinds=tb.rows.map(tr=>tr.children[0].children[0].className);   // 会社行(ct)・結合セルの先頭(ct)・隠れる行(ct0)・1行だけ(ct0)
console.log(JSON.stringify({labels:shown().map(label),kinds,tags:tb.rows.map(tr=>tr.children[0].children[0].tag)}))
""", '{getItem(){return \'["P"]\'},setItem(){}}')
        self.assertEqual(out["labels"], ["甲", "乙", "丙", "会社:Q甲／Q乙", "R甲", "会社:T甲／T乙", "会社:U甲／U乙"])
        self.assertEqual(out["kinds"], ["ct", "ct0", "ct0", "ct", "ct0", "ct", "ct"])
        self.assertEqual(out["tags"], ["button", "span", "span", "button", "span", "button", "button"])  # 結合した先頭のセルと会社行の ▸／▾ だけがボタン（開閉できる）
    def test_selection_follows_the_toggle(self):
        out = self.run_js(self.filter_built(), """
render();const cr=shown()[0];selected=cr;
toggleBtn(0);                                                   // 展開：最初のメンバー行を選ぶ
const expanded=[label(selected),shown().length];
selected=shown()[2];                                           // 別のメンバーを選んでいても
toggleBtn(0);                                                   // 収納（結合したセル）：会社行を選ぶ
const collapsed=[label(selected),shown().length,selected===cr];
selected=cr;allToggle().onclick({stopPropagation(){}});const all=label(selected);   // 見出しの全開閉でも、会社行は最初のメンバー行へ
selected=shown()[1];const keep=label(selected);query='甲コース';render();                    // 絞り込みで会社行がなくなる
console.log(JSON.stringify({expanded,collapsed,all,keep,single:label(selected)}))
""")
        self.assertEqual(out["expanded"], ["甲コース", 3])
        self.assertEqual(out["collapsed"], ["会社:甲コース／乙コース／丙別枠", 1, True])
        self.assertEqual(out["all"], "甲コース")
        self.assertEqual(out["keep"], "乙コース")
        self.assertEqual(out["single"], "甲コース")  # 絞り込みで選んでいた行が消えたら、先頭の行へ
        # 別の行を選んでいても、クリックした配属先の行へ移る。並べ替え中は、並べ替え後の表で最初に出るメンバー行
        out = self.run_js(self.values_built(), """
sortCol=CI('学士初任給');sortDir=1;render();
const before=shown().map(label);                               // 昇順: G5a(15) G2 G3 G1 のあと、値なしの G4（≠）
selected=shown()[0];toggleBtn(4);                              // G4 の会社行をクリック
const expanded=[label(selected),shown().map(label)];
const last=shown().length-1;toggleBtn(last);                   // G4a のセル（「−」）をクリック
const collapsed=[label(selected),shown().length];
console.log(JSON.stringify({before,expanded,collapsed}))
""")
        self.assertEqual(out["before"], ["G5a", "会社:G2a／G2b", "会社:G3a／G3b", "会社:G1a／G1b", "会社:G4a／G4b"])
        self.assertEqual(out["expanded"], ["G4b", ["G4b", "G5a", "会社:G2a／G2b", "会社:G3a／G3b", "会社:G1a／G1b", "G4a"]])
        self.assertEqual(out["collapsed"], ["会社:G4a／G4b", 5])
    def test_collapsed_company_rows_sort_as_one_row_by_their_own_value_and_not_equal_goes_last(self):
        out = self.run_js(self.values_built(), """
const seq=()=>shown().map(label),col=CI('学士初任給');
render();const natural=seq();const vals=shown().map(r=>r[col][0]);
sortCol=col;sortDir=1;render();const asc=seq();
sortDir=-1;render();const desc=seq();
const keys=[key(['≠',null,'','x'],col),key(['—',null,''],col),key(['30',300000,''],col)];
sortCol=-1;render();const cleared=seq();
const cr=companyRows.get('G1');sortCol=col;render();const stable=companyRows.get('G1')===cr;
console.log(JSON.stringify({natural,vals,asc,desc,cleared,keys,stable}))
""")
        self.assertEqual(out["natural"], ["会社:G1a／G1b", "会社:G2a／G2b", "会社:G3a／G3b", "会社:G4a／G4b", "G5a"])
        self.assertEqual(out["vals"], ["30", "20", "25", "10–30", "15"])
        # 会社行は1行として、自分のセルの値（全部同じならその値、違えば 最小–最大の最大値）で並ぶ。G4（10–30）は最大の30で、同じ30の G1 の次（元の順）
        self.assertEqual(out["asc"], ["G5a", "会社:G2a／G2b", "会社:G3a／G3b", "会社:G1a／G1b", "会社:G4a／G4b"])
        self.assertEqual(out["desc"], ["会社:G1a／G1b", "会社:G4a／G4b", "会社:G3a／G3b", "会社:G2a／G2b", "G5a"])
        self.assertEqual(out["keys"], [None, None, 300000])  # 「≠」の並べ替えキーは「—」と同じ null（常に末尾）
        self.assertEqual(out["cleared"], out["natural"])  # 解除すると元の順
        self.assertTrue(out["stable"])  # 並べ替えても会社行は作り直さない（行キャッシュを生かす）
        # 値のない会社行（U は全枠「—」）は昇順でも降順でも末尾。値に 〜 の付く T（22〜）も並べ替えに加わる
        out = self.run_js(self.main_built(), """
const col=CI('学士初任給');sortCol=col;sortDir=1;render();const asc=shown().map(label);sortDir=-1;render();
console.log(JSON.stringify({asc,desc:shown().map(label)}))
""")
        self.assertEqual(out["asc"], ["会社:T甲／T乙", "R甲", "会社:甲／乙／丙", "会社:Q甲／Q乙", "会社:U甲／U乙"])
        self.assertEqual(out["desc"], ["会社:Q甲／Q乙", "会社:甲／乙／丙", "R甲", "会社:T甲／T乙", "会社:U甲／U乙"])
        # 「≠」と「—」は同じ値なし。文字列の列では、枠ごとに違う会社行は元の順のまま末尾にそろう
        out = self.run_js(self.main_built(), """
const col=CI('リモート制度');sortCol=col;sortDir=1;render();const asc=shown().map(label);sortDir=-1;render();
console.log(JSON.stringify({asc,desc:shown().map(label)}))
""")
        self.assertEqual(out["asc"], out["desc"])

    def test_expanded_member_rows_sort_independently_and_clearing_the_sort_restores_the_original_order(self):
        out = self.run_js(self.values_built(), """
const seq=()=>shown().map(label),col=CI('学士初任給');
render();const natural=seq();
sortCol=col;sortDir=1;render();const asc=seq();
sortDir=-1;render();const desc=seq();
sortCol=-1;render();
console.log(JSON.stringify({natural,asc,desc,cleared:seq()}))
""", self.VALUES_OPEN)
        # 会社ごとに連続させない。月給の同じ行は元の順のまま（安定）
        self.assertEqual(out["natural"], ["G1a", "G1b", "G2a", "G2b", "G3a", "G3b", "G4a", "G4b", "G5a"])
        self.assertEqual(out["asc"], ["G4b", "G5a", "G2a", "G2b", "G3a", "G3b", "G1a", "G1b", "G4a"])
        self.assertEqual(out["desc"], ["G1a", "G1b", "G4a", "G3a", "G3b", "G2a", "G2b", "G5a", "G4b"])
        self.assertEqual(out["cleared"], out["natural"])
    # --- 絞り込み ---
    def test_company_row_is_built_from_the_matching_members_only(self):
        out = self.run_js(self.filter_built(), """
const col=CI('学士初任給'),dl=CI('最初の締切');
render();const all=shown()[0];
query='コース';render();const two=shown().map(r=>[label(r),r[col][0],r[dl][0],r[NC].members.map(m=>m[1][0])]);
const twoTitle=shown()[0][NC].title,twoPub=shown()[0][NC].pub;
query='甲コース';render();const one=shown().map(r=>[label(r),!!r[NC].members,btn(tb.rows[0]).length]);const keys=groupKeys.length;
query='存在しない';render();const none=shown().length;
console.log(JSON.stringify({all:[all[col][0],all[CI('応募枠')][0]],two,twoTitle,twoPub,one,keys,none,info:info.textContent.split('　')[0]}))
""")
        self.assertEqual(out["all"], ["30–35", "甲コース／乙コース／丙別枠"])
        self.assertEqual(out["two"], [["会社:甲コース／乙コース", "30", "28/4/1", ["甲コース", "乙コース"]]])  # 合うメンバーだけなら月給は同じ。締切は早い方
        self.assertEqual(out["twoTitle"], ["配属A", "甲コース", "乙コース"])
        self.assertEqual(out["twoPub"], "採用元F")
        self.assertEqual(out["one"], [["甲コース", False, 0]])  # 合うのが1行なら1行の配属先と同じ（会社行・ボタンなし）
        self.assertEqual(out["keys"], 0)
        self.assertEqual(out["none"], 0)
        self.assertEqual(out["info"], "0社 / 1社")

    # --- ポップアップ ---
    def test_not_equal_cell_popup_lists_blocks_per_slot_and_merges_identical_ones(self):
        out = self.run_js(self.filter_built(), """
render();const cr=shown()[0];
const brief=bs=>bs.map(b=>({heading:b.heading,shown:b.shown,extra:b.extra,name:b.name,values:b.records.map(x=>x.value)}));
console.log(JSON.stringify({salary:brief(metricBlocks(cr,CI('学士初任給'))),deadline:brief(metricBlocks(cr,CI('最初の締切'))),
 slot:metricBlocks(cr,CI('応募枠')).map(b=>[b.name,b.shown,b.target,b.heading,b.merged]),
 detail:{salary:!!cellDetail(cr,CI('学士初任給')),assign:cellDetail(cr,0),pub:cellDetail(cr,NC-1)},
 ctx:contextOf(cr)}))
""")
        salary = out["salary"]
        self.assertEqual([b["heading"] for b in salary], ["応募枠：甲コース（28卒）、乙コース（28卒）", "応募枠：丙別枠（28卒）"])
        self.assertEqual([b["shown"] for b in salary], ["30 万円/月", "35 万円/月"])  # 値が違う枠は別ブロックで一覧できる
        self.assertEqual([b["name"] for b in salary], ["初任給（学士）"] * 2)
        deadline = out["deadline"]
        self.assertEqual([b["heading"] for b in deadline], ["応募枠：甲コース（28卒）", "応募枠：乙コース（28卒）", "応募枠：丙別枠（28卒）"])
        self.assertEqual([b["shown"] for b in deadline], ["28/4/1", "28/5/1", "—（記録なし）"])
        # 応募枠セルは統合行と同じブロック（枠ごと・「応募枠：<枠名>（年度）」）
        self.assertEqual(out["slot"], [["応募枠", "甲コース", "28卒", True, True], ["応募枠", "乙コース", "28卒", True, True],
                                       ["応募枠", "丙別枠", "28卒", True, True]])
        self.assertTrue(out["detail"]["salary"])
        self.assertIsNone(out["detail"]["assign"])
        self.assertIsNone(out["detail"]["pub"])
        self.assertEqual(out["ctx"], "配属A ・ 甲コース／乙コース／丙別枠")

    def test_same_value_with_different_evidence_keeps_a_block_per_evidence(self):
        s = self.sal
        built = self.built(self.case("G", s("甲", 300000, url="https://a.example"), s("乙", 300000, url="https://b.example")))
        out = self.run_js(built, """
render();const cr=shown()[0],bs=metricBlocks(cr,CI('学士初任給'));
console.log(JSON.stringify({cell:cr[CI('学士初任給')][0],blocks:bs.map(b=>[b.heading,b.shown,b.records.map(r=>r.url)])}))
""")
        self.assertEqual(out["cell"], "30")  # 表示は同じなので値を出す
        self.assertEqual(out["blocks"], [["応募枠：甲（28卒）", "30 万円/月", ["https://a.example"]],
                                         ["応募枠：乙（28卒）", "30 万円/月", ["https://b.example"]]])

    def test_selection_blocks_keep_their_own_headings_and_open_ones_come_first(self):
        out = self.run_js(self.filter_built(), """
render();const cr=shown()[0],bs=metricBlocks(cr,CI('選考'));
console.log(JSON.stringify(bs.map(b=>[b.heading,!!b.collapsed])))
""")
        self.assertTrue(all(h.endswith("応募枠：甲コース（28卒）、乙コース（28卒）、丙別枠（28卒）") for h, _ in out))
        self.assertEqual(len(out), 11)  # 工程 + 10種。中身が同じなのでメンバーごとには増えない
        self.assertTrue(out[0][0].startswith("選考工程：—（記録なし）　応募枠："))

    # --- 保存 ---
    def test_state_is_saved_loaded_and_survives_unavailable_storage(self):
        out = self.run_js(self.main_built(), """
render();const before=shown().length;
toggleBtn(0);
const afterToggle=shown().length,ls=localStorage.last;
allToggle().onclick({stopPropagation(){}});
console.log(JSON.stringify({before,afterToggle,ls,all:shown().length,keys:localStorage.last}))
""", "{last:null,getItem(){return null},setItem(k,v){this.last=[k,JSON.parse(v)]}}")
        self.assertEqual((out["before"], out["afterToggle"]), (5, 7))  # 既定は全社収納。P を開くと会社行が3行に置き換わる
        self.assertEqual(out["ls"], ["viewerAssignOpen", ["P"]])
        self.assertEqual(out["all"], 10)  # 全部開くと会社行は出ず、メンバー行だけ
        self.assertEqual(out["keys"], ["viewerAssignOpen", ["P", "Q", "T", "U"]])
        # 保存済みの状態を読む（形が違う・壊れた値は無視して全社収納）。古い採用元単位のキーは読まない
        for stored, expected in (("'[\"Q\"]'", 6), ("'{\"x\":1}'", 5), ("'not json'", 5), ("'[1,2]'", 5)):
            out = self.run_js(self.main_built(), "render();console.log(JSON.stringify(shown().length))",
                              "{getItem(k){return k==='viewerAssignOpen'?%s:null},setItem(){}}" % stored)
            self.assertEqual(out, expected, stored)
        out = self.run_js(self.main_built(), "render();console.log(JSON.stringify(shown().length))",
                          "{getItem(k){return k==='viewerCompanyOpen'?'[\"P\",\"Q\"]':null},setItem(){}}")
        self.assertEqual(out, 5)
        # localStorage が使えない（読み書きが例外）ときも描画でき、開閉はそのページの間は効く
        broken = "{getItem(){throw new Error('denied')},setItem(){throw new Error('denied')}}"
        out = self.run_js(self.main_built(), """
render();const before=shown().length;
toggleBtn(0);
console.log(JSON.stringify([before,shown().length]))
""", broken)
        self.assertEqual(out, [5, 7])
        out = self.run_js(self.main_built(), "console.log(JSON.stringify(typeof localStorage))", "undefined")
        self.assertEqual(out, "undefined")

    # --- 「配属先」見出しの全開閉ボタン（最小のスコープ：開閉する行の列の見出し） ---
    def test_all_toggle_button_is_in_the_assignment_column_heading_and_shows_the_state(self):
        html = bv.build_html(*self.main_built())
        toolbar = re.search(r'<div class="toolbar".*?<div class="layout"', html, re.S)[0]
        self.assertNotIn("toggle-all-btn", html)
        self.assertNotIn("すべて展開", toolbar)
        header = html.split("function buildHeader(){", 1)[1].split("// --- 表示区分は", 1)[0]
        self.assertIn("if(D.columns[i]==='配属先'){const w=el('span',undefined,'ct-h');w.append(allToggle());t1.append(w)}", header)
        self.assertNotIn("allToggle", header.replace("D.columns[i]==='配属先'", "").split("t1.append(w)}", 1)[1])  # 採用元などの見出しにはない
        self.assertIn(".ct-h{display:inline-flex;flex:none;align-items:center;width:36px}", bv.STYLES)  # 各行の .ct（36px）と同じ幅の場所
        self.assertIn(".ct,.ct0{display:inline-flex;align-items:center;justify-content:flex-start;gap:1px;box-sizing:border-box;width:36px", bv.STYLES)
        out = self.run_js(self.main_built(), """
render();const stops=[];const states=[];
const snap=()=>{const b=allToggle();states.push([b.dataset.dir,b.attrs['aria-expanded'],!!b.disabled,b.title,b.attrs['aria-label']===b.title,b.className])};
snap();allToggle().onclick({stopPropagation(){stops.push(1)}});snap();const open=shown().length;
allToggle().onclick({stopPropagation(){stops.push(1)}});snap();
query='存在しない';render();snap();
console.log(JSON.stringify({states,open,closed:(query='',render(),shown().length),stops:stops.length}))
""")
        self.assertEqual(out["states"][0][:3], ["right", "false", False])  # ▸ = 全展開
        self.assertEqual(out["states"][1][:3], ["down", "true", False])  # 全部開いているときは ▾ = 全収納
        self.assertEqual(out["states"][2][:3], ["right", "false", False])
        self.assertEqual(out["states"][3][:3], ["right", "false", True])  # 開閉できる会社が 0 件のときは disabled
        self.assertIn("全展開", out["states"][0][3].replace("すべて展開", "全展開"))
        self.assertIn("収納", out["states"][1][3])
        self.assertTrue(all(st[4] and st[5] == "head-all-tog" for st in out["states"]))  # aria-label はツールチップと同じ
        self.assertEqual((out["open"], out["closed"], out["stops"]), (10, 5, 2))  # 見出しの並べ替えには伝えない

    def test_all_toggle_applies_to_the_assignments_in_view(self):
        out = self.run_js(self.filter_built(), """
render();allToggle().onclick({stopPropagation(){}});const a=shown().map(label);
query='コース';render();const b=allToggle().dataset.dir;
console.log(JSON.stringify({a,b}))
""")
        self.assertEqual(out["a"], ["甲コース", "乙コース", "丙別枠"])
        self.assertEqual(out["b"], "down")

    def test_descriptions_and_legend_follow_the_new_behaviour(self):
        d = bv.column_descriptions()
        self.assertEqual(d["採用元"]["short"], "募集を出している企業（応募窓口）。")
        self.assertIn("▸（枠数つき）のボタン", d["配属先"]["short"])  # 開閉のボタンはシェブロン（▸ 収納中＋枠数／▾ 展開中）
        self.assertIn("▾", d["配属先"]["short"])
        self.assertNotIn("+N", d["配属先"]["short"])
        html = bv.build_html(*self.main_built())
        help_modal = re.search(r'<dialog id="help-modal".*?</dialog>', html, re.S)[0]
        self.assertIn("会社行で枠ごとに値が異なる", help_modal)
        self.assertIn("「配属先」見出し左端の ▸／▾ で一括", help_modal)
        self.assertIn("配属先の ▸ ボタン（枠数つき）をクリック（Enter・Space）すると", help_modal)
        self.assertIn("社名のクリックは開閉せず、その行を選んで右パネルに詳細を表示します", help_modal)
        self.assertIn("カーソルが外れると自動で閉じます", help_modal)
        self.assertIn("列見出しにマウスを重ねる（スマホは長押し）と、列の説明を表示します", help_modal)
        self.assertIn("「≠」は「—」と同じ値なしとして、昇順でも降順でも末尾に並びます", help_modal)  # 並べ替えでの扱い
        self.assertIn("同じ配属先のセルを1つに結合", help_modal)
        self.assertIn("数値は「最小–最大」", help_modal)  # 会社行の比較しやすい表示
        self.assertIn("日付は最も早い日付に「〜」", help_modal)
        self.assertNotIn("採用元の ▸ ▾", help_modal)
        self.assertNotIn("各行の ▾", help_modal)
        self.assertNotIn("見出しの「すべて展開", help_modal)

    # --- 行キャッシュ ---
    def test_row_cache_reuses_nodes_and_drops_stale_nodes(self):
        out = self.run_js(self.filter_built(), """
render();const first=tb.rows[0],cr=shown()[0];
render();const reused=tb.rows[0]===first;
toggleBtn(0);                                                  // 展開
const members=shown(),nodes=tb.rows.slice(),glyphs=tb.rows.map(tr=>tr.glyph),sameRow=companyRows.get('A')===cr;
render();const reusedMembers=tb.rows.every((tr,i)=>tr===nodes[i]);
query='甲コース';render();const single=[tb.rows[0]!==nodes[0],tb.rows[0].glyph,btn(tb.rows[0]).length];   // 1行になると ▾ のないノードに作り直す
query='';render();const back=[tb.rows[0]!==nodes[0],tb.rows[0].glyph,btn(tb.rows[0]).length];
toggleBtn(0);                                                  // 収納
const cr1=shown()[0],collapsed=!!cr1[NC].members&&shown().length===1;   // 1行になって会社行が消えたあと、作り直した会社行
query='コース';render();
const cr2=shown()[0],replaced=cr2!==cr1,oldDropped=!rowCache.has(cr1),n2=cr2[NC].members.length;
console.log(JSON.stringify({reused,glyphs,sameRow,reusedMembers,single,back,collapsed,replaced,oldDropped,n2,companyRows:companyRows.size}))
""")
        self.assertTrue(out["reused"])
        self.assertEqual(out["glyphs"], ["−", "", ""])  # 「−」は先頭のメンバー行だけ
        self.assertTrue(out["sameRow"])  # 会社行のオブジェクトは同じ
        self.assertTrue(out["reusedMembers"])
        self.assertEqual(out["single"], [True, "", 0])
        self.assertEqual(out["back"], [True, "−", 1])
        self.assertTrue(out["collapsed"])
        self.assertTrue(out["replaced"])
        self.assertTrue(out["oldDropped"])  # 使わなくなった会社行のノードはキャッシュから捨てる
        self.assertEqual(out["n2"], 2)
        self.assertEqual(out["companyRows"], 1)

    def test_display_mode_change_resets_company_rows_and_cache(self):
        html = bv.build_html(*self.main_built())
        body = html.split("function displayRows", 1)[1].split("function setView", 1)[0]
        self.assertIn("rowCache.clear();companyRows=new Map();", body)

    # --- 表示 ---
    def test_not_equal_is_not_turned_into_a_ditto_and_has_no_special_style(self):
        html = bv.build_html(*self.main_built())
        fn = re.search(r"function dittoSrc\(r,i\)\{.*?\n return -1\}", html, re.S)[0]
        script = ("const D=%s;const DEGREE_NAMES=['学士','修士','博士'];const CI=n=>D.columns.indexOf(n);const shown=()=>true;%s;"
                  "const r=D.columns.map(()=>['≠',null,'','x']);const same=D.columns.map(()=>['30.0',30,'']);"
                  "console.log(JSON.stringify([dittoSrc(r,CI('修士初任給')),dittoSrc(same,CI('修士初任給')),CI('学士初任給')]))"
                  % (json.dumps({"columns": bv.COLUMNS, "fold": [bv.fold_role(c) for c in bv.COLUMNS]}, ensure_ascii=False), fn))
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout), [-1, COL["学士初任給"], COL["学士初任給"]])
        self.assertNotIn("td.ne{", html)  # 「—」と同じ na のスタイル
        self.assertNotIn("td.co{", html)  # 会社行だけの背景は付けない
        self.assertIn("c[0]==='—'||c[0]===NE?' na':''", html)

    def test_rows_carry_the_assigned_company_id_that_groups_them(self):
        rows = self.main_built()[0]
        self.assertEqual([r[-1]["p"] for r in rows], ["P"] * 3 + ["Q"] * 2 + ["R"] + ["T"] * 2 + ["U"] * 2)
        self.assertNotIn("pc", rows[0][-1])
        payload = json.loads(re.search(r'<script id="data" type="application/json">(.*?)</script>',
                                       bv.build_html(*self.main_built()), re.S)[1])
        self.assertEqual(payload["name_list"], bv.NAME_LIST)
        self.assertNotIn("slot_label", payload)

    def test_panel_of_a_company_row_uses_the_company_cells(self):
        out = self.run_js(self.filter_built(), """
render();const cr=shown()[0],d=cr[NC];
console.log(JSON.stringify({title:d.title,pub:d.pub,mixed:d.mixed,windows:d.windows.length,sel:label(selected)}))
""")
        self.assertEqual(out["title"], ["配属A", "甲コース", "乙コース", "丙別枠"])
        self.assertEqual(out["pub"], "採用元F")
        self.assertFalse(out["mixed"])  # 工程がどれも同じ（なし）なら、そのまま
        self.assertEqual(out["windows"], 2)
        self.assertEqual(out["sel"], "会社:甲コース／乙コース／丙別枠")


class TextItemsTest(unittest.TestCase):
    """列を持たない文章の項目（事業概要・枠の違い）。表の列は増やさず、右パネルとポップアップだけに出す。"""

    @staticmethod
    def overview(*records, note=None):
        return {"records": list(records), **({"note": note} if note else {})}

    @staticmethod
    def with_overview(cid, name, metric):
        p = profile(cid, name)
        p["basic_information"]["business_overview"] = metric
        return p

    @staticmethod
    def with_distinction(year, name, metric, ids=("A",), **kw):
        sl = slot(year, list(ids), name=name, **kw)
        if metric is not None:
            sl["slot_distinction"] = metric
        return sl

    @staticmethod
    def case(*slots, pub="P", year=2028):
        return {"recruitment_year": year, "publishing_company_id": pub, "application_slots": list(slots)}

    def built(self, *slots, profiles=None):
        with mock.patch.object(bv, "load_slot_short_names", return_value={}):
            return bv.build_rows(profiles or PROFILES, [self.case(*slots)])

    @staticmethod
    def payload_of(html):
        return json.loads(re.search(r'<script id="data" type="application/json">(.*?)</script>', html, re.S)[1])

    # --- ビルド時のデータ ---
    def test_columns_are_not_added(self):
        self.assertNotIn("事業概要", bv.COLUMNS)
        self.assertNotIn("枠の違い", bv.COLUMNS)
        profiles = {**PROFILES, "A": self.with_overview("A", "配属A", self.overview(rec("業界の説明。")))}
        rows, _, _ = self.built(self.with_distinction(2028, "X", self.overview(rec("Xの違い。"))), profiles=profiles)
        self.assertEqual(len(rows[0]), len(bv.COLUMNS) + 1)

    def test_overview_is_a_company_detail_with_the_shared_candidate_shape_and_a_display_cell(self):
        metric = self.overview(rec("公式の説明。"), rec("非公式の説明。", "unofficial"), note="補足 https://x.example")
        profiles = {**PROFILES, "A": self.with_overview("A", "配属A", metric)}
        _, _, companies = self.built(self.with_distinction(2028, "X", None), profiles=profiles)
        cands, notes, shown = companies["A"]["business_overview"]
        self.assertEqual([(c[0], c[1], c[2], c[3], c[4]) for c in cands],
                         [("公式の説明。", 0, "公", "u", 1), ("非公式の説明。", 0, "非", "u", 0)])
        self.assertEqual(notes, [["企業情報", "補足 https://x.example"]])
        self.assertEqual(shown[0], "公式の説明。")
        self.assertEqual(shown[:3], ["公式の説明。", None, ""])  # 表示値は優先順位（公式→非公式）の先頭。並べ替えの鍵は持たない

    def test_overview_display_follows_the_official_only_modes(self):
        metric = self.overview(rec("非公式だけの説明。", "unofficial"), note="根拠は非公式のみ")
        profiles = {**PROFILES, "A": self.with_overview("A", "配属A", metric)}
        rows, _, companies = self.built(self.with_distinction(2028, "X", None), profiles=profiles)
        self.assertEqual(companies["A"]["business_overview"][2][:3], ["非公式だけの説明。", None, "非"])
        for mode in ("00", "10"):  # 非公式をオフ
            _, _, official = rows.variants[mode]
            cands, notes, shown = official["A"]["business_overview"]
            self.assertEqual((cands, shown), ([], bv.MISSING_CELL), mode)
            self.assertEqual(notes, [["企業情報", "根拠は非公式のみ"]])

    def test_missing_overview_keeps_only_the_note_and_absent_overview_leaves_nothing(self):
        profiles = {**PROFILES, "A": self.with_overview("A", "配属A", self.overview(note="確認できなかった。"))}
        _, _, companies = self.built(self.with_distinction(2028, "X", None), profiles=profiles)
        self.assertEqual(companies["A"]["business_overview"], [[], [["企業情報", "確認できなかった。"]], bv.MISSING_CELL])
        _, _, absent = self.built(self.with_distinction(2028, "X", None))
        self.assertNotIn("business_overview", absent["A"])
        self.assertEqual(bv.profile_details(None), {})

    def test_distinction_is_slot_info_with_current_then_previous_candidates(self):
        current = self.with_distinction(2028, "X", self.overview(rec("今年のXの違い。"), note="今年の根拠"))
        previous = self.with_distinction(2027, "X", self.overview(rec("前年のXの違い。", "unofficial")))
        rows, groups, _ = self.built(current, previous)
        cands, notes, shown = rows[0][-1]["slot"]["slot_distinction"]
        self.assertEqual([(c[0], c[1], c[2], c[4]) for c in cands],
                         [("今年のXの違い。", 1, "公", 1), ("前年のXの違い。", 2, "非", 0)])
        self.assertEqual(notes, [["今年度", "今年の根拠"]])
        self.assertEqual(shown[:3], ["今年のXの違い。", None, ""])
        self.assertTrue(all("slot_distinction" not in g for g in groups))  # 枠の違いは行の slot にだけ置く
        # 前年度の枠だけが値を持つときは「前」、前年度をオフにすると候補から外れる
        only_prev = self.with_distinction(2028, "X", self.overview(note="今年は書けない"))
        rows, _, _ = self.built(only_prev, previous)
        self.assertEqual(rows[0][-1]["slot"]["slot_distinction"][2][:3], ["前年のXの違い。", None, "前非"])
        off = rows.variants["01"][0][0][-1]["slot"]["slot_distinction"]
        self.assertEqual((off[0], off[2]), ([], bv.MISSING_CELL))

    def test_absent_distinction_leaves_no_key(self):
        rows, _, _ = self.built(self.with_distinction(2028, "X", None))
        self.assertNotIn("slot_distinction", rows[0][-1]["slot"])

    def test_rows_are_not_kept_apart_by_slot_distinction_and_each_slot_keeps_its_own(self):
        slots = [self.with_distinction(2028, "X", self.overview(rec("Xは文系向け。"), note="Xの根拠")),
                 self.with_distinction(2028, "Y", self.overview(rec("Yは理系向け。"))),
                 self.with_distinction(2028, "Z", None)]
        rows, groups, _ = self.built(*slots)
        self.assertEqual(len(rows), 1)  # 値・根拠が同じ枠は、枠の違いが違っても1行
        self.assertEqual(len(groups), 1)
        merged = rows[0][-1]["slots"]
        self.assertEqual([s["name"] for s in merged], ["X", "Y", "Z"])
        self.assertEqual([s.get("slot_distinction", [[[None]]])[0][0][0] for s in merged], ["Xは文系向け。", "Yは理系向け。", None])
        self.assertEqual(merged[0]["slot_distinction"][1], [["今年度", "Xの根拠"]])
        for mode, (rs, _, _) in rows.variants.items():  # どの表示区分でも同じ
            self.assertEqual(len(rs), 1, mode)
            self.assertEqual(len(rs[0][-1]["slots"]), 3, mode)
        # 比べる対象には入れないが、ほかのセルが違えば従来どおり別の行
        other = self.with_distinction(2028, "W", self.overview(rec("Wは別の月給。")), salary=[(300000, "official")])
        self.assertEqual(len(self.built(slots[0], other)[0]), 2)

    def test_merge_signature_ignores_slot_distinction_in_every_mode(self):
        slots = [self.with_distinction(2028, "X", self.overview(rec("Xの違い。"))),
                 self.with_distinction(2028, "Y", self.overview(rec("Yの違い。")))]
        for kind in ("rows", "variants"):
            built = bv._build_rows(PROFILES, [self.case(*slots)])
            rows = bv.ViewerRows(built[0])
            rows.variants = {mode: copy.deepcopy(built) for mode in ("00", "01", "10")}
            merged = bv.merge_identical_rows(rows, built[1], built[2])
            self.assertEqual(len(merged[0]), 1, kind)

    def test_payload_indexes_urls_and_notes_for_every_slot_and_carries_the_descriptions(self):
        slots = [self.with_distinction(2028, "X", {"records": [{"value": "Xの違い。", "source": {"kind": "official", "url": "https://x.example"}}],
                                                    "note": "Xの根拠"}),
                 self.with_distinction(2028, "Y", {"records": [{"value": "Yの違い。", "source": {"kind": "unofficial", "url": "https://y.example"}}],
                                                    "note": "Yの根拠"})]
        profiles = {**PROFILES, "A": self.with_overview("A", "配属A", {"records": [
            {"value": "説明。", "source": {"kind": "official", "url": "https://o.example"}}], "note": "概要の根拠"})}
        payload = self.payload_of(bv.build_html(*self.built(*slots, profiles=profiles)))
        resolve = lambda cd: ([payload["urls"][c[3]] for c in cd[0]], [payload["notes"][n[1]] for n in cd[1]])
        row = payload["rows"][0][-1]
        self.assertEqual([resolve(s["slot_distinction"]) for s in row["slots"]],
                         [(["https://x.example"], ["Xの根拠"]), (["https://y.example"], ["Yの根拠"])])
        self.assertEqual(resolve(row["slot"]["slot_distinction"]), (["https://x.example"], ["Xの根拠"]))
        self.assertEqual(resolve(payload["companies"]["A"]["business_overview"]), (["https://o.example"], ["概要の根拠"]))
        self.assertEqual(payload["items"]["business_overview"]["definition"],
                         [bv.BasicInformation.model_fields["business_overview"].description])
        self.assertEqual(payload["items"]["slot_distinction"]["definition"],
                         [bv.ApplicationSlot.model_fields["slot_distinction"].description])
        self.assertTrue(all(payload["items"][k]["label"] and payload["items"][k]["short"] for k in payload["items"]))

    def test_build_html_does_not_mutate_the_inputs_with_the_new_items(self):
        profiles = {**PROFILES, "A": self.with_overview("A", "配属A", self.overview(rec("説明。")))}
        built = self.built(self.with_distinction(2028, "X", self.overview(rec("Xの違い。"))), profiles=profiles)
        before = copy.deepcopy(list(built))
        bv.build_html(*built)
        self.assertEqual(list(built), before)

    # --- JS（node）。実際の関数に最小限の DOM を与えて確かめる ---
    @staticmethod
    def run_panel(built, body):
        html = bv.build_html(*built)
        cut = lambda text, start, end: text.split(start, 1)[1].split(end, 1)[0]
        pieces = {
            "__PAYLOAD__": re.search(r'<script id="data" type="application/json">(.*?)</script>', html, re.S)[1],
            "__EL__": re.search(r"function el\(t,txt,cls\)\{[^\n]+\}", html)[0],
            "__MK__": re.search(r"const MK=[^\n]+", html)[0] + "\n" + re.search(r"const BC=[^\n]+", html)[0] + "\n"
                      + re.search(r"function badges\(e,m\)\{[^\n]+\}", html)[0],
            "__VNODE__": re.search(r"const SHT=[^\n]+", html)[0] + "\n" + re.search(r"function vnode\(c\)\{[^\n]+\}", html)[0],
            "__VALNODE__": "function valNode(c,nb){" + cut(html, "function valNode(c,nb){", "function windowDate"),
            "__WINDOW__": re.search(r"function windowDate\(w,k\)\{[^\n]+\}", html)[0],
            "__REGION__": html[html.index("// --- 会社ごとの収納・展開 ---"):html.index("// --- 会社ごとの収納・展開ここまで ---")],
            "__CELL__": "function cellDetail" + cut(html, "function cellDetail", "function safeUrl"),
            "__SAFE__": re.search(r"function safeUrl\(u\)\{[^\n]+\}", html)[0],
            "__POPUP__": "const SOURCE_WORDS=" + cut(html, "const SOURCE_WORDS=", "function renderNotes"),
            "__NOTES__": "function renderNotes(p,notes){" + cut(html, "function renderNotes(p,notes){", "const COL_MAP="),
            "__PANEL__": "function clickable(" + cut(html, "function clickable(", "// --- 行のホバー"),
            "__BODY__": body,
        }
        script = r"""
const D=__PAYLOAD__;
const NC=D.columns.length,CI=n=>D.columns.indexOf(n),unitOf=i=>{const m=/（(.+)）$/.exec(D.full[i]);return m?m[1]:''};
let view={previous:true,unofficial:true,shift:false,degree:'学士'},shiftOn=false;
const DEGREE_NAMES=['学士','修士','博士'];
const sv=c=>shiftOn&&c[5]?c[5]:null,txt=c=>(sv(c)||c)[0],numeric=new Set(D.numeric);
class Node{constructor(t){this.tag=t;this.children=[];this.className='';this.textContent='';this.classList={add:c=>{this.className=(this.className+' '+c).trim()}}}
 addEventListener(){}append(...xs){this.children.push(...xs)}replaceChildren(...xs){this.children=xs}get firstChild(){return this.children[0]}setAttribute(k,v){this[k]=v}
 cloneNode(deep){const e=new Node(this.tag);e.textContent=this.textContent;e.className=this.className;if(deep)e.children=this.children.map(c=>c.cloneNode?c.cloneNode(true):c);return e}}
const panel=new Node('aside');
const document={createElement:t=>new Node(t),createTextNode:s=>({text:s}),getElementById:()=>panel};
__EL__
__MK__
__VNODE__
const localStorage={getItem(){return null},setItem(){}};
let selected=null,selCol=-1,popups=[];
function render(){}function closePop(){}function openPop(anchor,build){popups.push([anchor,build])}
function narrow(){return false}function closeSheet(){}function setPanel(){}
function popHead(p,title,context,definition){p.head={title,context,definition}}
__REGION__
__VALNODE__
__WINDOW__
__CELL__
__SAFE__
__POPUP__
__NOTES__
__PANEL__
const words=n=>typeof n==='string'?n:n.text!==undefined?n.text:(n.textContent||'')+(n.children||[]).map(words).join('');
const walk=(n,f,out=[])=>{if(n&&n.tag&&f(n))out.push(n);(n.children||[]).forEach(c=>walk(c,f,out));return out};
// 右パネル: 0=スティッキーヘッダ、1=本文（KPI と、見出し付きの節）
const body=()=>panel.children[1],secOf=t=>body().children.find(c=>c.tag==='section'&&words(c.children[0].children[0])===t)||null;
const has=n=>n.className.includes('hasd');
const kpiNodes=()=>body().children.find(c=>c.className==='kpi').children;
const kpiLabel=c=>words(c.children[0].children.length?c.children[0].children[0]:c.children[0]);  // 初任給だけ、ラベル行に学位のセレクトが入る
const slotNode=name=>secOf('枠の違い').children[1].children.find(i=>words(i.children[0].children[0])===name);
const overviewNode=()=>secOf('事業概要').children.find(c=>c.className.startsWith('p-text'));
const factNode=label=>secOf('企業情報（配属先）').children.find(c=>c.tag==='ul').children.find(li=>words(li.children[0])===label);
// 各節の中身: {見出し: ..}
function sections(){
 const slots=secOf('枠の違い'),ov=overviewNode(),facts=secOf('企業情報（配属先）').children.find(c=>c.tag==='ul').children;
 return {titles:body().children.filter(c=>c.tag==='section').map(c=>words(c.children[0].children[0])),
  kpi:kpiNodes().map(c=>[kpiLabel(c),words(c.children[1]),has(c)]),
  overview:[words(ov),has(ov),ov.children[0].className],
  slots:slots?slots.children[1].children.map(i=>i.className==='p-text na'?['記載なし']:[words(i.children[0].children[0]),words(i.children[1]),has(i),i.children[1].children[0].className,words(i.children[0].children[1])]):null,  // 枠名・本文・根拠・本文の class・右のバッジ
  degrees:secOf('初任給（学位別・万円/月）').children[1].children.map(c=>[words(c.children[0].children[0]),words(c.children[1]),has(c),words(c.children[0].children[1])]),  // 学位名・数値・根拠・バッジ
  facts:facts.map(li=>[words(li.children[0]),words(li.children[1]),has(li),li.children[1].className])}}
// 項目（根拠のある部品）をクリックして開くポップアップ（見出し・ブロック）
function popOf(node){popups=[];node.onclick();const b=new Node('div');popups[0][1](b);
 return {head:b.head,headings:walk(b,n=>n.tag==='h3').map(words),displayed:walk(b,n=>n.className==='displayed').map(words),
  rows:walk(b,n=>n.tag==='tbody').flatMap(t=>t.children.map(tr=>tr.children.map(words))),
  notes:walk(b,n=>n.className==='memo').map(m=>m.children.map(words)),blocks:b.children.length}}
__BODY__
"""
        for key in [k for k in pieces if k != "__BODY__"] + ["__BODY__"]:
            script = script.replace(key, pieces[key])
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True)
        assert result.returncode == 0, result.stderr[-2500:]
        return json.loads(result.stdout)

    @unittest.skipUnless(shutil.which("node"), "node is required for JS checks")
    def test_panel_and_slot_popup_show_the_items_through_the_shared_blocks(self):
        profiles = {**PROFILES, "A": self.with_overview("A", "配属A", self.overview(
            rec("情報通信の大手で、基盤系に強い。"), rec("別の説明。", "unofficial"), note="連結の説明 https://more.example"))}
        slots = [self.with_distinction(2028, "X", {"records": [rec("Xは文系向けの枠。")], "note": "Xの根拠 https://x2.example"}),
                 self.with_distinction(2028, "Y", {"records": [rec("Yは理系向けの枠。", "unofficial")]})]
        out = self.run_panel(self.built(*slots, profiles=profiles), """
selected=D.rows[0];renderPanel();
const secs=sections();
const slotPop=metricBlocks(selected,CI('応募枠')).map(b=>[b.name,b.heading,b.shown,b.target,b.merged,b.records.map(r=>[r.value,r.target,r.kind,r.url,r.chosen]),b.notes]);
const srcButton=secOf('事業概要').children[0].children[1];
console.log(JSON.stringify({secs,overviewPop:popOf(overviewNode()),srcPop:popOf(srcButton),xPop:popOf(slotNode('X')),yPop:popOf(slotNode('Y')),slotPop}))
""")
        # 枠の違いは「枠名（上段）＋説明文（下段）」の全幅リスト。印のバッジも他の項目と同じ
        self.assertEqual(out["secs"]["slots"], [["X", "Xは文系向けの枠。", True, "", ""], ["Y", "Yは理系向けの枠。", True, "", "非"]])  # バッジは右（本文と分ける）
        self.assertEqual(out["secs"]["overview"], ["情報通信の大手で、基盤系に強い。", True, ""])  # 事業概要は全幅の文章
        # 何の会社・何の枠かを先に読めるよう、KPI の下は事業概要と枠の違い（数値の節より上）
        self.assertEqual(out["secs"]["titles"][:3], ["事業概要", "枠の違い", "初任給（学位別・万円/月）"])
        self.assertEqual(out["secs"]["titles"], ["事業概要", "枠の違い", "初任給（学位別・万円/月）", "選考工程", "募集回", "企業情報（配属先）"])
        # 応募枠のポップアップ: 枠ごとのブロックの直後に、その枠の枠の違いのブロック
        slot_pop = out["slotPop"]
        self.assertEqual([(b[0], b[1], b[2]) for b in slot_pop],
                         [("応募枠", True, "X"), ("枠の違い", "枠の違い：X（28卒）", "Xは文系向けの枠。"),
                          ("応募枠", True, "Y"), ("枠の違い", "枠の違い：Y（28卒）", "Yは理系向けの枠。")])
        self.assertEqual(slot_pop[1][5], [["Xは文系向けの枠。", "28卒", "公式", "u", True]])
        self.assertEqual(slot_pop[1][6], [["28卒について", "Xの根拠 https://x2.example"]])
        self.assertEqual(slot_pop[3][5], [["Yは理系向けの枠。", "28卒", "非公式", "u", True]])
        # 右パネルからのポップアップ: 列のある項目と同じ見出し・定義・ブロック（値・対象・種類・出典・note）
        x = out["xPop"]
        self.assertEqual(x["head"]["title"], "枠の違い")
        self.assertIn("配属A", x["head"]["context"])
        self.assertEqual(x["head"]["definition"][1:], [bv.ApplicationSlot.model_fields["slot_distinction"].description])
        self.assertEqual(x["displayed"], ["表示中：Xは文系向けの枠。28卒"])
        self.assertEqual(x["rows"][0][1:], ["28卒", "公式", "u"])  # 先頭の列は「✓ 値」。採用レコードはチェック印
        self.assertEqual(x["rows"][0][0], "✓ Xは文系向けの枠。")
        self.assertEqual(x["notes"], [["28卒について", "Xの根拠 https://x2.example"]])
        o = out["overviewPop"]
        self.assertEqual(o["head"]["title"], "事業概要")
        self.assertEqual(o["head"]["definition"][1:], [bv.BasicInformation.model_fields["business_overview"].description])
        self.assertEqual(o["rows"], [["✓ 情報通信の大手で、基盤系に強い。", "—", "公式", "u"], ["別の説明。", "—", "非公式", "u"]])
        self.assertEqual(o["notes"], [["企業情報について", "連結の説明 https://more.example"]])
        self.assertEqual(o["displayed"], ["表示中：情報通信の大手で、基盤系に強い。"])
        self.assertEqual(out["srcPop"], o)  # 見出し右の「出典」は、ブロックのクリックと同じポップアップ

    @unittest.skipUnless(shutil.which("node"), "node is required for JS checks")
    def test_single_slot_popup_uses_a_plain_heading_and_previous_year_candidates_are_labelled(self):
        slots = [self.with_distinction(2028, "X", {"records": [], "note": "今年は書けない"}),
                 self.with_distinction(2027, "X", {"records": [rec("前年のXの違い。")]})]
        out = self.run_panel(self.built(*slots), """
selected=D.rows[0];renderPanel();
console.log(JSON.stringify({secs:sections(),pop:popOf(slotNode('X')),blocks:metricBlocks(selected,CI('応募枠')).map(b=>[b.name,b.heading])}))
""")
        self.assertEqual(out["secs"]["slots"], [["X", "前年のXの違い。", True, "", "前"]])
        self.assertEqual(out["blocks"], [["応募枠", False], ["枠の違い", "枠の違い"]])
        self.assertEqual(out["pop"]["rows"][0][1:], ["27卒・前年度", "公式", "u"])
        self.assertEqual(out["pop"]["notes"], [["28卒について", "今年は書けない"]])

    @unittest.skipUnless(shutil.which("node"), "node is required for JS checks")
    def test_values_that_are_missing_or_absent_are_shown_like_other_items(self):
        profiles = {**PROFILES, "A": self.with_overview("A", "配属A", self.overview(note="事業の説明が見つからない。"))}
        slots = [self.with_distinction(2028, "X", {"records": [], "note": "同じ年度の枠が1つだけ"})]
        out = self.run_panel(self.built(*slots, profiles=profiles), """
selected=D.rows[0];renderPanel();
const blocks=metricBlocks(selected,CI('応募枠')).filter(b=>b.name==='枠の違い').map(b=>[b.shown,b.records.length,b.notes.map(n=>n[1])]);
console.log(JSON.stringify({secs:sections(),overview:popOf(overviewNode()),blocks}))
""")
        self.assertEqual(out["secs"]["slots"], [["記載なし"]])  # すべての枠が未記載なら、控えめに「記載なし」だけ
        self.assertEqual(out["secs"]["overview"], ["—", True, "na"])  # 値は「—」。note があるので根拠は開ける
        self.assertEqual(out["overview"]["rows"], [["—（記録なし）"]])
        self.assertEqual(out["overview"]["displayed"], ["表示中：—（記録なし）"])
        self.assertEqual(out["overview"]["notes"][0][1], "事業の説明が見つからない。")
        self.assertEqual(out["blocks"], [["—（記録なし）", 0, ["同じ年度の枠が1つだけ"]]])  # 枠の根拠は応募枠のポップアップから
        # 項目自体が無いデータ（既存データ）: 「—」で根拠は開けず、描画も壊れない。他の項目の行は従来どおり
        out = self.run_panel(self.built(self.with_distinction(2028, "X", None)), """
selected=D.rows[0];renderPanel();
console.log(JSON.stringify({secs:sections(),slotPop:metricBlocks(selected,CI('応募枠')).map(b=>b.name),ov:overviewBlock(selected)}))
""")
        self.assertEqual(out["secs"]["slots"], [["記載なし"]])
        self.assertEqual(out["secs"]["overview"], ["—", False, "na"])
        self.assertEqual(out["slotPop"], ["応募枠"])
        self.assertIsNone(out["ov"])
        self.assertIn("従業員数（人）", [x[0] for x in out["secs"]["facts"]])

    @unittest.skipUnless(shutil.which("node"), "node is required for JS checks")
    def test_collapsed_company_row_shows_the_company_overview_as_is_and_every_slot_distinction(self):
        profiles = {**PROFILES, "A": self.with_overview("A", "配属A", self.overview(rec("全社の説明。")))}
        slots = [self.with_distinction(2028, "甲", {"records": [rec("甲は文系向け。")]}, salary=[(300000, "official")]),
                 self.with_distinction(2028, "乙", {"records": [rec("乙は理系向け。")]}, salary=[(250000, "official")]),
                 self.with_distinction(2028, "丙", None, salary=[(250000, "official")])]
        out = self.run_panel(self.built(*slots, profiles=profiles), """
const ms=D.rows.filter(r=>r[NC].p==='A'),cr=companyRow(ms);selected=cr;renderPanel();
console.log(JSON.stringify({rows:ms.length,secs:sections(),pop:popOf(slotNode('甲')),slotPop:metricBlocks(cr,CI('応募枠')).map(b=>[b.name,b.heading,b.shown]),
 ov:overviewBlock(cr).shown,pills:panel.children[0].children[1].children.map(words),kpi0:cr[CI('初任給')].slice(0,2)}))
""")
        self.assertEqual(out["rows"], 2)  # 乙と丙は月給が同じで1行に統合、甲は別の行
        # 説明のある枠を先に。説明のない枠は「—」で根拠は開けない
        self.assertEqual(out["secs"]["slots"], [["甲", "甲は文系向け。", True, "", ""], ["乙", "乙は理系向け。", True, "", ""], ["丙", "—", False, "na", ""]])
        self.assertEqual(out["secs"]["overview"][:2], ["全社の説明。", True])
        self.assertEqual(out["ov"], "全社の説明。")
        self.assertEqual(out["pills"], ["甲", "乙", "丙"])  # ヘッダの応募枠は枠ごとのピル
        self.assertEqual(out["kpi0"], ["25–30", 300000])  # 会社行の初任給は 最小–最大（KPI にも出る）
        self.assertEqual(out["secs"]["kpi"][0], ["初任給", "25–30万円/月", True])
        self.assertEqual(out["pop"]["rows"][0][1:], ["28卒", "公式", "u"])
        self.assertEqual([(b[0], b[2]) for b in out["slotPop"]],
                         [("応募枠", "甲"), ("枠の違い", "甲は文系向け。"), ("応募枠", "乙"), ("枠の違い", "乙は理系向け。"), ("応募枠", "丙")])
        self.assertTrue(all(b[1] for b in out["slotPop"]))

    @unittest.skipUnless(shutil.which("node"), "node is required for JS checks")
    def test_panel_layout_has_kpi_first_degree_cards_timeline_and_window_pills(self):
        sl = slot(2028, ["A"], [(300000, "official")], [window("official", "2028-04-01", opens=["2028-03-01"])])
        sl["starting_salary_master"] = {"records": [rec({"monthly_total_yen": 330000})]}
        sl["selection_process"] = {"process": {"records": [rec({"stages": [{"steps": [{"label": "ES"}]}, {"steps": [{"label": "面接"}, {"label": "GD"}]}]})],
                                               "note": "工程の補足"}}
        out = self.run_panel(self.built(sl), """
selected=D.rows[0];renderPanel();
const b=body(),tl=secOf('選考工程'),win=secOf('募集回');
console.log(JSON.stringify({secs:sections(),first:b.children[0].className,head:panel.children[0].className,
 steps:tl.children.find(c=>c.tag==='ol').children.map(words),callout:tl.children.find(c=>c.className==='callout')&&words(tl.children.find(c=>c.className==='callout')),
 win:win.children.filter(c=>c.className==='win').map(w=>[words(w.children[0]),w.children[1].children.map(words)]),
 kpiLabels:kpiNodes().map(kpiLabel),big:kpiNodes()[0].className,select:kpiNodes()[0].children[0].children[1].className+':'+kpiNodes()[0].children[0].children[1].value,
 selectOptions:kpiNodes()[0].children[0].children[1].children.map(o=>o.value)}))
""")
        self.assertEqual(out["head"], "p-head")
        self.assertEqual(out["first"], "kpi")  # KPI は本文の最上部
        self.assertEqual(out["kpiLabels"], ["初任給", "最初の締切", "平均年収", "月残業", "年間休日", "有給取得"])  # 2列×3段（空きマスなし）
        self.assertIn("primary", out["big"])  # 初任給が主役
        self.assertEqual(out["select"], "panel-degree-select:学士")  # 初任給カードのラベル行に学位切替
        self.assertEqual(out["selectOptions"], ["学士", "修士", "博士", "最大"])
        self.assertEqual([d[0] for d in out["secs"]["degrees"]], ["学士", "修士", "博士"])  # 学位別は3列のミニカード
        self.assertEqual(out["secs"]["degrees"][:2], [["学士", "30", True, ""], ["修士", "33", True, ""]])  # 単位は見出しに移した。上段=学位名＋バッジ、下段=数値
        self.assertEqual(out["steps"], ["ES", "面接 ／ GD"])  # 番号付きステップ（番号とラインは CSS）
        self.assertIn("工程の補足", out["callout"])
        self.assertEqual(out["win"], [["—", ["開始28/3/1", "締切28/4/1"]]])

    @unittest.skipUnless(shutil.which("node"), "node is required for JS checks")
    def test_panel_follows_the_previous_year_toggle(self):
        slots = [self.with_distinction(2028, "X", {"records": [], "note": "今年は書けない"}),
                 self.with_distinction(2027, "X", {"records": [rec("前年のXの違い。")]})]
        out = self.run_panel(self.built(*slots), """
selected=D.rows[0];renderPanel();const on=sections().slots;
const v=D.variants['01'];D.rows=D.rows.map((r,i)=>Object.assign([...r],(v.rows||{})[i]||{}));view.previous=false;
selected=D.rows[0];renderPanel();console.log(JSON.stringify({on,off:sections().slots}))
""")
        self.assertEqual(out["on"], [["X", "前年のXの違い。", True, "", "前"]])
        self.assertEqual(out["off"], [["記載なし"]])  # 前年度をオフにすると今年度の Missing（note あり）


class EncryptionTest(unittest.TestCase):
    PASSWORD = "dummy-pass-123"

    def built(self):
        sl = slot(2028, ["A"], [(300000, "official")], name="秘密の応募枠")
        rows, groups, companies = bv.build_rows(PROFILES, [{"recruitment_year": 2028, "publishing_company_id": "P",
                                                           "application_slots": [sl]}])
        return rows, groups, companies, bv.build_html(rows, groups, companies, password=self.PASSWORD)

    def payload(self, html):
        m = re.search(r'<script id="data" type="application/json">(.*?)</script>', html, re.S)
        return json.loads(m.group(1))

    def test_toggle_in_html(self):
        _, _, _, html = self.built()
        self.assertIn('id="shift"', html)
        self.assertIn("前年度の日程を+1年", html)

    def test_round_trip(self):
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
        rows, groups, companies, html = self.built()
        e = self.payload(html)
        self.assertEqual((e["alg"], e["hash"], e["iterations"]), ("AES-256-GCM", "SHA-256", 200_000))
        salt, iv, ct = (base64.b64decode(e[k]) for k in ("salt", "iv", "ct"))
        self.assertEqual((len(salt), len(iv)), (16, 12))
        key = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=e["iterations"]).derive(
            self.PASSWORD.encode())
        import gzip
        self.assertEqual((e["v"], e["zip"]), (2, "gzip"))
        compressed = AESGCM(key).decrypt(iv, ct, None)
        self.assertTrue(compressed.startswith(b"\x1f\x8b"))
        plaintext = gzip.decompress(compressed)
        self.assertLess(len(ct), len(plaintext) // 4)
        data = json.loads(plaintext.decode("utf-8"))
        # 暗号化版の中身は平文版と同一（built_at を除く）。平文版を先に作っても暗号化版が崩れないこと。
        plain = self.payload(bv.build_html(rows, groups, companies))
        self.assertEqual({k: v for k, v in data.items() if k != "built_at"},
                         {k: v for k, v in plain.items() if k != "built_at"})
        self.assertEqual(data["columns"], bv.COLUMNS)

    def test_unsupported_decompression_has_specific_message(self):
        html = self.built()[3]
        self.assertIn("if(!window.DecompressionStream)", html)
        self.assertIn("gzip 展開に対応したブラウザー", html)

    def test_wrong_passphrase_fails(self):
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
        e = self.payload(self.built()[3])
        key = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=base64.b64decode(e["salt"]),
                         iterations=e["iterations"]).derive(b"wrong")
        with self.assertRaises(InvalidTag):
            AESGCM(key).decrypt(base64.b64decode(e["iv"]), base64.b64decode(e["ct"]), None)

    def test_plaintext_absent_from_html(self):
        _, _, _, html = self.built()
        for text in ("採用元社", "配属A", "秘密の応募枠", "30.0"):
            self.assertNotIn(text, html)
    def test_plaintext_build_has_data_and_no_lock(self):
        rows, groups, companies, _ = self.built()
        html = bv.build_html(rows, groups, companies)
        for text in ("採用元社", "秘密の応募枠"):
            self.assertIn(text, html)
        self.assertEqual(len(self.payload(html)["rows"]), len(rows))
        for marker in ('id="lock"', "crypto.subtle", "sessionStorage", "decrypt"):
            self.assertNotIn(marker, html)
        self.assertIsNone(re.search(r"__(STYLES|LOCK_CSS|LOCK_HTML|APP_HIDDEN|APP_JS|BOOT|DATA)__", html))  # 差し込みの記号が残っていない（テスト用の window.__VIEWER_TODAY__ は別）
        self.assertNotIn(" hidden>", html.split('id="app"')[1][:20])
        self.assertEqual(bv.build_html(rows, groups, companies, password="").count("id=\"lock\""), 0)

    def test_plaintext_escapes_script_close(self):
        rows, groups, companies, _ = self.built()
        html = bv.build_html(rows, groups, companies)
        self.assertEqual(html.count("</script>"), 2)

    def test_build_html_ignores_env(self):
        with mock.patch.dict(os.environ, {bv.PASSWORD_ENV: "x"}):
            self.assertIn("採用元社", bv.build_html(*self.built()[:3]))


class ViewerFilesTest(unittest.TestCase):
    """フロントエンドは viewer/ の6ファイルに分かれ、build_viewer.py は読み込んで1枚の HTML にまとめるだけ。"""

    FILES = ("template.html", "styles.css", "app.js", "lock.html", "lock.css", "decrypt.js")

    def html(self, password=None):
        return bv.build_html(*bv.build_rows(PROFILES, [{"recruitment_year": 2028, "publishing_company_id": "P",
                                                        "application_slots": [slot(2028, ["A"], [(300000, "official")])]}]),
                             password=password)

    def test_the_six_files_are_the_only_source_of_the_page(self):
        for name in self.FILES:
            self.assertTrue((bv.VIEWER_DIR / name).is_file(), name)
        self.assertEqual(bv.STYLES, (bv.VIEWER_DIR / "styles.css").read_text(encoding="utf-8"))
        self.assertEqual(bv.APP_JS, (bv.VIEWER_DIR / "app.js").read_text(encoding="utf-8"))
        self.assertEqual(bv.LOCK_HTML, (bv.VIEWER_DIR / "lock.html").read_text(encoding="utf-8"))
        self.assertEqual(bv.LOCK_CSS, (bv.VIEWER_DIR / "lock.css").read_text(encoding="utf-8"))
        self.assertEqual(bv.DECRYPT_JS, (bv.VIEWER_DIR / "decrypt.js").read_text(encoding="utf-8"))
        self.assertEqual(bv.TEMPLATE, (bv.VIEWER_DIR / "template.html").read_text(encoding="utf-8"))
        plain, locked = self.html(), self.html("pw")
        for part in (bv.STYLES, bv.APP_JS):
            self.assertIn(part, plain)
            self.assertIn(part, locked)
        self.assertIn(bv.LOCK_CSS, locked)
        self.assertNotIn(bv.LOCK_CSS, plain)
        self.assertIn(bv.DECRYPT_JS, locked)
        self.assertNotIn(bv.DECRYPT_JS, plain)

    def test_python_source_no_longer_embeds_the_front_end(self):
        source = (bv.WORKSPACE_ROOT / "scripts" / "build_viewer.py").read_text(encoding="utf-8")
        self.assertLess(len(source.splitlines()), 1200)
        for gone in ("function buildHeader", "#pop{position:fixed", "<!doctype html>"):
            self.assertNotIn(gone, source)

    def test_page_is_a_single_offline_file(self):
        for html in (self.html(), self.html("pw")):
            self.assertEqual(len(re.findall(r"<script[ >]", html)), 2)
            self.assertNotIn("<script src", html)
            self.assertNotIn("<link", html)
            self.assertNotIn("@import", html)
            self.assertIsNone(re.search(r"""(?:src|href)=["']https?://""", html))
            self.assertIsNone(re.search(r"url\(\s*['\"]?https?:", html))  # CSS の外部参照もない（data: URI のみ）
            self.assertNotIn("fonts.googleapis", html)
            self.assertIsNone(re.search(r"https?://[^\"'\s]*cdn", html, re.I))

    def test_design_tokens_for_light_and_dark(self):
        css = bv.STYLES
        light = re.search(r":root\{(.*?)\n\}", css, re.S)[1]
        dark = re.search(r'html\[data-theme="dark"\]\{(.*?)\n\}', css, re.S)[1]
        for token in ("--bg:#f8f9fb", "--surface:#ffffff", "--surface-subtle:#f3f4f6", "--surface-hover:#f1f5f9",
                      "--text-primary:#111827", "--text-secondary:#4b5563", "--text-muted:#6b7280",
                      "--border:#e5e7eb", "--border-strong:#d1d5db",
                      "--accent:#0f766e", "--accent-soft:rgba(15,118,110,.08)", "--accent-border:rgba(15,118,110,.28)", "--accent-fg:#ffffff",
                      "--link:#2563eb", "--prev-fg:#2563eb", "--prev-bg:rgba(37,99,235,.09)",
                      "--unoff-fg:#b45309", "--unoff-bg:rgba(217,119,6,.11)", "--unoff-border:rgba(217,119,6,.28)",
                      "--multi-fg:#0f766e", "--multi-bg:rgba(15,118,110,.10)"):
            self.assertIn(token, light)
        for token in ("--bg:#0b0e14", "--surface:#11161f", "--surface-subtle:#171d29", "--surface-hover:#1c2433",
                      "--text-primary:#f3f4f6", "--text-secondary:#9ca3af", "--text-muted:#6b7280",
                      "--border:#1f2937", "--border-strong:#374151",
                      "--accent:#2dd4bf", "--accent-soft:rgba(45,212,191,.10)", "--accent-border:rgba(45,212,191,.30)", "--accent-fg:#042f2e",
                      "--link:#60a5fa", "--prev-fg:#7cb3ff", "--prev-bg:rgba(124,179,255,.13)",
                      "--unoff-fg:#fbbf24", "--unoff-bg:rgba(245,158,11,.15)", "--unoff-border:rgba(245,158,11,.32)",
                      "--multi-fg:#2dd4bf", "--multi-bg:rgba(45,212,191,.14)"):
            self.assertIn(token, dark)
        # OS の設定（既定）と、手動の切替（html[data-theme]）の両方
        self.assertIn("@media (prefers-color-scheme:dark)", css)
        self.assertIn(':root:not([data-theme="light"])', css)
        self.assertIn('html[data-theme="light"]', css)
        self.assertIn('Inter,-apple-system,BlinkMacSystemFont,"Hiragino Sans","Hiragino Kaku Gothic ProN","Noto Sans JP",system-ui,sans-serif', css)
        self.assertIn("font-variant-numeric:tabular-nums", css)
        # 値の印は専用色。社名・応募枠に --link は使わない。橙の点線の下線は廃止
        for selector in (r"\.c0\{[^}]*\}", r"\.c1\{[^}]*\}"):
            self.assertNotIn("var(--link)", re.search(selector, css)[0])
        self.assertIn(".mk-u{background:var(--unoff-bg);padding:1px 5px;border-radius:4px}", css)
        self.assertNotIn("underline dotted", css)
        self.assertIn(".mk-m-dot{margin-left:2px;font-size:9px;font-weight:700;color:var(--multi-fg);vertical-align:super", css)
        self.assertIn("td.pv:not(.c0),.mk-p{color:var(--prev-fg)}", css)
        self.assertIn("left:calc(var(--col0-w) + var(--col1-w) + 12px)", css)  # グループ見出しのラベルは固定列の右に貼り付く
        self.assertIn("--panel-w:420px", css)
        self.assertIn("@media (max-width:1180px){:root{--panel-w:360px}}", css)
        self.assertIn("@media (max-width:840px)", css)

    def test_template_has_the_slim_top_area_and_controls(self):
        html = self.html()
        top = re.search(r'<header class="topbar">.*?</header>', html, re.S)[0]
        for ident in ('id="info"', 'id="help-btn"', 'id="theme-btn"', 'id="panel-toggle"', 'id="built-at"'):
            self.assertIn(ident, top)
        self.assertIn("企業調査一覧", top)
        toolbar = re.search(r'<div class="toolbar" id="toolbar">.*?<div class="layout"', html, re.S)[0]
        # ツールバーは画面全体に効く操作だけ。列・学位・開閉は、影響範囲の最小のスコープ（見出し・右パネル）にある
        for ident in ('id="q"', 'id="q-clear"', 'id="industry-filter"', 'id="reset-btn"', 'id="previous"', 'id="shift-wrap"',
                      'id="shift"', 'id="unofficial"', 'id="filter-toggle"'):
            self.assertIn(ident, toolbar)
        for gone in ('id="degree-seg"', 'id="cols-btn"', 'id="cols-menu"', 'id="toggle-all-btn"', "表示列", "学位別3列", "要約1列",
                     "すべて展開", "data-breakdown", "fold-s", "fold-i"):
            self.assertNotIn(gone, toolbar)
        self.assertIn("すべての業種", toolbar)
        self.assertEqual(len(re.findall(r"<button", toolbar)), 3)  # クリア・リセット・モバイルの絞込（絞込・表示）だけ
        self.assertEqual(len(re.findall(r"<select", toolbar)), 1)  # 業種フィルタだけ
        self.assertNotIn("<h1", toolbar)
        # 従来の大きなタイトル・注意文・常設の凡例バーはない。注意文と使い方はダイアログに収める
        body = html.split("<body>", 1)[1]
        self.assertNotIn('class="notice"', body)
        self.assertNotIn("details class=\"legend\"", body)
        dialog = re.search(r'<dialog id="help-modal".*?</dialog>', html, re.S)[0]
        self.assertIn("調査は AI（GPT-6 luna）が自動で行ったもので、誤りを含むことがあります。", dialog)
        for text in ("値の優先順位", "表の操作", "会社行", "「日程+1年」"):
            self.assertIn(text, dialog)
        footer = re.search(r'<footer class="legend-bar">.*?</footer>', html, re.S)[0]
        for text in ("青字", "前年度", "淡橙", "非公式", "同順位に他候補", "左と同額",
                     "セルクリックで根拠・出典 / 列見出しクリックで並び替え"):
            self.assertIn(text, footer)
        self.assertIn('id="panel"', html)
        self.assertIn('id="sheet-backdrop"', html)

    def test_header_has_no_info_button_and_expand_buttons_sit_where_they_add_no_width(self):
        js = bv.APP_JS
        header = js.split("function buildHeader(){", 1)[1].split("// --- 表示区分は", 1)[0]
        source = js.split("function colExpand", 1)[1].split("function buildHeader", 1)[0] + header + js.split("function allToggle", 1)[1].split("function applySpans", 1)[0]
        self.assertEqual(sorted(re.findall(r"el\('button',undefined,'([a-z-]+)'\)", source)), ["col-exp", "gfold", "head-all-tog"])  # i ボタンはない
        for glyph in ("▸", "▾"):
            self.assertNotIn("el('button','" + glyph, js)
        self.assertIn("stroke-width=\"2.2\" stroke-linecap=\"round\" stroke-linejoin=\"round\"", js)
        self.assertIn("const CHEV={right:'M6 3.5L10.5 8L6 12.5',down:'M3.5 6L8 10.5L12.5 6'}", js)
        # 配置: 初任給＝1行目のラベルの横、それ以外（学士など・選考・業種）＝2行目
        self.assertIn("if(exp&&x.r==='max')t1.append(exp);", header)
        self.assertIn("else if(unitOf(i)||exp){const u2=el('div',undefined,'unit');if(unitOf(i))u2.append(el('span',unitOf(i)));if(exp)u2.append(exp);inner.append(u2)}", header)
        for role in ("smax:[", "max:[", "imax:[", "x.r==='deg'&&!fold.d[x.k]"):
            self.assertIn(role, js)
        for flag in ("fold.s=true", "fold.e=true", "fold.i=true", "fold.d[x.k]=true"):
            self.assertIn(flag, js)
        # ラベル行が全列で一直線: 上寄せ＋段数に応じた padding-top、ラベル行は固定高さ
        self.assertIn("th.style.paddingTop=(HH*(H-1-L)+7)+'px'", js)
        self.assertIn("th.ch{position:sticky;cursor:pointer;vertical-align:top}", bv.STYLES)
        self.assertIn("th.ch .t1{display:flex;align-items:center;gap:4px;height:22px", bv.STYLES)
        self.assertIn("thead tr{height:28px}thead tr:last-child,thead tr:last-child th{height:50px}", bv.STYLES)
        self.assertIn("th.ch .unit{display:flex;align-items:center;gap:4px;height:20px", bv.STYLES)
        self.assertIn("HH=28", js)
        self.assertIsNone(re.search(r"\.th-i(?![-\w])", bv.STYLES))
        self.assertIn(".col-exp{width:20px;height:20px}", bv.STYLES)  # 列展開は 20px 角（全開閉ボタンは 22px）
        self.assertIn(".col-exp,.head-all-tog{flex:none;display:inline-flex;align-items:center;justify-content:center;width:22px;height:22px;", bv.STYLES)
        self.assertIn("border-radius:5px", re.search(r"\.col-exp,\.head-all-tog\{[^}]*\}", bv.STYLES)[0])

    def test_column_lookup_is_a_map_and_uniq_avoids_json_for_identical_references(self):
        js = bv.APP_JS
        self.assertIn("const COL_MAP=new Map(D.columns.map((c,i)=>[c,i])),CI=n=>{const i=COL_MAP.get(n);return i===undefined?-1:i}", js)
        self.assertNotIn("CI=n=>D.columns.indexOf(n)", js)
        line = re.search(r"const uniq=xs=>\{[^\n]+\};", js)[0]
        if shutil.which("node"):
            script = line + """
const a={x:1},b={x:1},c={x:2};let calls=0;const J=JSON.stringify;JSON.stringify=v=>{calls++;return J(v)};
const out={same:uniq([a,a,a]),sameCalls:calls,strings:uniq(['前','前','']),byValue:uniq([a,b,c]),one:uniq([])};
console.log(J({same:out.same,sameCalls:out.sameCalls,strings:out.strings,byValue:out.byValue,one:out.one}))"""
            out = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout)
            self.assertEqual(out["same"], [{"x": 1}])
            self.assertEqual(out["sameCalls"], 0)  # 同じ参照だけなら JSON にしない
            self.assertEqual(out["strings"], ["前", ""])
            self.assertEqual(out["byValue"], [{"x": 1}, {"x": 2}])  # 値が同じで参照の違うものは、従来どおり値で1つにする
            self.assertEqual(out["one"], [])
        self.assertIn("const hayOf=r=>r.hay??(r.hay=text(r))", js)  # 検索用の文字列は検索するときに1度だけ作る
        self.assertNotIn("D.rows.forEach(r=>r.hay=text(r))", js)

    def test_approx_mark_and_mobile_help_label(self):
        css = bv.STYLES
        self.assertIn(".approx{margin-left:2px;color:var(--text-muted);font-size:11px;font-weight:400}", css)
        self.assertIn(".mk-u+.approx{margin-left:-3px}", css)  # .mk-u の右余白を打ち消して、間隔を均一に
        self.assertNotIn("rmore", bv.APP_JS + css)
        self.assertIn('<span class="lbl-short">注意・使い方</span>', bv.TEMPLATE)
        self.assertIn(".lbl-short{display:none}", css)
        self.assertIn("#built-at,.lbl-long{display:none}.lbl-short{display:inline}", css)
        self.assertIn("#pop .record-table th:nth-child(1){width:39%}#pop .record-table th:nth-child(2){width:23%}"
                      "#pop .record-table th:nth-child(3){width:12%}#pop .record-table th:nth-child(4){width:26%}", css)

    def test_lock_page_keeps_the_decryption_spec_and_ids(self):
        for ident in ('id="lock"', 'id="lockform"', 'id="pw"', 'id="lockerr"', 'id="lockbtn"'):
            self.assertIn(ident, bv.LOCK_HTML)
        js = bv.DECRYPT_JS
        for text in ("PBKDF2", "'AES-GCM'", "DecompressionStream('gzip')", "sessionStorage", "SK='viewerKey'", "deriveBits",
                     "hash:E.hash", "iterations:Number(E.iterations)", "start(D)"):
            self.assertIn(text, js)
        self.assertIn("var(--accent)", bv.LOCK_CSS)  # 新しいカラーシステムの変数だけを使う
        self.assertNotIn("var(--line", bv.LOCK_CSS)
        self.assertNotIn("var(--hl", bv.LOCK_CSS)


def win(name, opens=(), deadlines=(), kind="official", later=False):
    """募集回。opens / deadlines は ISO 文字列か DateRange。later=True は締切が後日案内。"""
    w = {"window_name": name, "source": {"kind": kind, "url": "u"}}
    if opens:
        w["application_open_date"] = {"records": [rec(dr(o), kind) for o in opens]}
    if deadlines:
        w["application_deadline_date"] = {"records": [rec(dr(d), kind) for d in deadlines]}
    if later:
        w["application_deadline_date"] = {"announced_later": {"source": {"kind": kind, "url": "u"}}}
    return w


class WindowFlagsTest(unittest.TestCase):
    """募集回ごとの end / end1 / oc / dc（「締切済みを除外」の判定と、日程セルの選び直しの材料）。"""

    def flags(self, w, prev=False):
        return bv.window_flags(w, prev)

    def test_end_is_the_latest_of_a_range_and_the_latest_of_several_records(self):
        f = self.flags(win("1次", deadlines=[{"earliest": "2026-12-01", "latest": "2026-12-10"}]))
        self.assertEqual(f["end"], "2026-12-10")  # 幅のある日付（26/12月上旬）は終端
        self.assertEqual(self.flags(win("1次", deadlines=["2026-12-05"]))["end"], "2026-12-05")  # 日なら earliest=latest
        f = self.flags(win("1次", deadlines=["2026-11-01", {"earliest": "2026-12-01", "latest": "2026-12-10"}, "2026-11-20"]))
        self.assertEqual(f["end"], "2026-12-10")  # 同じ回に複数の締切があれば、最も遅い終端
        only_earliest = win("1次")
        only_earliest["application_deadline_date"] = {"records": [rec({"earliest": "2026-12-01"})]}
        self.assertEqual(self.flags(only_earliest)["end"], "2026-12-01")  # latest がなければ earliest
        self.assertNotIn("end1", f)  # +1年は前年度の回だけ

    def test_undated_windows_have_no_end_so_they_are_never_removed(self):
        for w in (win("未定"), win("後日", later=True), win("開始だけ", opens=["2026-04-01"])):
            self.assertNotIn("end", self.flags(w))
            self.assertNotIn("end1", self.flags(w, True))
        self.assertEqual(self.flags(win("後日", later=True))["dc"], ["後日案内", None])
        self.assertNotIn("oc", self.flags(win("後日", later=True)))  # 開始日の記録はない
        self.assertNotIn("dc", self.flags(win("開始だけ", opens=["2026-04-01"])))

    def test_end1_shifts_the_previous_year_by_a_year_with_leap_day(self):
        f = self.flags(win("1次", deadlines=["2027-05-05"]), True)
        self.assertEqual((f["end"], f["end1"]), ("2027-05-05", "2028-05-05"))
        f = self.flags(win("1次", deadlines=["2028-02-29"]), True)
        self.assertEqual(f["end1"], "2029-02-28")  # 2/29 は翌年に無いので 2/28（shift_range と同じ）
        f = self.flags(win("1次", deadlines=[{"earliest": "2027-12-25", "latest": "2028-01-05"}]), True)
        self.assertEqual((f["end"], f["end1"]), ("2028-01-05", "2029-01-05"))  # 終端を +1年
        self.assertEqual(self.flags(win("1次", deadlines=["2027-05-05"]), False).get("end1"), None)

    def test_cell_candidates_use_the_table_notation(self):
        w = win("1次", opens=["2027-03-01", "2027-02-01"], deadlines=[{"earliest": "2027-05-01", "latest": "2027-05-10"}])
        f = self.flags(w, True)
        self.assertEqual(f["oc"], ["27/2/1", "2027-02-01", ["28/2/1", "2028-02-01"]])  # 回の中で最も早い開始日。前年度は +1年
        self.assertEqual(f["dc"], ["27/5上", "2027-05-01", ["28/5上", "2028-05-01"]])
        cur = self.flags(w, False)
        self.assertEqual(cur["oc"], ["27/2/1", "2027-02-01", None])
        self.assertEqual(cur["dc"][2], None)
        # window_date_cell と同じ表記・同じキー
        slot_ = slot(2028, ["A"], windows=[w])
        self.assertEqual(bv.window_date_cell([(slot_, False)], "application_open_date")[:2], cur["oc"][:2])
        self.assertEqual(bv.window_date_cell([(slot_, False)], "application_deadline_date")[:2], cur["dc"][:2])

    def test_detail_windows_carry_the_flags_and_keep_the_existing_keys(self):
        sl = slot(2027, ["A"], windows=[win("1次", ["2027-03-01"], ["2027-04-01"]), win("2次", ["2027-05-01"], later=True)])
        d = bv.detail("t", [(sl, True)])
        first, second = d["windows"]
        for key in ("name", "open", "deadline", "open1", "deadline1"):
            self.assertIn(key, first)
        self.assertEqual((first["end"], first["end1"]), ("2027-04-01", "2028-04-01"))
        self.assertEqual(first["oc"][:2], ["27/3/1", "2027-03-01"])
        self.assertNotIn("end", second)
        self.assertEqual(second["dc"], ["後日案内", None])
        self.assertEqual(d["wmarks"], "前")

    def test_windows_follow_the_same_tier_as_the_table_cells(self):
        # 今年度公式の回に日付が何もなく、前年度公式の回に日付がある: 表のセルは前年度から採るので、右パネルの回も前年度から
        cur = slot(2028, ["A"], windows=[win("今年度の回")])
        prev = slot(2027, ["A"], windows=[win("前年度の回", ["2027-03-01"], ["2027-04-01"])])
        slots = [(cur, False), (prev, True)]
        d = bv.detail("t", slots)
        self.assertEqual([w["name"] for w in d["windows"]], ["前年度の回"])
        self.assertEqual(d["wmarks"], "前")
        self.assertNotIn("wfb", d)
        self.assertEqual(bv.window_date_cell(slots, "application_deadline_date")[:3], ["27/4/1", "2027-04-01", "前"])
        # どの組にも日付がなければ、従来どおり回を持つ最初の組
        d = bv.detail("t", [(cur, False), (slot(2027, ["A"], windows=[win("前年度の回")]), True)])
        self.assertEqual([w["name"] for w in d["windows"]], ["今年度の回"])

    def test_a_cell_from_another_tier_than_the_windows_gets_its_own_windows_in_wfb(self):
        # 開始日は今年度公式、締切は前年度公式にしかない
        cur = slot(2028, ["A"], windows=[win("今年度の回", ["2028-03-01"])])
        prev = slot(2027, ["A"], windows=[win("前年度の回", [], ["2027-04-01"])])
        slots = [(cur, False), (prev, True)]
        d = bv.detail("t", slots)
        self.assertEqual([w["name"] for w in d["windows"]], ["今年度の回"])
        self.assertNotIn("oc", d.get("wfb", {}))
        self.assertEqual(d["wfb"]["dc"]["m"], "前")  # 締切のセルの組（前年度公式）の回
        self.assertEqual(d["wfb"]["dc"]["ws"][0]["end"], "2027-04-01")
        self.assertEqual(d["wfb"]["dc"]["ws"][0]["end1"], "2028-04-01")
        self.assertEqual(bv.window_date_cell(slots, "application_deadline_date")[:3], ["27/4/1", "2027-04-01", "前"])

    def test_table_cells_equal_the_choice_from_all_windows_in_every_combination(self):
        """除外なしで全回が有効なら、windows（か wfb）から選び直した日程は、表のセルと一致する（食い違いを作らない）。"""
        dated = lambda name, y: win(name, [f"{y}-03-01", f"{y}-03-15"], [f"{y}-04-01"])
        combos = [
            [(slot(2028, ["A"], windows=[dated("a", 2028), dated("b", 2028)]), False)],
            [(slot(2028, ["A"], windows=[win("a")]), False), (slot(2027, ["A"], windows=[dated("p", 2027)]), True)],
            [(slot(2028, ["A"], windows=[win("a", ["2028-03-01"])]), False), (slot(2027, ["A"], windows=[win("p", [], ["2027-04-01"])]), True)],
            [(slot(2028, ["A"], windows=[win("a", [], later=True)]), False), (slot(2027, ["A"], windows=[dated("p", 2027)]), True)],
            [(slot(2028, ["A"], windows=[win("a", ["2028-03-01"], [], "unofficial")]), False), (slot(2027, ["A"], windows=[dated("p", 2027)]), True)],
            [(slot(2028, ["A"], windows=[win("a")]), False)],
            [(slot(2028, ["A"], windows=[]), False)],
        ]
        for slots in combos:
            d = bv.detail("t", slots)
            for key, field in (("oc", "application_open_date"), ("dc", "application_deadline_date")):
                fb = (d.get("wfb") or {}).get(key)
                ws, marks = (fb["ws"], fb["m"]) if fb else (d["windows"], d["wmarks"])
                cs = [w[key] for w in ws if key in w]
                dated_cs = [c for c in cs if c[1] is not None]
                got = (min(dated_cs, key=lambda c: c[1])[:2] + [marks]) if dated_cs else ["後日案内", None, marks] if cs else ["—", None, ""]
                expected = bv.window_date_cell(slots, field)
                self.assertEqual(got, expected[:3], (key, [w["window_name"] for s, _ in slots for w in s["application_windows"]["records"]]))


@unittest.skipUnless(shutil.which("node"), "node is required for JS checks")
class ExcludePastLogicTest(unittest.TestCase):
    """「締切済みを除外」の判定・日程セルの選び直し（JS）。実際の関数を、最小限の環境で動かして確かめる。"""

    @staticmethod
    def run_js(body, columns=("配属先", "最初の募集開始", "最初の締切")):
        html = bv.build_html(*bv.build_rows(PROFILES, []))
        block = html.split("// --- 締切済みの除外：", 1)[1].split("// --- 締切済みの除外ここまで ---", 1)[0]
        script = ("const D={today:undefined,columns:%s};const NC=D.columns.length,CI=n=>D.columns.indexOf(n);"
                  "let view={excludePast:true},shiftOn=false;const window={};\n"
                  "//%s\nconsole.log(JSON.stringify((()=>{%s})()))" % (json.dumps(list(columns), ensure_ascii=False), block, body))
        # window は typeof 判定で読む。node には無いので、各テストで globalThis.window を用意する
        script = script.replace("const window={};", "globalThis.window={};")
        result = subprocess.run(["node", "-e", script], capture_output=True, text=True)
        assert result.returncode == 0, result.stderr[-1500:]
        return json.loads(result.stdout)

    def test_today_comes_from_the_test_hook_then_the_payload_then_the_local_date(self):
        out = self.run_js("""
const local=(()=>{const d=new Date(),p=n=>String(n).padStart(2,'0');return d.getFullYear()+'-'+p(d.getMonth()+1)+'-'+p(d.getDate())})();
const a=todayIso();window.__VIEWER_TODAY__='2027-06-15';const b=todayIso();D.today='2030-01-02';const c=todayIso();window.__VIEWER_TODAY__='';const e=todayIso();
return {a,local,b,c,e}""")
        self.assertEqual(out["a"], out["local"])  # ローカル日付（YYYY-MM-DD・ゼロ埋め）
        self.assertRegex(out["a"], r"^\d{4}-\d{2}-\d{2}$")
        self.assertEqual(out["b"], "2027-06-15")  # テスト用フック
        self.assertEqual(out["c"], "2027-06-15")
        self.assertEqual(out["e"], "2030-01-02")  # フックが空なら D.today

    def test_a_window_is_past_only_when_its_end_is_before_today(self):
        out = self.run_js("""
const t='2027-06-15',w=(end,end1)=>({end,end1});
const off=[w('2027-06-14'),w('2027-06-15'),w('2027-06-16'),w(undefined),w(null),{}].map(x=>isPastWindow(x,t));
shiftOn=true;
const on=[w('2027-06-14','2028-06-14'),w('2027-06-14','2027-06-20'),w('2026-08-31','2027-08-31'),w('2026-08-31'),w(undefined,'2000-01-01')].map(x=>isPastWindow(x,t));
return {off,on}""")
        self.assertEqual(out["off"], [True, False, False, False, False, False])  # 締切が今日の回は残す。未記載・未定は残す
        self.assertEqual(out["on"], [False, False, False, True, True])  # +1年のときは end1 で判定（end が過去でも end1 が未来なら残る）。end1 がなければ end

    def test_next_active_window_moves_up_and_marks_and_shift_follow(self):
        out = self.run_js("""
const w1={end:'2027-05-01',oc:['27/4/1','2027-04-01',null],dc:['27/5/1','2027-05-01',null]},w2={end:'2027-07-01',oc:['27/6/1','2027-06-01',null],dc:['27/7/1','2027-07-01',null]};
const d={windows:[w1,w2],wmarks:'非'};todayStr='2027-06-15';
const first=[activeDateCell(d,'oc'),activeDateCell(d,'dc')];                      // 1次は終了、2次は受付中
todayStr='2027-03-01';const all=[activeDateCell(d,'oc'),activeDateCell(d,'dc')];  // どれも終了していない: 最も早い日
todayStr='2027-08-01';const none=[activeDateCell(d,'oc'),activeDateCell(d,'dc')]; // すべて終了
const undated={windows:[{end:'2027-01-01',dc:['27/1/1','2027-01-01',null]},{name:'未定'},{dc:['後日案内',null]}],wmarks:''};todayStr='2027-06-15';
const later=[activeDateCell(undated,'dc'),activeDateCell(undated,'oc')];          // 日付の回が終了、後日案内は残る
const prev={windows:[{end:'2026-08-31',end1:'2027-08-31',dc:['26/8/31','2026-08-31',['27/8/31','2027-08-31']],oc:['26/6/1','2026-06-01',['27/6/1','2027-06-01']]}],wmarks:'前'};
const off=[activeDateCell(prev,'dc')];shiftOn=true;const on=[activeDateCell(prev,'dc'),activeDateCell(prev,'oc')];
const fb={windows:[{end:'2000-01-01',oc:['00/1/1','2000-01-01',null]}],wmarks:'',wfb:{dc:{m:'前',ws:[{end:'2027-09-01',dc:['27/9/1','2027-09-01',null]}]}}};
return {first,all,none,later,off,on,fb:[activeDateCell(fb,'dc'),activeDateCell(fb,'oc')]}""")
        self.assertEqual(out["first"], [["27/6/1", "2027-06-01", "非", "", "", None], ["27/7/1", "2027-07-01", "非", "", "", None]])  # 2次へ繰り上がる。印は組の印
        self.assertEqual(out["all"][0][:2], ["27/4/1", "2027-04-01"])
        self.assertEqual(out["all"][1][:2], ["27/5/1", "2027-05-01"])
        self.assertEqual(out["none"], [["—", None, "", "", ""], ["—", None, "", "", ""]])
        self.assertEqual(out["later"], [["後日案内", None, "", "", ""], ["—", None, "", "", ""]])  # 日付の回が終了しても、後日案内の回は残る（開始日の記録はない）
        self.assertEqual(out["off"], [["—", None, "", "", ""]])  # +1年なし: 26/8/31 は過去
        self.assertEqual(out["on"][0], ["26/8/31", "2026-08-31", "前", "", "", ["27/8/31", "2027-08-31"]])  # +1年あり: 27/8/31 は未来。ずらした表示を持つ
        self.assertEqual(out["on"][1][5], ["27/6/1", "2027-06-01"])
        self.assertEqual(out["fb"][0][:3], ["27/9/1", "2027-09-01", "前"])  # 別の組から採るセルは wfb の回で選ぶ
        self.assertEqual(out["fb"][1][0], "—")  # 開始日の組（右パネルの回）は終了している

    def test_apply_changes_only_the_two_date_columns_of_rows_with_windows_and_only_when_on(self):
        out = self.run_js("""
const mk=()=>[['A',null,''],['26/1/1','2026-01-01',''],['26/2/1','2026-02-01',''],{windows:[{end:'2026-03-01',oc:['26/1/1','2026-01-01',null],dc:['26/2/1','2026-02-01',null]}],wmarks:''}];
const noWin=['B',['x',1,''],['y',2,''],{windows:[],wmarks:''}];
D.rows=[mk(),noWin];window.__VIEWER_TODAY__='2026-06-01';
view.excludePast=false;applyExcludePast();const off=JSON.stringify(D.rows)+todayStr;
view.excludePast=true;applyExcludePast();
return {off,row:D.rows[0].slice(0,3),noWin:D.rows[1].slice(0,3),today:todayStr}""", columns=("配属先", "最初の募集開始", "最初の締切"))
        self.assertIn("26/1/1", out["off"])  # オフでは何も変えない（基準日だけ決める）
        self.assertEqual(out["row"], [["A", None, ""], ["—", None, "", "", ""], ["—", None, "", "", ""]])  # 全回が終了: 行は残り、日程は —
        self.assertEqual(out["noWin"], ["B", ["x", 1, ""], ["y", 2, ""]])  # 募集回が無い行は元のセルのまま
        self.assertEqual(out["today"], "2026-06-01")


class MainOutputsTest(unittest.TestCase):
    def run_main(self, args, env_password):
        env = {k: v for k, v in os.environ.items() if k != bv.PASSWORD_ENV}
        if env_password is not None:
            env[bv.PASSWORD_ENV] = env_password
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as d:
            data = Path(d)
            (data / "companies").mkdir()
            (data / "recruitment_cases").mkdir()
            with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(bv, "DATA_DIR", data), \
                    contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                code = bv.main(args)
        return code, err.getvalue()

    def test_without_password_only_plain_is_written(self):
        plain = bv.WORKSPACE_ROOT / "tmp" / "test_viewer_plain" / "index.html"
        enc = bv.WORKSPACE_ROOT / "tmp" / "test_viewer_plain" / "enc.html"
        self.addCleanup(shutil.rmtree, plain.parent, True)
        for value in (None, ""):
            code, err = self.run_main(["--plain-output", str(plain), "--output", str(enc)], value)
            self.assertEqual(code, 0)
            self.assertIn(bv.PASSWORD_ENV, err)
            self.assertTrue(plain.exists())
            self.assertFalse(enc.exists())

    def test_with_password_writes_both(self):
        plain = bv.WORKSPACE_ROOT / "tmp" / "test_viewer_both" / "index.html"
        enc = bv.WORKSPACE_ROOT / "tmp" / "test_viewer_both" / "enc.html"
        self.addCleanup(shutil.rmtree, plain.parent, True)
        code, _ = self.run_main(["--plain-output", str(plain), "--output", str(enc)], EncryptionTest.PASSWORD)
        self.assertEqual(code, 0)
        self.assertNotIn('id="lock"', plain.read_text(encoding="utf-8"))
        self.assertIn('id="lock"', enc.read_text(encoding="utf-8"))

    def test_guard_rejects_non_ignored_paths(self):
        in_repo = bv.WORKSPACE_ROOT / "scripts" / "_plain_guard_test.html"
        with tempfile.TemporaryDirectory() as outside:
            for path in (in_repo, Path(outside) / "index.html"):
                enc = Path(outside) / "enc.html"
                code, err = self.run_main(["--plain-output", str(path), "--output", str(enc)], "pw")
                self.assertEqual(code, 1)
                self.assertIn("git", err)
                self.assertFalse(path.exists())
                self.assertFalse(enc.exists())

    def test_defaults(self):
        self.assertEqual(bv.DEFAULT_OUTPUT, bv.WORKSPACE_ROOT / "site" / "index.html")
        self.assertEqual(bv.DEFAULT_PLAIN_OUTPUT, bv.WORKSPACE_ROOT / "tmp" / "viewer" / "index.html")
        self.assertTrue(bv.is_git_ignored(bv.DEFAULT_PLAIN_OUTPUT))


try:
    from playwright.sync_api import sync_playwright
except ImportError:  # ブラウザーでの確認は、playwright があるときだけ行う
    sync_playwright = None


def many_rows_html(rows=120):
    """スクロールできる行数（応募枠ごとに初任給の違う rows 行）を持つ平文ページ。"""
    slots = [slot(2028, ["A"], [(300000 + i * 1000, "official")], [window("official", "2028-04-01")], name=f"枠{i:03d}")
             for i in range(rows)]
    built = bv.build_rows(PROFILES, [{"recruitment_year": 2028, "publishing_company_id": "P", "application_slots": slots}])
    assert len(built[0]) == rows
    return bv.build_html(*built)


class HoverBandTest(unittest.TestCase):
    """行のホバーを :hover による背景の変更で表すと、ポインターの下を行が通るたび（スクロール中は毎フレーム）に表の層全体を描き直す。"""

    def test_rows_have_no_hover_style_and_the_band_is_a_separate_layer(self):
        html = bv.build_html(*bv.build_rows(PROFILES, []))
        self.assertNotIn("tr:hover td", html)
        self.assertIn("#hv{position:absolute;", html)
        self.assertIn("will-change:transform", re.search(r"#hv\{[^}]*\}", html)[0])
        self.assertIn("refreshHover()}", html.split("function selectRow(tr){", 1)[1].split("const hd=", 1)[0])


@unittest.skipIf(sync_playwright is None, "playwright is required for browser checks")
class HoverBandBrowserTest(unittest.TestCase):
    ROWS = 120

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        path = Path(cls.tmp.name) / "index.html"
        path.write_text(many_rows_html(cls.ROWS), encoding="utf-8")
        cls.pw = sync_playwright().start()
        try:
            cls.browser = cls.pw.chromium.launch()
        except Exception as e:  # ブラウザー本体が未取得の環境
            cls.pw.stop()
            cls.tmp.cleanup()
            raise unittest.SkipTest(f"chromium is not available: {e}")
        cls.page = cls.browser.new_page(viewport={"width": 1400, "height": 900})
        cls.errors = []
        cls.page.on("pageerror", lambda e: cls.errors.append(str(e)))
        cls.page.add_init_script("localStorage.setItem('viewerAssignOpen', JSON.stringify(['A']))")  # 配属先 A（全行）を展開しておく。既定の収納では1行になる
        cls.page.goto(path.as_uri())
        cls.page.wait_for_selector("#tb tr")
        assert cls.page.evaluate("document.querySelectorAll('#tb tr').length") == cls.ROWS

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.tmp.cleanup()

    def tearDown(self):
        self.assertEqual(self.errors, [])

    def under_pointer(self, x, y):
        """ポインターの下の行・帯の位置関係と、そのセルの背景。"""
        return self.page.evaluate(f"""()=>{{const hv=document.getElementById('hv'),h=hv.getBoundingClientRect();
          const el=document.elementsFromPoint({x},{y}).find(e=>e.closest('#tb')),tr=el.closest('tr'),r=tr.getBoundingClientRect();
          return {{hidden:hv.hidden,top:h.top-r.top,height:h.height-r.height,sel:tr.classList.contains('sel'),
                  bg:getComputedStyle(el.closest('td')).backgroundColor,
                  surface:getComputedStyle([...document.querySelectorAll('#tb tr:not(.sel)')].at(-1).cells[2]).backgroundColor}}}}""")

    def test_band_follows_the_row_under_the_pointer_without_changing_cell_styles(self):
        box = self.page.evaluate("()=>{const r=document.querySelector('.wrap').getBoundingClientRect();return [r.left,r.top]}")
        x, y = box[0] + 400, box[1] + 200
        self.page.mouse.move(x, y)
        self.page.wait_for_function("!document.getElementById('hv').hidden")
        b = self.under_pointer(x, y)
        self.assertAlmostEqual(b["top"], 0, delta=1)
        self.assertAlmostEqual(b["height"], 0, delta=1)
        self.assertEqual(b["bg"], b["surface"])  # セルの背景は変えない（描き直しの原因になる）
        for _ in range(8):  # ポインターを動かさずにスクロール → 帯は新しくポインターの下に来た行へ移る
            self.page.mouse.wheel(0, 100)
            self.page.wait_for_timeout(30)
        self.page.wait_for_timeout(400)
        b = self.under_pointer(x, y)
        self.assertFalse(b["hidden"])
        self.assertAlmostEqual(b["top"], 0, delta=1)
        self.page.mouse.move(box[0] + 400, box[1] - 30)  # 表の外へ
        self.page.wait_for_function("document.getElementById('hv').hidden")

    def test_band_stays_on_the_row_under_the_pointer_when_the_rows_are_rearranged(self):
        box = self.page.evaluate("()=>{const r=document.querySelector('.wrap').getBoundingClientRect();return [r.left,r.top]}")
        x, y = box[0] + 400, box[1] + 200
        self.page.mouse.move(x, y)
        self.page.wait_for_function("!document.getElementById('hv').hidden")
        self.page.fill("#q", "枠05")  # 絞り込みで、ポインターの下の行が入れ替わる（ポインターは動かさない）
        self.page.wait_for_timeout(400)
        b = self.under_pointer(x, y)
        self.assertFalse(b["hidden"])
        self.assertAlmostEqual(b["top"], 0, delta=1)
        self.page.fill("#q", "")

    def test_selected_row_keeps_its_selection_color(self):
        box = self.page.evaluate("()=>{const r=document.querySelector('.wrap').getBoundingClientRect();return [r.left,r.top]}")
        x, y = box[0] + 400, box[1] + 300
        self.page.mouse.move(x, y)
        self.page.wait_for_function("!document.getElementById('hv').hidden")
        self.page.mouse.click(x, y)  # 選択すると、その行には帯を重ねない
        self.assertTrue(self.page.evaluate("document.getElementById('hv').hidden"))
        self.assertTrue(self.under_pointer(x, y)["sel"])
        self.page.keyboard.press("Escape")  # セルの根拠ポップアップを閉じる
        self.page.mouse.move(x, y + 70)  # 別の行へ移ると、帯はその行に付く
        self.page.wait_for_function("!document.getElementById('hv').hidden")

    BAND_ROW = """()=>{const hv=document.getElementById('hv'),rows=[...document.querySelectorAll('#tb tr')];
      if(hv.hidden)return {hidden:true,row:-1,sel:rows.findIndex(r=>r.classList.contains('sel'))};
      const h=hv.getBoundingClientRect(),row=rows.findIndex(r=>Math.abs(r.getBoundingClientRect().top-h.top)<1.5);
      return {hidden:false,row,sel:rows.findIndex(r=>r.classList.contains('sel'))}}"""

    def fresh(self):
        """スクロール・選択を初期状態に戻す（クラスで1つのページを使い回すため）。"""
        self.page.reload()
        self.page.wait_for_selector("#tb tr")
        self.page.mouse.move(0, 0)

    def row_top(self, i):
        return self.page.evaluate(f"document.querySelectorAll('#tb tr')[{i}].getBoundingClientRect().top")

    def test_band_over_the_merged_assignment_cell_is_on_the_row_at_the_pointer(self):
        """配属先セルを rowSpan で結合した行では、結合したセルは先頭の行のセル。その上でも帯はポインターの高さの行に付く。"""
        self.fresh()
        left = self.page.evaluate("document.querySelector('.wrap').getBoundingClientRect().left")
        self.assertEqual(self.page.evaluate("document.querySelector('#tb tr').cells[0].rowSpan"), self.ROWS)
        x = left + 60
        self.page.mouse.move(x, self.row_top(0) + 15)  # 先頭の行（既定で選択中）には帯を重ねない
        self.page.mouse.move(x, self.row_top(4) + 15)
        self.page.wait_for_function("!document.getElementById('hv').hidden")
        self.assertEqual(self.page.evaluate(self.BAND_ROW), {"hidden": False, "row": 4, "sel": 0})
        for row in (9, 5, 0):  # 結合したセルの中を動いても（要素は変わらない）、帯は行に追従する
            self.page.mouse.move(x, self.row_top(row) + 15)
            self.page.wait_for_timeout(50)
            expected = {"hidden": True, "row": -1, "sel": 0} if row == 0 else {"hidden": False, "row": row, "sel": 0}
            self.assertEqual(self.page.evaluate(self.BAND_ROW), expected)

    def test_band_never_covers_the_selected_row_when_the_selection_moves_by_expanding_and_collapsing(self):
        self.fresh()
        left = self.page.evaluate("document.querySelector('.wrap').getBoundingClientRect().left")
        x = left + 24  # ▾／▸ ボタンの位置（開閉できるのはこのボタンだけ。社名のクリックは行の選択）
        self.page.mouse.move(x, self.row_top(0) + 15)
        self.page.mouse.click(x, self.row_top(0) + 15)  # 結合したセルの ▾ ボタン → 収納。選択は会社行へ移る
        self.page.wait_for_function("document.querySelectorAll('#tb tr').length===1")
        self.assertTrue(self.page.evaluate("document.querySelector('#tb tr').cells[0].textContent").startswith(str(self.ROWS)))  # シェブロンは SVG（文字ではない）。件数のピルだけが文字
        self.assertEqual(self.page.evaluate("document.querySelector('#tb tr').cells[0].querySelector('.ct-i').dataset.dir"), "right")
        self.page.wait_for_timeout(200)
        state = self.page.evaluate(self.BAND_ROW)
        self.assertEqual((state["row"], state["sel"]), (-1, 0))  # 会社行は選択中なので帯は重ならない
        self.page.mouse.click(x, self.row_top(0) + 15)  # 会社行の ▸ ボタン → 展開。選択は先頭のメンバー行へ移る
        self.page.wait_for_function(f"document.querySelectorAll('#tb tr').length=={self.ROWS}")
        self.page.wait_for_timeout(200)
        state = self.page.evaluate(self.BAND_ROW)
        self.assertEqual((state["row"], state["sel"]), (-1, 0))
        self.page.mouse.move(x, self.row_top(3) + 15)  # 別の行へ移れば帯が付く
        self.page.wait_for_function("!document.getElementById('hv').hidden")
        self.assertEqual(self.page.evaluate(self.BAND_ROW), {"hidden": False, "row": 3, "sel": 0})


def explorer_html(password=None):
    """業種・複数枠・月給の違い・締切の違いを持つ小さなデータ。A（製造・3枠）、B（情報通信・2枠で月給は同じ）、C（製造・1枠）。"""
    profiles = {"P": profile("P", "採用元社")}
    for cid, name, industry in (("A", "配属A", "E_manufacturing"), ("B", "配属B", "G_information_communications"),
                                ("C", "配属C", "E_manufacturing")):
        pr = profile(cid, name)
        pr["basic_information"]["industry_classification_codes"] = {"records": [rec([industry])]}
        profiles[cid] = pr
    slots = [slot(2028, ["A"], [(280000, "official")], [window("official", "2028-05-01")], name="A甲"),
             slot(2028, ["A"], [(320000, "official")], [window("official", "2028-04-01")], name="A乙"),
             slot(2028, ["A"], [(300000, "official")], [window("official", "2028-06-01")], name="A丙"),
             slot(2028, ["B"], [(250000, "official")], [window("official", "2028-04-10")], name="B甲"),
             slot(2028, ["B"], [(250000, "official")], [window("official", "2028-04-20")], name="B乙"),
             slot(2028, ["C"], [(270000, "official")], [window("official", "2028-07-01")], name="C甲")]
    for sl, yen in zip(slots, (300000, 340000, 320000, None, None, 330000)):  # 修士の月給（学位切替の確認用。B は修士なし）
        if yen:
            sl["starting_salary_master"] = {"records": [rec({"monthly_total_yen": yen})]}
    slots[-1]["starting_salary"]["records"][0]["source"]["url"] = "https://www.example.org/c"  # 出典リンク（↗）の確認用
    built = bv.build_rows(profiles, [{"recruitment_year": 2028, "publishing_company_id": "P", "application_slots": slots}])
    return bv.build_html(*built, password=password)


@unittest.skipIf(sync_playwright is None, "playwright is required for browser checks")
class ExplorerBrowserTest(unittest.TestCase):
    """実ブラウザー（chromium）での操作。状態（localStorage）が混ざらないよう、テストごとに新しいコンテキストを使う。"""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.path = Path(cls.tmp.name) / "index.html"
        cls.path.write_text(explorer_html(), encoding="utf-8")
        cls.pw = sync_playwright().start()
        try:
            cls.browser = cls.pw.chromium.launch()
        except Exception as e:
            cls.pw.stop()
            cls.tmp.cleanup()
            raise unittest.SkipTest(f"chromium is not available: {e}")

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.tmp.cleanup()

    def open(self, width=1400, height=900, scheme="light", path=None):
        self.context = self.browser.new_context(viewport={"width": width, "height": height}, color_scheme=scheme)
        self.addCleanup(self.context.close)
        page = self.context.new_page()
        self.errors, self.requests = [], []
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        page.on("request", lambda r: self.requests.append(r.url))
        page.goto((path or self.path).as_uri())
        page.wait_for_selector("#tb tr")
        self.addCleanup(lambda: self.assertEqual(self.errors, []))
        return page

    @staticmethod
    def col(page, name):
        return page.evaluate("n=>JSON.parse(document.getElementById('data').textContent).columns.indexOf(n)", name)

    def row_labels(self, page):
        return page.eval_on_selector_all("#tb tr", "rs=>rs.map(r=>r.cells[1].textContent)")

    def test_page_loads_offline_with_counts_and_no_external_requests(self):
        page = self.open()
        self.assertEqual(page.inner_text("#info"), "3社・6枠")
        self.assertTrue(all(u.startswith(("file:", "data:")) for u in self.requests), self.requests)
        self.assertEqual(self.row_labels(page), ["A甲／A乙／A丙", "B甲／B乙", "C甲"])

    def test_popover_closes_when_the_mouse_leaves_both_anchor_and_popover_and_by_outside_click_esc_or_close_button(self):
        page = self.open()
        ci = self.col(page, "初任給")
        hidden = lambda: page.evaluate("document.getElementById('pop').hidden")
        cell = f"#tb tr:nth-child(3) td.c{ci}"  # 1枠だけの C の月給
        page.click(cell)
        page.wait_for_selector("#pop:not([hidden])")
        page.mouse.move(5, 5)  # アンカーとポップアップの両方から離れる → 250ms 後に閉じる
        page.wait_for_timeout(120)
        self.assertFalse(hidden())  # すぐには閉じない
        page.wait_for_function("document.getElementById('pop').hidden", timeout=1500)
        # アンカーからポップアップへ移る間は閉じず、出典リンクまで届く。ポップアップの上にいる間は開いたまま
        page.click(cell)
        page.wait_for_selector("#pop:not([hidden])")
        box = page.evaluate("(()=>{const r=document.getElementById('pop').getBoundingClientRect();return [r.left,r.top,r.width,r.height]})()")
        page.mouse.move(box[0] + box[2] / 2, box[1] + 40, steps=8)
        page.wait_for_timeout(700)
        self.assertFalse(hidden())
        page.hover("#pop a.src")
        page.wait_for_timeout(500)
        self.assertFalse(hidden())
        self.assertIn("↗", page.inner_text("#pop"))  # 出典リンクの外部リンク記号
        self.assertEqual(page.evaluate("document.querySelectorAll('#pop tr.chosen').length"), 1)
        layout = page.evaluate("""()=>{const pop=document.getElementById('pop'),td=pop.querySelector('tr.chosen td:nth-child(2)'),a=pop.querySelector('a.src'),
          arrow=a.querySelector('.src-arrow'),cell=a.closest('td').getBoundingClientRect(),ar=arrow.getBoundingClientRect(),
          lh=parseFloat(getComputedStyle(td).lineHeight);
          return {width:pop.getBoundingClientRect().width,oneLine:td.getBoundingClientRect().height<lh*2,arrowInside:ar.right<=cell.right+0.5&&ar.width>0,
                  host:a.querySelector('.src-host').textContent,toggle:getComputedStyle(pop.querySelector('.def-toggle')).borderTopLeftRadius}}""")
        self.assertEqual(layout["width"], 500)
        self.assertTrue(layout["oneLine"])  # 「27卒・前年度」は折り返さない
        self.assertTrue(layout["arrowInside"])  # ↗ は切れない
        self.assertEqual(layout["host"], "example.org")
        self.assertEqual(layout["toggle"], "999px")  # 「定義 ▸」は控えめなピル
        page.mouse.move(5, 5)  # ポップアップから離れると閉じる
        page.wait_for_function("document.getElementById('pop').hidden", timeout=1500)
        # 外側クリック・Esc・右上の × は、カーソルの位置によらず即座に閉じる
        page.click(cell)
        page.wait_for_selector("#pop:not([hidden])")
        page.keyboard.press("Escape")
        self.assertTrue(hidden())
        page.click(cell)
        page.wait_for_selector("#pop:not([hidden])")
        page.mouse.click(300, 22)
        self.assertTrue(hidden())
        page.click(cell)
        page.wait_for_selector("#pop:not([hidden])")
        page.click("#pop .x")
        self.assertTrue(hidden())

    def test_popover_does_not_close_on_leave_for_touch_and_narrow_screens(self):
        page = self.open()
        ci = self.col(page, "初任給")
        page.click(f"#tb tr:nth-child(3) td.c{ci}")
        page.wait_for_selector("#pop:not([hidden])")
        page.evaluate("document.querySelector('#pop').dispatchEvent(new PointerEvent('pointerleave',{pointerType:'touch'}))")
        page.evaluate("document.querySelector(`#tb tr:nth-child(3) td.c%d`).dispatchEvent(new PointerEvent('pointerleave',{pointerType:'touch'}))" % ci)
        page.wait_for_timeout(500)
        self.assertFalse(page.evaluate("document.getElementById('pop').hidden"))  # タッチの離脱では閉じない
        narrow = self.open(width=800)  # スマホ幅: 行のタップでシートが開き、パネルの項目から根拠を開く。カーソルが外れても閉じない
        y = narrow.evaluate("document.querySelector('#tb tr:nth-child(3)').getBoundingClientRect().top+10")
        narrow.mouse.click(250, y)
        narrow.wait_for_timeout(400)
        narrow.click("#panel .kpi-card.hasd")
        narrow.wait_for_selector("#pop:not([hidden])")
        narrow.mouse.move(5, 5)
        narrow.wait_for_timeout(600)
        self.assertFalse(narrow.evaluate("document.getElementById('pop').hidden"))
        narrow.keyboard.press("Escape")
        self.assertTrue(narrow.evaluate("document.getElementById('pop').hidden"))

    def test_column_description_opens_on_header_hover_and_long_press_but_not_over_the_controls(self):
        page = self.open()
        ci = self.col(page, "初任給")
        self.assertEqual(page.evaluate("document.querySelectorAll('#hd .th-i, #hd button.i').length"), 0)  # i ボタンはない
        pop_hidden = "document.getElementById('pop').hidden"
        page.hover(f"th.c{ci} .lb")  # マウスで重ねると、250ms で列の説明
        page.wait_for_function("!document.getElementById('pop').hidden", timeout=1500)
        self.assertIn("初任給", page.inner_text("#pop"))
        self.assertEqual(page.evaluate("document.querySelectorAll('th.sorted').length"), 0)  # ホバーでは並べ替えない
        page.mouse.move(5, 300)  # カーソルが外れると閉じる（leaveClose）
        page.wait_for_function("document.getElementById('pop').hidden", timeout=1500)
        # 見出しの中のボタン・セレクト（.col-exp / .head-all-tog / .degree-select）の上では出さない
        for sel in (f"th.c{ci} .col-exp", "#hd th.c0 .head-all-tog", f"th.c{ci} .degree-select"):
            page.mouse.move(5, 300)
            page.hover(sel)
            page.wait_for_timeout(600)
            self.assertTrue(page.evaluate(pop_hidden), sel)
        # ボタン上から見出しのラベルへ動かせば、また出る
        page.hover(f"th.c{ci} .lb")
        page.wait_for_function("!document.getElementById('pop').hidden", timeout=1500)
        page.keyboard.press("Escape")
        page.click(f"th.c{ci} .lb")  # クリック＝並べ替え
        self.assertEqual(page.evaluate("document.querySelectorAll('th.sorted').length"), 1)
        self.assertIn("↑", page.inner_text(f"th.c{ci} .sd"))
        self.assertEqual(page.get_attribute(f"th.c{ci}", "aria-sort"), "ascending")
        page.click(f"th.c{ci} .lb")
        self.assertIn("↓", page.inner_text(f"th.c{ci} .sd"))
        # タッチの長押し（500ms）で説明。長押しのあとのクリックは並べ替えない
        page.mouse.move(5, 300)
        page.evaluate("""c=>{const th=document.querySelector(`th.c${c}`);window.sortBefore=th.getAttribute('aria-sort');
          th.dispatchEvent(new PointerEvent('pointerdown',{pointerType:'touch',bubbles:true}))}""", ci)
        page.wait_for_timeout(300)
        self.assertTrue(page.evaluate(pop_hidden))
        page.wait_for_function("!document.getElementById('pop').hidden", timeout=1500)
        page.evaluate("c=>{const th=document.querySelector(`th.c${c}`);th.dispatchEvent(new PointerEvent('pointerup',{pointerType:'touch',bubbles:true}));th.click()}", ci)
        self.assertEqual(page.get_attribute(f"th.c{ci}", "aria-sort"), page.evaluate("window.sortBefore"))
        # 長押しの途中で離せば出ない
        page.keyboard.press("Escape")
        page.evaluate("""c=>{const th=document.querySelector(`th.c${c}`);th.dispatchEvent(new PointerEvent('pointerdown',{pointerType:'touch',bubbles:true}));
          setTimeout(()=>th.dispatchEvent(new PointerEvent('pointerup',{pointerType:'touch',bubbles:true})),100)}""", ci)
        page.wait_for_timeout(700)
        self.assertTrue(page.evaluate(pop_hidden))

    OVERLAP = """()=>{const vis=e=>e.offsetParent!==null&&e.getBoundingClientRect().width>0,
      hit=(a,b)=>a.left<b.right-0.5&&b.left<a.right-0.5&&a.top<b.bottom-0.5&&b.top<a.bottom-0.5,bad=[];
      document.querySelectorAll('#hd th.ch').forEach(th=>{if(th.offsetParent===null)return;
        const parts=[...th.querySelectorAll('.lb,.sd,.col-exp,.head-all-tog,.degree-select,.unit>span')].filter(vis).map(e=>[e.className||e.tagName,e.getBoundingClientRect()]);
        for(let i=0;i<parts.length;i++)for(let j=i+1;j<parts.length;j++)if(hit(parts[i][1],parts[j][1]))bad.push([th.dataset.col,parts[i][0],parts[j][0]]);
        const tr=th.getBoundingClientRect();parts.forEach(([c,r])=>{if(r.left<tr.left-0.5||r.right>tr.right+0.5)bad.push([th.dataset.col,c,'outside'])})});
      return bad}"""

    def test_header_rows_are_28_and_50px_and_every_column_label_sits_on_one_line(self):
        page = self.open()
        info = page.evaluate("""()=>{const rows=[...document.querySelectorAll('#hd tr')];
          return {heights:rows.map(r=>Math.round(r.getBoundingClientRect().height)),
            tops:[...document.querySelectorAll('#hd th.ch .t1')].filter(e=>e.offsetParent).map(e=>Math.round(e.getBoundingClientRect().top*10)/10),
            units:[...document.querySelectorAll('#hd th.ch .unit')].filter(e=>e.offsetParent).map(e=>Math.round(e.getBoundingClientRect().top*10)/10),
            label:document.querySelector('th.c%d .lb').textContent}}""" % self.col(page, "初任給"))
        self.assertEqual(info["heights"][0], 28)
        self.assertEqual(info["heights"][-1], 50)
        self.assertGreater(len(info["tops"]), 15)
        self.assertEqual(len(set(info["tops"])), 1)  # 全列の1行目（ラベル行）の Y 座標が一直線
        self.assertEqual(len(set(info["units"])), 1)  # 2行目（単位行）も
        self.assertEqual(info["label"], "初任給")  # 学位は2行目のセレクト
        # 列を展開して見出しが複数段になっても、ラベル行は同じ高さ。見出しの部品（ラベル・展開ボタン・全開閉ボタン・セレクト・単位）は重ならず、はみ出さない
        for column in ("初任給", "選考", "業種"):
            page.click(f"th.c{self.col(page, column)} .col-exp")
        page.click(f"th.c{self.col(page, '学士初任給')} .col-exp")
        tops = page.evaluate("[...document.querySelectorAll('#hd th.ch .t1')].filter(e=>e.offsetParent).map(e=>Math.round(e.getBoundingClientRect().top*10)/10)")
        self.assertGreater(len(tops), 25)
        self.assertEqual(len(set(tops)), 1)
        self.assertGreaterEqual(page.evaluate("document.querySelectorAll('#hd tr').length"), 3)
        self.assertEqual(page.evaluate(self.OVERLAP), [])
        page.hover("#hd th.c0 .lb")
        self.assertEqual(page.evaluate(self.OVERLAP), [])

    def test_chevron_icons_are_inline_svg_at_least_12px_everywhere(self):
        page = self.open()
        sal = self.col(page, "初任給")
        measure = """()=>{const sz=s=>{const e=document.querySelector(s),svg=e&&e.querySelector('svg'),r=svg&&svg.getBoundingClientRect(),p=svg&&svg.querySelector('path'),c=svg&&getComputedStyle(svg);
          return e&&svg&&[Math.round(r.width),Math.round(r.height),p.getAttribute('d'),svg.getAttribute('viewBox'),svg.getAttribute('stroke-width'),svg.getAttribute('stroke-linecap'),svg.getAttribute('stroke-linejoin'),e.textContent.trim()]};
          return {exp:sz('#hd .col-exp'),all:sz('#hd .head-all-tog'),ct:sz('#tb td .ct-i')}}"""
        icons = page.evaluate(measure)
        for name in ("exp", "all", "ct"):
            w, h, d, box, width, cap, join, text = icons[name]
            self.assertGreaterEqual(min(w, h), 12, name)  # くっきり見える大きさ
            self.assertEqual((w, h), (13, 13), name)
            self.assertEqual((box, width, cap, join), ("0 0 16 16", "2.2", "round", "round"), name)
            self.assertEqual(text, "", name)  # 文字の小三角ではない
        self.assertEqual(icons["all"][2], "M6 3.5L10.5 8L6 12.5")  # 閉じている＝右向き
        self.assertEqual(icons["ct"][2], "M6 3.5L10.5 8L6 12.5")
        buttons = page.evaluate("""()=>['#hd .col-exp','#hd .head-all-tog'].map(s=>{const r=document.querySelector(s).getBoundingClientRect(),c=getComputedStyle(document.querySelector(s));return [r.width,r.height,c.borderTopLeftRadius]})""")
        self.assertEqual(buttons, [[20, 20, "5px"], [22, 22, "5px"]])
        sizes = page.evaluate("""()=>({ct:getComputedStyle(document.querySelector('.ct-n')).fontSize,
          sel:getComputedStyle(document.querySelector('#panel .panel-degree-select')).height,
          kpiArrow:getComputedStyle(document.querySelector('#panel .kpi-card.hasd'),'::after').fontSize,
          factArrow:getComputedStyle(document.querySelector('#panel .facts li.hasd .v'),'::after').fontSize})""")
        self.assertEqual(sizes, {"ct": "11px", "sel": "20px", "kpiArrow": "14px", "factArrow": "14px"})
        page.click("#hd th.c0 .head-all-tog")  # 開くと下向き
        self.assertEqual(page.eval_on_selector("#hd .head-all-tog path", "p=>p.getAttribute('d')"), "M3.5 6L8 10.5L12.5 6")
        self.assertEqual(page.eval_on_selector("#tb td .ct-i path", "p=>p.getAttribute('d')"), "M3.5 6L8 10.5L12.5 6")
        page.click(f"th.c{sal} .col-exp")
        gf = page.evaluate("""()=>{const b=document.querySelector('#hd .gfold'),s=b.querySelector('svg').getBoundingClientRect(),c=getComputedStyle(b);
          return [Math.round(s.width),Math.round(s.height),c.fontSize,c.paddingTop,c.paddingLeft,b.textContent.trim()]}""")
        self.assertEqual(gf, [12, 12, "11px", "2px", "7px", "畳む"])  # 12px の下向きシェブロン＋「畳む」

    def test_header_buttons_are_only_the_small_inline_controls_placed_without_widening_columns(self):
        page = self.open()
        found = page.evaluate("""()=>({buttons:[...new Set([...document.querySelectorAll('#hd th.ch button')].map(b=>b.className))].sort(),
          big:[...document.querySelectorAll('#hd button')].filter(b=>b.offsetParent&&(b.getBoundingClientRect().width>40&&!b.classList.contains('gfold')&&!b.classList.contains('gh-tgl'))).length,
          colExp:[...document.querySelectorAll('#hd .col-exp')].map(b=>{const r=b.getBoundingClientRect(),lb=b.closest('th').querySelector('.lb').getBoundingClientRect();
            return [+b.closest('th').dataset.col,Math.round(r.width),Math.round(r.height),!!b.closest('.t1'),!!b.closest('.unit'),r.top>=lb.bottom-0.5,r.left>=lb.right-0.5&&Math.abs((r.top+r.height/2)-(lb.top+lb.height/2))<4]})})""")
        self.assertEqual(found["buttons"], ["col-exp", "head-all-tog"])
        self.assertEqual(found["big"], 0)  # 幅いっぱいの四角ボタンを見出しに積まない
        by = {x[0]: x for x in found["colExp"]}
        sal, sel, ind = self.col(page, "初任給"), self.col(page, "選考"), self.col(page, "業種")
        self.assertEqual(sorted(by), sorted([sal, sel, ind]))
        self.assertTrue(all(x[1] == 20 and x[2] == 20 for x in found["colExp"]))  # 20px角
        self.assertTrue(by[sal][3] and by[sal][6])  # 初任給: 1行目のラベルの右横（2行目は学位セレクト＋万円で広い）
        for column in (sel, ind):
            self.assertTrue(by[column][4] and by[column][5], column)  # 選考・業種: 単位のない2行目
        page.click(f"th.c{sal} .col-exp")
        deg = page.evaluate("""()=>[...document.querySelectorAll('#hd th.ch .col-exp')].filter(b=>b.closest('.unit')&&[%d,%d,%d].includes(+b.closest('th').dataset.col)).map(b=>[b.closest('.unit').textContent,
          b.previousElementSibling.textContent])""" % (self.col(page, '学士初任給'), self.col(page, '修士初任給'), self.col(page, '博士初任給')))
        self.assertEqual(deg, [["万円", "万円"]] * 3)  # 学士・修士・博士: 2行目の「万円」の横

    def test_expand_buttons_do_not_widen_the_columns(self):
        # 実データに近い幅（月給の範囲「28.1–32.3」・業種名・選考の記号）の小さなページで、ボタンの有無による見出しの幅を比べる
        profiles = {"P": profile("P", "採用元社")}
        pr = profile("X", "配属X")
        pr["basic_information"]["industry_classification_codes"] = {"records": [rec(["G_information_communications"])]}
        profiles["X"] = pr
        slots = []
        for name, (a, m, d) in (("甲", (281000, 291000, 301000)), ("乙", (323000, 333000, 343000))):
            sl = slot(2028, ["X"], [(a, "official")], name=name)
            sl["starting_salary_master"] = {"records": [rec({"monthly_total_yen": m})]}
            sl["starting_salary_doctor"] = {"records": [rec({"monthly_total_yen": d})]}
            sl["selection_process"] = {"has_group_discussion": {"records": [rec(True)]}, "has_group_interview": {"records": [rec(name == "甲")]}}
            slots.append(sl)
        path = Path(self.tmp.name) / "widths.html"
        path.write_text(bv.build_html(*bv.build_rows(profiles, [{"recruitment_year": 2028, "publishing_company_id": "P", "application_slots": slots}])), encoding="utf-8")
        page = self.open(path=path)
        sal, sel, ind = self.col(page, "初任給"), self.col(page, "選考"), self.col(page, "業種")
        widths = lambda: dict(page.evaluate("[...document.querySelectorAll('#hd th.ch')].map(t=>[+t.dataset.col,Math.round(t.getBoundingClientRect().width*10)/10])"))
        self.assertRegex(page.eval_on_selector(f"#tb td[data-col='{sel}']", "t=>t.textContent"), r"G")
        page.click(f"th.c{sal} .col-exp")  # 学位別の3列にして、学士・修士・博士の見出しも対象に
        deg = [self.col(page, f"{d}初任給") for d in ("学士", "修士", "博士")]
        self.assertRegex(page.eval_on_selector(f"#tb td[data-col='{deg[0]}']", "t=>t.textContent"), r"^28\.1–32\.3$")
        with_buttons = widths()
        page.add_style_tag(content="#hd .col-exp{display:none!important}")
        without = widths()
        for column in (sel, ind, *deg):
            self.assertAlmostEqual(with_buttons[column], without[column], delta=1.0, msg=column)  # ボタンの分だけ広がっていない
        # 選考・学位別・業種の列は、見出しのボタンがなくても同じ幅（セルの内容で決まる）。見出しの幅＝セルの幅
        cells = page.evaluate("c=>[...document.querySelectorAll(`#tb td[data-col='${c}']`)].map(t=>Math.round(t.getBoundingClientRect().width*10)/10)[0]", sel)
        self.assertAlmostEqual(cells, without[sel], delta=0.6)
        page = self.open(path=path)  # 新しいコンテキスト（要約1列）: 初任給のボタンは1行目のラベルの横で、2行目（学位セレクト＋万円）より狭い
        before = widths()
        page.add_style_tag(content="#hd .col-exp{display:none!important}")
        self.assertAlmostEqual(before[sal], widths()[sal], delta=1.0)

    def test_industry_filter_reset_and_counts(self):
        page = self.open()
        options = page.eval_on_selector_all("#industry-filter option", "o=>o.map(x=>x.textContent)")
        self.assertEqual(options, ["すべての業種", "製造", "情報通信"])  # 業種列から自動生成（日本標準産業分類の順）
        self.assertFalse(page.is_visible("#reset-btn"))
        page.select_option("#industry-filter", "製造")
        self.assertEqual(page.inner_text("#info"), "2社 / 3社")
        self.assertEqual(self.row_labels(page), ["A甲／A乙／A丙", "C甲"])
        self.assertTrue(page.is_visible("#reset-btn"))
        page.click("#reset-btn")
        self.assertEqual(page.inner_text("#info"), "3社・6枠")
        self.assertFalse(page.is_visible("#reset-btn"))
        self.assertEqual(page.input_value("#industry-filter"), "")

    def test_search_clear_button_and_slash_shortcut(self):
        page = self.open()
        page.keyboard.press("/")
        self.assertEqual(page.evaluate("document.activeElement.id"), "q")
        self.assertEqual(page.evaluate("document.getElementById('q-clear').hidden"), True)
        page.keyboard.type("B甲")  # 「/」はフォーカス後の入力には影響しない
        self.assertEqual(page.inner_text("#info"), "1社 / 3社")
        self.assertTrue(page.is_visible("#q-clear"))
        self.assertTrue(page.is_visible("#reset-btn"))
        page.click("#q-clear")
        self.assertEqual(page.input_value("#q"), "")
        self.assertEqual(page.inner_text("#info"), "3社・6枠")

    def test_degree_select_in_the_heading_and_the_panel_are_synced_and_do_not_leak_clicks(self):
        page = self.open()
        head, panel = f"th.c{self.col(page, '初任給')} .degree-select", "#panel .panel-degree-select"
        self.assertEqual(page.eval_on_selector(head, "s=>[...s.options].map(o=>o.value)"), ["学士", "修士", "博士", "最大"])
        self.assertEqual(page.eval_on_selector(f"th.c{self.col(page, '初任給')} .unit", "e=>e.textContent.endsWith('万円')"), True)
        self.assertEqual(page.eval_on_selector(head, "s=>[s.getBoundingClientRect().height,getComputedStyle(s).fontSize]"), [20, "11px"])
        self.assertEqual((page.input_value(head), page.input_value(panel)), ("学士", "学士"))
        # クリック・キー操作は見出しの並べ替え・KPIカードの根拠ポップアップに伝わらない
        page.eval_on_selector(head, "s=>{s.click();s.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}))}")
        page.eval_on_selector(panel, "s=>s.click()")
        self.assertEqual(page.evaluate("document.querySelectorAll('th.sorted').length"), 0)
        self.assertTrue(page.evaluate("document.getElementById('pop').hidden"))
        page.select_option(head, "修士")  # 見出し側 → 右パネル側へ
        self.assertEqual(page.input_value(panel), "修士")
        self.assertEqual(page.input_value(head), "修士")
        self.assertEqual(page.evaluate("document.querySelectorAll('th.sorted').length"), 0)
        page.select_option(panel, "最大")  # 右パネル側 → 見出し側へ
        self.assertEqual(page.input_value(head), "最大")
        page.reload()
        page.wait_for_selector("#tb tr")
        self.assertEqual((page.input_value(head), page.input_value(panel)), ("最大", "最大"))  # 保存される
        # 学位別3列に展開中（要約列が非表示）でも、右パネルから切り替えられる
        page.click(f"th.c{self.col(page, '初任給')} .col-exp")
        self.assertFalse(page.is_visible(head))
        page.select_option(panel, "博士")
        self.assertEqual(page.input_value(panel), "博士")
        page.click("#hd .gfold[title='初任給を1列に畳む']")
        self.assertEqual(page.input_value(head), "博士")

    def test_column_expand_buttons_and_fold_buttons_are_symmetric_in_the_heading(self):
        page = self.open()
        visible = lambda name: page.evaluate(f"""()=>[...document.querySelectorAll('#hd th.ch.c{self.col(page, name)}')].some(t=>t.offsetParent!==null)""")
        self.assertFalse(page.is_visible("#cols-menu") if page.query_selector("#cols-menu") else False)
        self.assertTrue(visible("初任給"))
        self.assertFalse(visible("学士初任給"))
        page.click(f"th.c{self.col(page, '初任給')} .col-exp")  # 初任給 → 学位別3列
        self.assertTrue(visible("学士初任給") and visible("修士初任給") and visible("博士初任給"))
        self.assertFalse(visible("初任給"))
        self.assertEqual(page.evaluate("document.querySelectorAll('th.sorted').length"), 0)  # 展開ボタンは並べ替えを起こさない
        self.assertEqual(page.get_attribute("#hd .gfold[title='初任給を1列に畳む']", "title"), "初任給を1列に畳む")  # 同じ見出しの「▾ 畳む」で戻る
        self.assertEqual(page.inner_text("#hd .gfold >> nth=0"), "畳む")
        self.assertEqual(page.eval_on_selector("#hd .gfold >> nth=0", "b=>b.querySelector('.chev').dataset.dir"), "down")
        page.click(f"th.c{self.col(page, '学士初任給')} .col-exp")  # 学士の内訳
        self.assertTrue(visible("学士基本給"))
        self.assertFalse(visible("学士初任給"))  # 内訳を開くと、その学位の月給列は隠れる（既存仕様）
        page.click(f"th.c{self.col(page, '選考')} .col-exp")
        self.assertTrue(visible("ES"))
        page.click(f"th.c{self.col(page, '業種')} .col-exp")
        self.assertTrue(visible("業種1位"))
        self.assertEqual(page.evaluate("document.querySelectorAll('#hd .gfold').length"), 4)  # 展開中のグループごとに「畳む」
        page.click("#hd .gfold[title='学士の内訳の列を隠す']")
        self.assertTrue(visible("学士初任給") and not visible("学士基本給"))
        for title in ("業種を主な事業の1列に畳む", "選考をまれな選考の1列に畳む", "初任給を1列に畳む"):
            page.click(f"#hd .gfold[title='{title}']")
        self.assertEqual(page.evaluate("document.querySelectorAll('#hd .gfold').length"), 0)
        self.assertTrue(visible("初任給") and not visible("ES") and not visible("業種1位") and not visible("学士初任給"))
        page.reload()  # 展開の状態は保存される（既存）
        page.wait_for_selector("#tb tr")
        self.assertTrue(visible("初任給"))

    def test_company_row_shows_range_and_earliest_date_and_sorts_while_collapsed(self):
        page = self.open()
        sal, dl = self.col(page, "初任給"), self.col(page, "最初の締切")
        a = page.evaluate(f"""()=>{{const tr=document.querySelector('#tb tr'),s=tr.querySelector('td[data-col="{sal}"]'),d=tr.querySelector('td[data-col="{dl}"]');
          return {{sal:s.textContent,salClass:s.className,dl:d.textContent,more:!!d.querySelector('.approx'),
                  moreText:d.querySelector('.approx')&&d.querySelector('.approx').textContent,
                  tip:s.title}}}}""")
        self.assertRegex(a["sal"], r"^28(\.0)?–32(\.0)?$")
        self.assertIn("range", a["salClass"])
        self.assertEqual(a["dl"], "28/4/1〜")  # 最も早い日＋控えめな 〜
        self.assertTrue(a["more"])
        self.assertIn("28", a["tip"])
        b = page.evaluate(f"document.querySelectorAll('#tb tr')[1].querySelector('td[data-col=\"{sal}\"]').textContent")
        self.assertRegex(b, r"^25(\.0)?$")  # 同じ値ならそのまま
        page.click(f"th.c{sal} .lb")  # 畳んだままでも並べ替えられる（A は最大値32）
        self.assertEqual(self.row_labels(page), ["B甲／B乙", "C甲", "A甲／A乙／A丙"])
        page.click(f"th.c{sal} .lb")
        self.assertEqual(self.row_labels(page), ["A甲／A乙／A丙", "C甲", "B甲／B乙"])
        page.click(f"th.c{dl} .lb")  # 締切は最も早い日で並ぶ（A=4/1, B=4/10, C=7/1）
        self.assertEqual(self.row_labels(page), ["A甲／A乙／A丙", "B甲／B乙", "C甲"])

    # --- 描画の性能に関する構造（行が変わる操作で、触らなくてよいものに触らない） ---
    def test_hidden_columns_have_no_cells_and_no_fold_style_tag(self):
        page = self.open()
        info = page.evaluate("""()=>{const tr=document.querySelector('#tb tr'),cols=[...tr.cells].map(td=>+td.dataset.col);
          return {n:cols.length,sorted:cols.every((c,i)=>!i||cols[i-1]<c),headers:[...document.querySelectorAll('#hd th.ch')].map(t=>+t.dataset.col),
                  styles:document.querySelectorAll('style').length}}""")
        total = page.evaluate("JSON.parse(document.getElementById('data').textContent).columns.length")
        self.assertLess(info["n"], total - 20)  # 非表示の列（学位別・内訳・選考10種・業種1〜3位）は作らない
        self.assertTrue(info["sorted"])
        self.assertEqual(sorted(info["headers"]), page.evaluate("[...document.querySelector('#tb tr').cells].map(td=>+td.dataset.col)"))  # 見出しと行は同じ列（visCols）
        self.assertEqual(info["styles"], 1)  # .cN{display:none} の動的 <style> はない（ページの <style> だけ）
        self.assertNotIn("foldStyle", bv.APP_JS)
        before = page.evaluate("document.querySelector('#tb tr').cells.length")
        page.click(f"th.c{self.col(page, '選考')} .col-exp")  # 選考を10種に展開 → セルが増える
        self.assertEqual(page.evaluate("document.querySelector('#tb tr').cells.length"), before + 10 - 1)
        self.assertEqual(page.evaluate("[...document.querySelectorAll('#tb tr')].every(r=>r.cells.length===document.querySelector('#tb tr').cells.length)"), True)
        # クリックした列は論理列番号で選ばれる（表示位置ではない）
        es = self.col(page, "ES")
        page.click(f"#tb tr:nth-child(2) td[data-col='{es}']")
        self.assertEqual(page.evaluate("document.querySelector('#tb td.selc').dataset.col"), str(es))
        page.click("#hd .gfold[title='選考をまれな選考の1列に畳む']")  # 選んだ列が消えても壊れない
        self.assertEqual(page.evaluate("document.querySelectorAll('#tb td.selc').length"), 0)

    def test_tbody_is_patched_so_unchanged_rows_are_never_touched(self):
        page = self.open()
        page.evaluate("""()=>{window.log=[];new MutationObserver(ms=>ms.forEach(m=>{window.log.push([[...m.removedNodes].length,[...m.addedNodes].length])})).observe(document.getElementById('tb'),{childList:true});
          document.querySelectorAll('#tb tr').forEach((r,i)=>{r.dataset.mark=i})}""")
        flush = lambda: page.evaluate("async()=>{await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));const l=window.log;window.log=[];return [l.reduce((a,x)=>a+x[0],0),l.reduce((a,x)=>a+x[1],0)]}")
        page.click("#tb tr:nth-child(1) td.c0 .ct")  # 1社を展開（1行が3行に）。会社行1つを外し、メンバー行3つを足すだけ
        removed, added = flush()
        self.assertEqual((removed, added), (1, 3))
        self.assertEqual(page.evaluate("[...document.querySelectorAll('#tb tr')].slice(3).map(r=>r.dataset.mark)"), ["1", "2"])  # 残りの行は同じノード
        page.click("#tb tr:nth-child(1) td.c0 .ct")  # 収納
        removed, added = flush()
        self.assertEqual((removed, added), (3, 1))
        page.fill("#q", "C甲")  # 検索の絞り込み: 外れる行だけ消える。残る行は動かない
        removed, added = flush()
        self.assertEqual((removed, added), (2, 0))
        self.assertEqual(page.evaluate("document.querySelector('#tb tr').dataset.mark"), "2")
        page.fill("#q", "")  # 解除: 戻る行だけ足す（残っていた行は入れ直さない）
        removed, added = flush()
        self.assertEqual((removed, added), (0, 2))
        self.assertEqual(page.evaluate("[...document.querySelectorAll('#tb tr')].map(r=>r.dataset.mark||null)"), [None, None, "2"])  # 外れていた会社行は作り直す。残っていた行のノードはそのまま
        self.assertEqual(self.row_labels(page), ["A甲／A乙／A丙", "B甲／B乙", "C甲"])
        self.assertIn("function patchTbody(next)", bv.APP_JS)
        self.assertNotIn("tb.replaceChildren(f)", bv.APP_JS)

    def test_header_is_not_rebuilt_by_ordinary_renders_only_updated_in_place(self):
        page = self.open()
        sal = self.col(page, "初任給")
        page.evaluate("document.querySelectorAll('#hd th, #hd tr').forEach(e=>{e.dataset.keep='1'})")
        kept = lambda: page.evaluate("[...document.querySelectorAll('#hd th, #hd tr')].every(e=>e.dataset.keep==='1')")
        page.click(f"th.c{sal} .lb")  # 並べ替え
        self.assertTrue(kept())
        self.assertEqual(page.eval_on_selector(f"th.c{sal}", "t=>[t.classList.contains('sorted'),t.dataset.dir,t.getAttribute('aria-sort'),t.querySelector('.sd').textContent]"), [True, "asc", "ascending", "↑"])
        page.click("#hd th.c0 .head-all-tog")  # 全展開（ボタンの状態だけ更新）
        self.assertTrue(kept())
        self.assertEqual(page.get_attribute("#hd th.c0 .head-all-tog", "data-dir"), "down")
        page.fill("#q", "B")
        page.fill("#q", "")
        page.select_option("#industry-filter", "製造")
        page.select_option("#industry-filter", "")
        for box in ("#previous", "#unofficial"):
            page.evaluate("b=>document.querySelector(b).click()", box)
            page.evaluate("b=>document.querySelector(b).click()", box)
        page.select_option(f"th.c{sal} .degree-select", "修士")  # 学位切替も見出しは作り直さない
        self.assertTrue(kept())
        self.assertEqual(page.input_value(f"th.c{sal} .degree-select"), "修士")
        page.select_option("#panel .panel-degree-select", "博士")  # 右パネル側からでも、見出しのセレクトの値だけ同期する
        self.assertTrue(kept())
        self.assertEqual(page.input_value(f"th.c{sal} .degree-select"), "博士")
        page.click(f"th.c{self.col(page, '業種')} .col-exp")  # 列構成が変わったときだけ作り直す
        self.assertFalse(kept())
        self.assertIn("function updateHeaderSort()", bv.APP_JS)

    def test_row_changes_do_not_force_synchronous_layout_or_focus(self):
        page = self.open()
        page.evaluate("""()=>{window.calls=0;window.focused=0;const g=Element.prototype.getBoundingClientRect;
          Element.prototype.getBoundingClientRect=function(){window.calls++;return g.call(this)};
          const f=HTMLElement.prototype.focus;HTMLElement.prototype.focus=function(o){window.focused++;return f.call(this,o)};}""")
        sync = lambda js: page.evaluate("()=>{window.calls=0;window.focused=0;" + js + ";return [window.calls,window.focused]}")
        mouse_click = "document.querySelector('#tb td .ct').dispatchEvent(new MouseEvent('click',{bubbles:true,detail:1}))"  # マウスのクリック（detail=1。キーボード由来は 0）
        self.assertEqual(sync(mouse_click), [0, 0])  # マウスでの展開: 計測も focus もしない
        self.assertEqual(sync(mouse_click), [0, 0])
        self.assertEqual(sync("const i=document.getElementById('q');i.value='a';i.dispatchEvent(new Event('input',{bubbles:true}))"), [0, 0])
        self.assertEqual(sync(f"document.querySelector('#hd th.ch.c{self.col(page, '初任給')}').click()"), [0, 0])
        self.assertEqual(page.evaluate("document.querySelector('#hd .head-all-tog').disabled"), False)
        # ホバー中の帯は次のフレームで付け直す（その時に初めて計測する）。ポインターの動きには即応
        page.fill("#q", "")
        box = page.evaluate("(()=>{const r=document.querySelector('.wrap').getBoundingClientRect();return [r.left,r.top]})()")
        page.mouse.move(box[0] + 500, box[1] + 100)
        page.wait_for_function("!document.getElementById('hv').hidden")
        self.assertGreater(page.evaluate("window.calls"), 0)
        self.assertNotIn("MutationObserver", bv.APP_JS)
        page.evaluate("window.calls=0")
        page.fill("#q", "B")  # 行が入れ替わると、帯はポインターの下の行へ（次のフレームで）
        page.wait_for_timeout(300)
        state = page.evaluate("(()=>{const hv=document.getElementById('hv'),tr=[...document.querySelectorAll('#tb tr')];return [hv.hidden,tr.length]})()")
        self.assertEqual(state[1], 1)

    def test_degree_switch_replaces_only_the_summary_cells(self):
        page = self.open()
        sal = self.col(page, "初任給")
        page.evaluate("document.querySelectorAll('#tb td').forEach(t=>{t.dataset.keep='1'})")
        cell = lambda row: page.eval_on_selector(f"#tb tr:nth-child({row}) td[data-col='{sal}']", "t=>t.textContent")
        self.assertRegex(cell(1), r"^28(\.0)?–32(\.0)?$")
        page.select_option(f"th.c{sal} .degree-select", "修士")
        self.assertRegex(cell(1), r"^30(\.0)?–34(\.0)?$")  # 会社行のセルも作り直される（最小–最大）
        self.assertEqual(cell(2), "—")
        self.assertRegex(cell(3), r"^33(\.0)?$")
        replaced = page.evaluate(f"[...document.querySelectorAll('#tb td')].filter(t=>t.dataset.keep!=='1').map(t=>t.dataset.col)")
        self.assertEqual(set(replaced), {str(sal)})  # 差し替わったのは要約列のセルだけ。ほかの列には触れない
        self.assertEqual(len(replaced), 3)
        page.click(f"#tb tr:nth-child(3) td[data-col='{sal}']")  # 選択中のセルも更新後のセルに付く
        page.select_option(f"th.c{sal} .degree-select", "最大")
        self.assertEqual(page.evaluate("document.querySelectorAll('#tb td.selc').length"), 1)
        self.assertEqual(page.evaluate("document.querySelector('#tb td.selc').dataset.col"), str(sal))
        self.assertRegex(cell(3), r"^修33(\.0)?$")  # 最大 = 学位の最大値（どの学位かを前置の1文字で示す）
        page.select_option(f"th.c{sal} .degree-select", "学士")
        self.assertRegex(cell(3), r"^27(\.0)?$")
        # 要約列で並べ替え中なら順序も付け直す
        page.click(f"th.c{sal} .lb")
        page.select_option(f"th.c{sal} .degree-select", "修士")
        self.assertEqual(self.row_labels(page), ["C甲", "A甲／A乙／A丙", "B甲／B乙"])  # 33 < 34（最大）、修士なしの B は末尾

    def test_all_toggle_is_in_the_assignment_heading_above_the_row_toggles(self):
        page = self.open()
        self.assertEqual(page.query_selector("#toggle-all-btn"), None)
        geo = page.evaluate("""()=>{const b=document.querySelector('#hd th.c0 .head-all-tog'),r=b.getBoundingClientRect(),ct=document.querySelector('#tb td .ct').getBoundingClientRect(),
          lb=document.querySelector('#hd th.c0 .lb').getBoundingClientRect(),name=document.querySelector('#tb tr:nth-child(3) td.c0').getBoundingClientRect();
          return {btn:[r.width,r.height],left:Math.abs(r.left-ct.left)<1,labelAlign:Math.abs(lb.left-(name.left+8+40))<1.5,text:b.dataset.dir,
                  label:b.getAttribute('aria-label'),exp:b.getAttribute('aria-expanded'),dis:b.disabled}}""")
        self.assertEqual(geo["btn"], [22, 22])
        self.assertTrue(geo["left"])  # 各行の ▸ と同じ位置（真上）
        self.assertTrue(geo["labelAlign"])  # 見出しの「配属先」は、各行の社名と同じ開始位置
        self.assertEqual((geo["text"], geo["exp"], geo["dis"]), ("right", "false", False))
        self.assertIn("展開", geo["label"])
        page.click("#hd th.c0 .head-all-tog")
        self.assertEqual(page.get_attribute("#hd th.c0 .head-all-tog", "data-dir"), "down")
        self.assertEqual(page.get_attribute("#hd th.c0 .head-all-tog", "aria-expanded"), "true")
        self.assertEqual(page.evaluate("document.querySelectorAll('th.sorted').length"), 0)  # 並べ替えに伝わらない
        self.assertEqual(page.evaluate("document.querySelectorAll('#tb tr').length"), 6)
        self.assertEqual(page.evaluate("document.querySelector('#tb tr td').rowSpan"), 3)  # 同じ配属先のセルを結合
        self.assertEqual(page.eval_on_selector("#tb tr td .ct", "e=>e.textContent+e.firstChild.dataset.dir"), "down")
        page.focus("#hd th.c0 .head-all-tog")
        page.keyboard.press("Enter")  # キーボードでも並べ替えに伝わらない
        self.assertEqual(page.evaluate("document.querySelectorAll('#tb tr').length"), 3)
        self.assertEqual(page.evaluate("document.querySelectorAll('th.sorted').length"), 0)
        self.assertEqual(page.eval_on_selector("#tb tr td .ct", "e=>e.firstChild.dataset.dir+e.textContent"), "right3")
        page.fill("#q", "存在しない")  # 開閉できる会社が 0 件なら disabled
        self.assertTrue(page.is_disabled("#hd th.c0 .head-all-tog"))
        page.fill("#q", "")

    def test_two_digit_count_fits_the_36px_toggle_and_the_name_is_not_squeezed(self):
        slots = [slot(2028, ["A"], [(300000 + i * 1000, "official")], name=f"枠{i:02d}") for i in range(12)]
        path = Path(self.tmp.name) / "twelve.html"
        path.write_text(bv.build_html(*bv.build_rows({"P": profile("P", "採用元社"), "A": profile("A", "配属あいうえおかきくけこ")},
                                                   [{"recruitment_year": 2028, "publishing_company_id": "P", "application_slots": slots}])), encoding="utf-8")
        page = self.open(path=path)
        geo = page.evaluate("""()=>{const td=document.querySelector('#tb td.c0'),b=td.querySelector('.ct'),n=b.querySelector('.ct-n'),br=b.getBoundingClientRect(),nr=n.getBoundingClientRect();
          return {count:n.textContent,btn:br.width,inside:nr.right<=br.right+0.5&&nr.left>=br.left-0.5,tdw:td.getBoundingClientRect().width,
                  pad:[getComputedStyle(td).paddingLeft,getComputedStyle(td).paddingRight],nameLeft:td.querySelector('.ct').getBoundingClientRect().right}}""")
        self.assertEqual(geo["count"], "12")
        self.assertEqual((geo["btn"], geo["tdw"]), (36, 176))
        self.assertTrue(geo["inside"])  # 2桁の件数が36px のボタンに収まる
        self.assertEqual(geo["pad"], ["8px", "10px"])

    def test_only_the_toggle_button_expands_and_the_company_name_selects_the_row_and_shows_details(self):
        page = self.open()
        rows = lambda: page.evaluate("document.querySelectorAll('#tb tr').length")
        panel_title = lambda: page.inner_text("#panel h2")
        self.assertEqual(rows(), 3)
        page.mouse.click(*page.evaluate("(()=>{const r=document.querySelector('#tb tr:nth-child(2) td.c0').getBoundingClientRect();return [r.left+110,r.top+r.height/2]})()"))  # 社名（▸ ボタンの右）
        self.assertEqual(rows(), 3)  # 社名のクリックでは開閉しない
        self.assertEqual(panel_title(), "配属B")  # その行を選んで、右パネルに詳細
        self.assertTrue(page.evaluate("document.querySelector('#tb tr.sel td.c1').textContent.startsWith('B')"))
        self.assertIn("配属B", page.inner_text("#panel .p-head"))
        # .ct ボタンのクリック・Enter・Space だけが開閉（ボタンは <button type="button">、aria-expanded・title つき）
        info = page.evaluate("""()=>{const b=document.querySelector('#tb tr:nth-child(2) td.c0 .ct'),td=b.closest('td');
          return [b.tagName,b.type,b.getAttribute('aria-expanded'),b.title,td.tabIndex,td.hasAttribute('aria-expanded'),td.className.includes('gtog'),getComputedStyle(b).cursor]}""")
        self.assertEqual(info, ["BUTTON", "button", "false", "この配属先の2行を展開", -1, False, False, "pointer"])
        page.click("#tb tr:nth-child(2) td.c0 .ct")
        self.assertEqual(rows(), 4)
        self.assertEqual(panel_title(), "配属B")  # 開閉と同時にその行を選ぶ
        self.assertEqual(page.get_attribute("#tb tr:nth-child(2) td.c0 .ct", "aria-expanded"), "true")
        page.focus("#tb tr:nth-child(2) td.c0 .ct")
        page.keyboard.press("Space")
        self.assertEqual(rows(), 3)
        self.assertEqual(page.evaluate("document.activeElement.className"), "ct")  # キーボードで開閉したあとも、同じ ▸ ボタンにフォーカス
        page.keyboard.press("Enter")
        self.assertEqual(rows(), 4)
        self.assertEqual(page.evaluate("document.activeElement.className"), "ct")
        page.keyboard.press("Enter")
        self.assertEqual(rows(), 3)
        # ボタンのホバーは、ボタンだけが反応する（セル全体は反応しない）
        page.hover("#tb tr:nth-child(2) td.c0 .ct")
        react = page.evaluate("""()=>{const b=document.querySelector('#tb tr:nth-child(2) td.c0 .ct');return [getComputedStyle(b).backgroundColor,getComputedStyle(b.closest('td')).backgroundColor]}""")
        self.assertNotEqual(react[0], "rgba(0, 0, 0, 0)")  # ボタンはホバーで色が付く
        page.evaluate("document.activeElement.blur()")
        page.mouse.move(*page.evaluate("(()=>{const r=document.querySelector('#tb tr:nth-child(2) td.c0').getBoundingClientRect();return [r.left+110,r.top+r.height/2]})()"))
        self.assertEqual(page.evaluate("getComputedStyle(document.querySelector('#tb tr:nth-child(2) td.c0 .ct')).backgroundColor"), "rgba(0, 0, 0, 0)")  # 社名の上では反応しない
        self.assertEqual(page.evaluate("getComputedStyle(document.querySelector('#tb tr:nth-child(2) td.c0')).backgroundColor"), react[1])

    def test_company_name_click_opens_the_popover_only_when_there_is_evidence_and_works_on_a_merged_cell(self):
        page = self.open()
        page.click("#hd th.c0 .head-all-tog")
        self.assertEqual(page.evaluate("document.querySelectorAll('#tb tr').length"), 6)
        first = page.evaluate("(()=>{const r=document.querySelector('#tb tr').cells[0].getBoundingClientRect();return [r.left,r.top,r.width,r.height]})()")
        trs = page.evaluate("[...document.querySelectorAll('#tb tr')].slice(0,3).map(r=>{const b=r.getBoundingClientRect();return [b.top,b.height]})")
        self.assertEqual(page.evaluate("document.querySelector('#tb tr').cells[0].rowSpan"), 3)  # 結合した配属先セル
        x = first[0] + 150  # 社名のあたり（▸/▾ ボタンの右）
        for k, name in enumerate(("A甲", "A乙", "A丙")):  # 結合したセルの、どの高さの社名をクリックしても、その高さの行を選ぶ
            page.mouse.click(x, trs[k][0] + trs[k][1] / 2)
            self.assertEqual(page.evaluate("document.querySelector('#tb tr.sel td.c1').textContent"), name)
            self.assertEqual(page.evaluate("document.querySelectorAll('#tb tr').length"), 6)  # 開閉しない
            self.assertEqual(page.inner_text("#panel h2"), "配属A")
        page.mouse.click(first[0] + 26, trs[0][0] + trs[0][1] / 2)  # ▾ ボタン: 収納（A の3行が会社行1行に）
        self.assertEqual(page.evaluate("document.querySelectorAll('#tb tr').length"), 4)

    def test_panel_toggle_closes_the_panel_and_the_table_takes_the_full_width_and_is_remembered(self):
        page = self.open()
        before = page.evaluate("document.querySelector('.wrap').getBoundingClientRect().width")
        self.assertAlmostEqual(page.evaluate("document.getElementById('panel').getBoundingClientRect().width"), 420, delta=1)
        page.click("#panel-toggle")
        self.assertFalse(page.is_visible("#panel"))
        after = page.evaluate("document.querySelector('.wrap').getBoundingClientRect().width")
        self.assertGreater(after, before + 400)
        self.assertEqual(page.evaluate("localStorage.getItem('viewerPanelOpen')"), "0")
        page.reload()
        page.wait_for_selector("#tb tr")
        self.assertFalse(page.is_visible("#panel"))
        page.click("#panel-toggle")
        self.assertTrue(page.is_visible("#panel"))
        page.click("#panel .p-close")  # パネル右上の × でも閉じる
        self.assertFalse(page.is_visible("#panel"))
        self.assertEqual(page.evaluate("localStorage.getItem('viewerPanelOpen')"), "0")
        small = self.open(width=1100)
        self.assertAlmostEqual(small.evaluate("document.getElementById('panel').getBoundingClientRect().width"), 360, delta=1)

    def test_panel_first_view_has_the_six_kpis_and_a_sticky_header(self):
        page = self.open(height=800)
        info = page.evaluate("""()=>{const p=document.getElementById('panel'),k=document.querySelector('#panel .kpi'),
          kr=k.getBoundingClientRect(),pr=p.getBoundingClientRect(),h=document.querySelector('#panel .p-head');
          return {cards:k.children.length,inView:kr.bottom<=pr.bottom,name:document.querySelector('#panel h2').textContent,
                  nameSize:getComputedStyle(document.querySelector('#panel h2')).fontSize,sticky:getComputedStyle(h).position,
                  big:getComputedStyle(document.querySelector('#panel .stat.primary .v')).fontSize,
                  headings:[...document.querySelectorAll('#panel .psec-h h3')].map(x=>x.textContent)}}""")
        self.assertEqual(info["cards"], 6)
        grid = page.evaluate("[...document.querySelectorAll('#panel .kpi-card')].map(c=>{const r=c.getBoundingClientRect();return [Math.round(r.left),Math.round(r.top),Math.round(r.width)]})")
        self.assertEqual(len({g[0] for g in grid}), 2)  # 2列×3段。空きマスなし
        self.assertEqual(len({g[1] for g in grid}), 3)
        self.assertEqual(len({g[2] for g in grid}), 1)  # 均等な幅
        self.assertEqual(page.eval_on_selector_all("#panel .kpi-card .l", "e=>e.slice(0,2).map(x=>x.firstChild.textContent)"), ["初任給", "最初の締切"])
        self.assertEqual(page.input_value("#panel .stat.primary .panel-degree-select"), "学士")  # 学位は初任給カードのラベル行のセレクト
        deg = page.evaluate("""()=>[...document.querySelectorAll('#panel .deg-card')].map(c=>{const h=c.querySelector('.dh').getBoundingClientRect(),v=c.querySelector('.v').getBoundingClientRect();
          return [c.querySelector('.l').textContent,v.top>=h.bottom,c.querySelector('.v').textContent.includes('万円')]})""")
        self.assertEqual(deg, [["学士", True, False], ["修士", True, False], ["博士", True, False]])  # 数値は学位名の下段。単位は見出しへ
        self.assertTrue(info["inView"])
        self.assertEqual(info["name"], "配属A")
        self.assertEqual((info["nameSize"], info["sticky"], info["big"]), ("18px", "sticky", "22px"))
        self.assertEqual(info["headings"], ["事業概要", "枠の違い", "初任給（学位別・万円/月）", "選考工程", "募集回", "企業情報（配属先）"])
        page.click("#panel .stat.primary")  # KPI カードのクリックで根拠
        page.wait_for_selector("#pop:not([hidden])")
        self.assertIn("初任給", page.inner_text("#pop"))

    def test_theme_toggle_switches_and_is_remembered(self):
        page = self.open(scheme="light")
        bg = lambda: page.evaluate("getComputedStyle(document.body).backgroundColor")
        self.assertEqual(bg(), "rgb(248, 249, 251)")
        page.click("#theme-btn")
        self.assertEqual(page.evaluate("document.documentElement.dataset.theme"), "dark")
        self.assertEqual(bg(), "rgb(11, 14, 20)")
        self.assertEqual(page.evaluate("localStorage.getItem('viewerTheme')"), "dark")
        page.reload()
        page.wait_for_selector("#tb tr")
        self.assertEqual(bg(), "rgb(11, 14, 20)")
        page.click("#theme-btn")
        self.assertEqual(bg(), "rgb(248, 249, 251)")
        dark_os = self.open(scheme="dark")  # OS がダークなら、保存がなくてもダーク。手動でライトにもできる
        self.assertEqual(dark_os.evaluate("getComputedStyle(document.body).backgroundColor"), "rgb(11, 14, 20)")
        dark_os.click("#theme-btn")
        self.assertEqual(dark_os.evaluate("document.documentElement.dataset.theme"), "light")
        self.assertEqual(dark_os.evaluate("getComputedStyle(document.body).backgroundColor"), "rgb(248, 249, 251)")

    def test_help_dialog_opens_from_the_top_bar_and_closes(self):
        page = self.open()
        self.assertFalse(page.is_visible("#help-modal"))
        page.click("#help-btn")
        self.assertTrue(page.is_visible("#help-modal"))
        self.assertIn("調査は AI（GPT-6 luna）が自動で行ったもので", page.inner_text("#help-modal"))
        page.keyboard.press("Escape")
        self.assertFalse(page.is_visible("#help-modal"))
        page.click("#help-btn")
        page.click("#help-close")
        self.assertFalse(page.is_visible("#help-modal"))

    def test_marks_use_the_shared_colors_in_table_and_panel(self):
        slots = [slot(2027, ["A"], [(250000, "official")], name="前年枠"),
                 slot(2028, ["B"], [(280000, "unofficial"), (290000, "unofficial")], name="非公式枠")]
        profiles = {"P": profile("P", "採用元社"), "A": profile("A", "配属A"), "B": profile("B", "配属B")}
        path = Path(self.tmp.name) / "marks.html"
        path.write_text(bv.build_html(*bv.build_rows(profiles, [{"recruitment_year": 2028, "publishing_company_id": "P",
                                                                 "application_slots": slots}])), encoding="utf-8")
        page = self.open(path=path)
        ci = self.col(page, "初任給")
        style = lambda sel: page.evaluate("s=>{const e=document.querySelector(s),c=getComputedStyle(e);return [c.color,c.backgroundColor,c.paddingLeft,c.borderTopLeftRadius]}", sel)
        prev = style(f"#tb tr:nth-child(1) td.c{ci}")
        self.assertEqual(prev[0], "rgb(37, 99, 235)")  # 前年度＝--prev-fg
        name = style("#tb tr:nth-child(1) td.c0")
        self.assertEqual(name[0], "rgb(17, 24, 39)")  # 社名は --text-primary（リンク青ではない）
        slot_cell = style("#tb tr:nth-child(1) td.c1")
        self.assertEqual(slot_cell[0], "rgb(37, 99, 235)")  # 前年度のみの枠だけ --prev-fg
        unofficial = style(f"#tb tr:nth-child(2) td.c{ci} .mk-u")
        self.assertEqual(unofficial[1], "rgba(217, 119, 6, 0.11)")  # 非公式＝淡いアンバーの背景（点線の下線はない）
        self.assertEqual(page.evaluate(f"getComputedStyle(document.querySelector('#tb tr:nth-child(2) td.c{ci} .mk-u')).textDecorationLine"), "none")
        dot = page.evaluate(f"""()=>{{const d=document.querySelector('#tb tr:nth-child(2) td.c{ci} .mk-m-dot'),c=getComputedStyle(d);
          return [d.textContent,c.fontSize,c.fontWeight,c.verticalAlign,c.marginLeft,c.position]}}""")
        self.assertEqual(dot, ["+", "9px", "700", "super", "2px", "static"])  # 同順位の別候補＝値の後ろの小さな上付き +
        page.click("#tb tr:nth-child(2) td.c0")
        badges = page.evaluate("[...document.querySelectorAll('#panel .stat.primary .b')].map(b=>[b.textContent,getComputedStyle(b).color])")
        self.assertEqual(badges, [["非", "rgb(180, 83, 9)"], ["+", "rgb(15, 118, 110)"]])  # パネルのバッジも表と同じ色

    def test_mobile_row_tap_opens_a_bottom_sheet_and_the_backdrop_or_close_returns_to_the_list(self):
        page = self.open(width=390, height=800)
        self.assertFalse(page.is_visible("#industry-filter"))  # 検索欄だけ常時表示。ほかは「絞込・表示」に収める
        self.assertTrue(page.is_visible("#q"))
        page.click("#filter-toggle")
        self.assertTrue(page.is_visible("#industry-filter"))
        self.assertTrue(page.is_visible("#previous") and page.is_visible("#unofficial"))  # 引き出しは業種フィルタ＋データ条件だけ
        self.assertEqual(page.evaluate("document.querySelectorAll('#toolbar .tb-extra button:not([hidden]), #toolbar .tb-extra select').length"), 1)
        page.click("#filter-toggle")
        self.assertFalse(page.is_visible("#industry-filter"))
        self.assertFalse(page.is_visible("#panel"))
        y = page.evaluate("document.querySelector('#tb tr:nth-child(3)').getBoundingClientRect().top+10")
        page.mouse.click(250, y)  # 行のタップ
        page.wait_for_timeout(400)
        box = page.evaluate("(()=>{const r=document.getElementById('panel').getBoundingClientRect();return [r.top,r.bottom,innerHeight,window.scrollY]})()")
        self.assertTrue(page.evaluate("document.getElementById('app').classList.contains('sheet-open')"))
        self.assertAlmostEqual(box[1], box[2], delta=1)  # 下端に貼り付くスライドアップ
        self.assertGreater(box[0], 100)  # 一覧が背景に見える（全画面ではない）
        self.assertEqual(box[3], 0)  # ページ下部へのスクロールはしない
        self.assertIn("配属C", page.inner_text("#panel h2"))
        page.mouse.click(190, 50)  # 背景のタップ
        page.wait_for_timeout(400)
        self.assertFalse(page.evaluate("document.getElementById('app').classList.contains('sheet-open')"))
        self.assertFalse(page.is_visible("#panel"))
        page.mouse.click(250, y)
        page.wait_for_timeout(400)
        page.click("#panel .p-close")
        page.wait_for_timeout(400)
        self.assertFalse(page.is_visible("#panel"))
        self.assertEqual(page.evaluate("document.querySelector('#tb tr td.c0').getBoundingClientRect().width"), 136)  # スマホの配属先は136px

    def test_desktop_column_widths(self):
        page = self.open()
        widths = page.evaluate("""()=>{const t=document.querySelector('#tb tr:nth-child(3)');
          return [t.cells[0].getBoundingClientRect().width,t.cells[1].getBoundingClientRect().width,getComputedStyle(t.cells[0]).fontWeight]}""")
        self.assertEqual(widths, [176, 176, "650"])

    def test_encrypted_page_unlocks_with_the_password_and_keeps_the_lock_card(self):
        path = Path(self.tmp.name) / "locked.html"
        path.write_text(explorer_html("pass-123"), encoding="utf-8")
        context = self.browser.new_context(viewport={"width": 1200, "height": 800})
        self.addCleanup(context.close)
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(path.as_uri())
        if not page.evaluate("!!(window.crypto&&crypto.subtle&&window.DecompressionStream)"):
            self.skipTest("crypto.subtle is not available for file URLs")
        self.assertTrue(page.is_visible("#lock"))
        self.assertTrue(page.evaluate("document.getElementById('app').hidden"))
        self.assertEqual(page.evaluate("getComputedStyle(document.querySelector('#lock form')).borderTopLeftRadius"), "14px")
        page.fill("#pw", "wrong")
        page.click("#lockbtn")
        page.wait_for_function("document.getElementById('lockerr').textContent.length>0")
        self.assertEqual(page.inner_text("#lockerr"), "合言葉が違います。")
        page.fill("#pw", "pass-123")
        page.click("#lockbtn")
        page.wait_for_selector("#tb tr")
        self.assertFalse(page.is_visible("#lock"))
        self.assertEqual(page.inner_text("#info"), "3社・6枠")
        self.assertTrue(page.evaluate("!!sessionStorage.getItem('viewerKey')"))
        page.reload()  # sessionStorage の鍵で、合言葉なしに開く
        page.wait_for_selector("#tb tr")
        self.assertEqual(errors, [])


def past_html():
    """基準日 2027-06-15 で確かめる、募集回の組み合わせ。
    X: 1次は終了（5/1）、2次は受付中（6/1開始・7/1締切）。 Y: 全回が終了。 Z: 締切が後日案内。 W: 前年度の枠だけ（締切 2026-08-31、+1年で 2027-08-31）。
    V: 2枠（V1は終了、V2は受付中）。"""
    profiles = {"P": profile("P", "採用元社")}
    for cid in "XYZWV":
        profiles[cid] = profile(cid, "配属" + cid)
    slots = [
        slot(2028, ["X"], [(300000, "official")], [win("1次", ["2027-04-01"], ["2027-05-01"]), win("2次", ["2027-06-01"], ["2027-07-01"])], name="X1"),
        slot(2028, ["Y"], [(310000, "official")], [win("唯一の回", ["2027-02-01"], ["2027-03-01"])], name="Y1"),
        slot(2028, ["Z"], [(320000, "official")], [win("後日", ["2027-05-01"], later=True)], name="Z1"),
        slot(2027, ["W"], [(330000, "official")], [win("前年度の回", ["2026-06-01"], ["2026-08-31"])], name="W1"),
        slot(2028, ["V"], [(250000, "official")], [win("V1の回", ["2027-02-01"], ["2027-03-01"])], name="V1"),
        slot(2028, ["V"], [(260000, "official")], [win("V2の回", ["2027-07-01"], ["2027-08-01"])], name="V2"),
    ]
    slots[0]["starting_salary"]["records"][0]["source"]["url"] = "https://www.example.org/x"
    built = bv.build_rows(profiles, [{"recruitment_year": 2028, "publishing_company_id": "P", "application_slots": slots}])
    return bv.build_html(*built)


@unittest.skipIf(sync_playwright is None, "playwright is required for browser checks")
class ExcludePastBrowserTest(unittest.TestCase):
    TODAY = "2027-06-15"

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.path = Path(cls.tmp.name) / "past.html"
        cls.path.write_text(past_html(), encoding="utf-8")
        cls.pw = sync_playwright().start()
        try:
            cls.browser = cls.pw.chromium.launch()
        except Exception as e:
            cls.pw.stop()
            cls.tmp.cleanup()
            raise unittest.SkipTest(f"chromium is not available: {e}")

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        cls.tmp.cleanup()

    def open(self, today=TODAY, width=1400):
        context = self.browser.new_context(viewport={"width": width, "height": 900})
        self.addCleanup(context.close)
        if today:
            context.add_init_script(f"window.__VIEWER_TODAY__='{today}'")
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        self.addCleanup(lambda: self.assertEqual(errors, []))
        page.goto(self.path.as_uri())
        page.wait_for_selector("#tb tr")
        return page

    @staticmethod
    def col(page, name):
        return page.evaluate("n=>JSON.parse(document.getElementById('data').textContent).columns.indexOf(n)", name)

    def cells(self, page, name):
        """{行の応募枠名: セルの文字}"""
        ci = self.col(page, name)
        return dict(page.evaluate("c=>[...document.querySelectorAll('#tb tr')].map(r=>[r.querySelector('td.c1').textContent,r.querySelector(`td[data-col='${c}']`).textContent])", ci))

    def toggle(self, page, selector="#exclude-past"):
        page.evaluate("s=>document.querySelector(s).click()", selector)

    def test_toggle_is_in_the_schedule_group_heading_not_the_toolbar_and_is_off_by_default(self):
        page = self.open()
        self.assertIsNone(page.query_selector("#toolbar #exclude-past"))  # ツールバーにはない
        self.assertIsNone(page.query_selector("#exclude-past-wrap"))
        self.assertEqual(len(page.query_selector_all("#toolbar label.chk")), 3)  # 前年度・日程+1年・非公式だけ
        info = page.evaluate("""()=>{const b=document.getElementById('exclude-past'),th=b.closest('th');
          return {tag:b.tagName,type:b.type,cls:b.className,pressed:b.getAttribute('aria-pressed'),text:b.textContent.trim(),title:b.title,group:th.querySelector('.gl>span').textContent,
                  isGroup:th.classList.contains('gh'),h:b.getBoundingClientRect().height,fs:getComputedStyle(b).fontSize,pad:getComputedStyle(b).paddingLeft,svg:!!b.querySelector('svg')}}""")
        self.assertEqual((info["tag"], info["type"], info["cls"], info["pressed"], info["text"], info["group"], info["isGroup"]),
                         ("BUTTON", "button", "gh-tgl", "false", "締切済除外", "日程", True))
        self.assertEqual((info["h"], info["fs"], info["pad"], info["svg"]), (20, "10.5px", "7px", True))
        self.assertIn("締切が今日より前", info["title"])
        self.assertEqual(self.cells(page, "最初の締切")["X1"], "27/5/1")  # オフ: 従来どおり全回から最も早い日
        self.assertEqual(self.cells(page, "最初の募集開始")["X1"], "27/4/1")
        self.assertIsNone(page.query_selector("#panel .past-windows"))  # オフでは折りたたみはない
        self.assertEqual(page.get_attribute("#panel .panel-exclude-past", "aria-pressed"), "false")  # 右パネルの「募集回」にも同じ切替

    def test_toggle_does_not_widen_the_schedule_columns_or_disturb_the_heading_rows(self):
        page = self.open()
        measure = """()=>({widths:[...document.querySelectorAll('#hd th.ch')].map(t=>[+t.dataset.col,Math.round(t.getBoundingClientRect().width*10)/10]),
          gh:[...document.querySelectorAll('#hd th.gh')].map(t=>[t.querySelector('.gl>span').textContent,Math.round(t.getBoundingClientRect().width*10)/10,Math.round(t.getBoundingClientRect().height)]),
          labels:[...new Set([...document.querySelectorAll('#hd th.ch .t1')].filter(e=>e.offsetParent).map(e=>Math.round(e.getBoundingClientRect().top*10)/10))],
          rows:[...document.querySelectorAll('#hd tr')].map(r=>Math.round(r.getBoundingClientRect().height))})"""
        with_toggle = page.evaluate(measure)
        page.add_style_tag(content="#exclude-past{display:none!important}")
        without = page.evaluate(measure)
        self.assertEqual(with_toggle["widths"], without["widths"])  # 初開・初締（と全列）の幅は、トグルの有無で変わらない
        self.assertEqual(with_toggle["gh"], without["gh"])  # 日程グループの幅も
        self.assertEqual(with_toggle["rows"], without["rows"])
        self.assertEqual(with_toggle["rows"][0], 28)  # グループ見出しの高さ
        self.assertEqual(len(with_toggle["labels"]), 1)  # 列見出し1行目の Y 座標は一直線のまま
        self.assertEqual(with_toggle["labels"], without["labels"])
        # トグルは日程グループの幅（初開＋初締）に収まっている
        # ボタンを見せた状態で、ボタンがグループのセルからはみ出さない
        page2 = self.open()
        fit = page2.evaluate("""()=>{const b=document.getElementById('exclude-past').getBoundingClientRect(),g=document.getElementById('exclude-past').closest('th').getBoundingClientRect(),l=document.querySelector('#hd th.gh .gl>span').getBoundingClientRect();
          return [b.left>=g.left,b.right<=g.right,b.left>=l.right,Math.abs((b.top+b.height/2)-(l.top+l.height/2))<3]}""")
        self.assertEqual(fit, [True, True, True, True])  # 日程ラベルの右横の同じ行

    def test_clicking_the_toggle_does_not_open_the_group_popup_and_works_by_keyboard(self):
        page = self.open()
        page.click("#exclude-past")
        self.assertTrue(page.evaluate("document.getElementById('pop').hidden"))  # th.gh のクリック（グループ説明）に伝わらない
        self.assertEqual(page.get_attribute("#exclude-past", "aria-pressed"), "true")
        self.assertIn("on", page.get_attribute("#exclude-past", "class").split())
        self.assertIn("除外中", page.get_attribute("#exclude-past", "title"))
        self.assertEqual(page.get_attribute("#panel .panel-exclude-past", "aria-pressed"), "true")  # 右パネルとも同期
        self.assertEqual(self.cells(page, "最初の締切")["X1"], "27/7/1")
        page.focus("#exclude-past")
        page.keyboard.press("Enter")
        self.assertEqual(page.get_attribute("#exclude-past", "aria-pressed"), "false")
        page.keyboard.press("Space")
        self.assertEqual(page.get_attribute("#exclude-past", "aria-pressed"), "true")
        self.assertTrue(page.evaluate("document.getElementById('pop').hidden"))
        # 日程の見出しの別の場所をクリックすれば、これまでどおりグループの説明
        page.click("#hd th.gh >> text=日程")
        self.assertFalse(page.evaluate("document.getElementById('pop').hidden"))

    def test_header_toggle_is_updated_in_place_without_rebuilding_the_heading(self):
        page = self.open()
        page.evaluate("document.querySelectorAll('#hd th, #hd tr, #hd button').forEach(e=>{e.dataset.keep='1'})")
        page.click("#exclude-past")
        page.click("#exclude-past")
        page.click("#exclude-past")
        self.assertTrue(page.evaluate("[...document.querySelectorAll('#hd th, #hd tr, #hd button')].every(e=>e.dataset.keep==='1')"))  # 見出しは作り直さない（ボタンの状態だけ更新）
        self.assertEqual(page.get_attribute("#exclude-past", "aria-pressed"), "true")
        self.assertIn("function updateExcludePastToggles()", bv.APP_JS)

    def test_panel_toggle_switches_and_stays_in_sync_with_the_heading(self):
        page = self.open()
        page.evaluate("[...document.querySelectorAll('#tb tr')].find(r=>r.querySelector('td.c1').textContent==='X1').querySelector('td.c1').click()")
        info = page.evaluate("""()=>{const s=[...document.querySelectorAll('#panel .psec')].find(x=>x.querySelector('h3').textContent==='募集回'),b=s.querySelector('.panel-exclude-past'),h=s.querySelector('.psec-h'),r=b.getBoundingClientRect(),hr=h.getBoundingClientRect();
          return {text:b.textContent.trim(),pressed:b.getAttribute('aria-pressed'),right:Math.abs(hr.right-r.right)<2,cls:b.className,h:r.height}}""")
        self.assertEqual((info["text"], info["pressed"], info["right"], info["cls"], info["h"]), ("締切済除外", "false", True, "panel-exclude-past", 20))  # 見出しの右端
        page.click("#panel .panel-exclude-past")
        self.assertEqual(page.get_attribute("#exclude-past", "aria-pressed"), "true")  # 見出しに反映
        self.assertEqual(page.get_attribute("#panel .panel-exclude-past", "aria-pressed"), "true")
        self.assertEqual(self.cells(page, "最初の締切")["X1"], "27/7/1")
        self.assertEqual(page.evaluate("document.querySelectorAll('#panel details.past-windows').length"), 1)
        self.assertEqual(page.evaluate("JSON.parse(localStorage.getItem('viewerDisplay')).excludePast"), True)
        page.click("#exclude-past")  # 見出し側で戻すと、パネル側も戻る
        self.assertEqual(page.get_attribute("#panel .panel-exclude-past", "aria-pressed"), "false")
        self.assertEqual(page.evaluate("document.querySelectorAll('#panel details.past-windows').length"), 0)
        page.click("#panel .panel-exclude-past")
        page.click("#panel .panel-exclude-past")
        self.assertEqual(page.get_attribute("#exclude-past", "aria-pressed"), "false")

    def test_first_round_closed_moves_the_dates_and_the_panel_kpi_up_to_the_second_round(self):
        page = self.open()
        self.toggle(page)
        self.assertEqual(self.cells(page, "最初の募集開始")["X1"], "27/6/1")  # 2次の開始（開始済みでも締切前＝受付中は残る）
        self.assertEqual(self.cells(page, "最初の締切")["X1"], "27/7/1")
        page.evaluate("document.querySelector('#tb tr td.c1').click()")  # X の行を選ぶ
        kpi = page.evaluate("[...document.querySelectorAll('#panel .kpi-card')].map(c=>[c.querySelector('.l').textContent,c.querySelector('.v').textContent])")
        self.assertIn(["最初の締切", "27/7/1"], kpi)  # 右パネルのKPIも繰り上がる
        # 右パネルの「募集回」: 有効な回は通常のカード、終わった回は折りたたみ
        wins = page.evaluate("""()=>{const s=[...document.querySelectorAll('#panel .psec')].find(x=>x.querySelector('h3').textContent==='募集回');
          return {cards:[...s.querySelectorAll(':scope>.win')].map(w=>w.querySelector('.n').textContent),
                  summary:s.querySelector('details.past-windows>summary').textContent,open:s.querySelector('details.past-windows').open,
                  past:[...s.querySelectorAll('details.past-windows .win')].map(w=>[w.querySelector('.n').textContent,w.classList.contains('past'),!!w.querySelector('.b.done')]),
                  empty:!!s.querySelector('.empty-win')}}""")
        self.assertEqual(wins["cards"], ["2次"])
        self.assertEqual(wins["summary"], "終了した募集回（1件）")
        self.assertFalse(wins["open"])  # 折りたたみ
        self.assertEqual(wins["past"], [["1次終了", True, True]])
        self.assertFalse(wins["empty"])
        self.toggle(page)  # オフに戻すと、全回が通常のカード
        wins = page.evaluate("""()=>{const s=[...document.querySelectorAll('#panel .psec')].find(x=>x.querySelector('h3').textContent==='募集回');
          return [[...s.querySelectorAll('.win')].length,!!s.querySelector('details.past-windows')]}""")
        self.assertEqual(wins, [2, False])
        self.assertEqual(self.cells(page, "最初の締切")["X1"], "27/5/1")

    def test_a_row_whose_rounds_are_all_closed_stays_with_dates_dashed_and_sorted_last(self):
        page = self.open()
        self.toggle(page)
        self.assertEqual(page.evaluate("document.querySelectorAll('#tb tr').length"), 5)  # 行は隠さない（X・Y・Z・W・V）
        deadline = self.cells(page, "最初の締切")
        self.assertEqual(deadline["Y1"], "—")
        self.assertEqual(self.cells(page, "最初の募集開始")["Y1"], "—")
        sort_col = self.col(page, "最初の締切")
        for _ in range(2):  # 昇順でも降順でも、—（全回終了）は末尾
            page.click(f"th.c{sort_col} .lb")
            labels = page.eval_on_selector_all("#tb tr", "rs=>rs.map(r=>r.querySelector('td.c1').textContent)")
            self.assertIn(labels[-1], ("Y1", "W1"))  # 値なしの行が末尾（Y1 と、+1年なしで終了の W1）
            self.assertEqual(set(labels[-2:]), {"Y1", "W1"})
        page.evaluate("[...document.querySelectorAll('#tb tr')].find(r=>r.querySelector('td.c1').textContent==='Y1').querySelector('td.c1').click()")
        info = page.evaluate("""()=>{const s=[...document.querySelectorAll('#panel .psec')].find(x=>x.querySelector('h3').textContent==='募集回');
          return {cards:s.querySelectorAll(':scope>.win').length,empty:s.querySelector('.empty-win')&&s.querySelector('.empty-win').textContent,
                  summary:s.querySelector('details.past-windows>summary').textContent,order:[...s.children].map(c=>c.className.split(' ')[0])}}""")
        self.assertEqual(info["cards"], 0)
        self.assertEqual(info["empty"], "受付中・今後の募集回はありません")
        self.assertEqual(info["summary"], "終了した募集回（1件）")
        self.assertEqual(info["order"][-2:], ["na", "past-windows"])  # 空メッセージの下に、終了した回の折りたたみ
        kpi = page.evaluate("[...document.querySelectorAll('#panel .kpi-card')].map(c=>[c.querySelector('.l').textContent,c.querySelector('.v').textContent])")
        self.assertIn(["最初の締切", "—"], kpi)

    def test_windows_without_a_deadline_date_are_kept(self):
        page = self.open()
        self.toggle(page)
        self.assertEqual(self.cells(page, "最初の締切")["Z1"], "後日案内")  # 締切が後日案内の回は消さない
        self.assertEqual(self.cells(page, "最初の募集開始")["Z1"], "27/5/1")
        page.evaluate("[...document.querySelectorAll('#tb tr')].find(r=>r.querySelector('td.c1').textContent==='Z1').querySelector('td.c1').click()")
        self.assertEqual(page.evaluate("document.querySelectorAll('#panel details.past-windows').length"), 0)

    def test_shift_by_a_year_decides_previous_year_rounds_by_the_shifted_end(self):
        page = self.open()
        self.toggle(page)
        self.assertEqual(self.cells(page, "最初の締切")["W1"], "—")  # 前年度の回: 2026-08-31 は過去
        self.toggle(page, "#shift")  # 日程+1年: 2027-08-31 は未来 → 残る（表示は +1年）
        self.assertEqual(self.cells(page, "最初の締切")["W1"], "27/8/31")
        self.assertEqual(self.cells(page, "最初の募集開始")["W1"], "27/6/1")
        self.assertEqual(page.evaluate("document.querySelector('#exclude-past').getAttribute('aria-pressed')==='true'&&document.querySelector('#shift').checked"), True)
        shifted = page.evaluate("(()=>{const r=[...document.querySelectorAll('#tb tr')].find(r=>r.querySelector('td.c1').textContent==='W1');return !!r.querySelector(`td[data-col='${%d}'] .sh`)})()" % self.col(page, "最初の締切"))
        self.assertTrue(shifted)  # ずらした日付（斜体）
        page.evaluate("[...document.querySelectorAll('#tb tr')].find(r=>r.querySelector('td.c1').textContent==='W1').querySelector('td.c1').click()")
        self.assertEqual(page.evaluate("document.querySelectorAll('#panel details.past-windows').length"), 0)  # 右パネルも有効な回として表示
        self.toggle(page, "#shift")  # +1年をオフにすると、また過去
        self.assertEqual(self.cells(page, "最初の締切")["W1"], "—")
        self.toggle(page)  # 除外オフなら、+1年なしでも 26/8/31 が見える
        self.assertEqual(self.cells(page, "最初の締切")["W1"], "26/8/31")

    def test_company_row_aggregates_the_remaining_rounds_and_sorts_by_them(self):
        page = self.open()
        deadline = self.col(page, "最初の締切")
        cell = lambda: page.evaluate("[...document.querySelectorAll('#tb tr')].filter(r=>r.querySelector('td.c1').textContent.startsWith('V1')).map(r=>r.querySelector(`td[data-col='${%d}']`).textContent)[0]" % deadline)
        self.assertEqual(cell(), "27/3/1〜")  # オフ: 2枠のうち早い日＋〜
        self.toggle(page)
        self.assertEqual(cell(), "27/8/1〜")  # V1（全回終了）は —、V2 の日付が会社行の日程になる
        page.click(f"th.c{deadline} .lb")
        labels = page.eval_on_selector_all("#tb tr", "rs=>rs.map(r=>r.querySelector('td.c1').textContent)")
        self.assertEqual(labels[0], "X1")  # 27/7/1 が最も早い。会社行の V（27/8/1）はその次
        self.assertEqual(labels[1].startswith("V1"), True)

    def test_state_is_saved_and_restored(self):
        page = self.open()
        self.assertIsNone(page.evaluate("JSON.parse(localStorage.getItem('viewerDisplay')||'{}').excludePast ?? null"))
        self.toggle(page)
        self.assertEqual(page.evaluate("JSON.parse(localStorage.getItem('viewerDisplay')).excludePast"), True)
        page.reload()
        page.wait_for_selector("#tb tr")
        self.assertEqual(page.get_attribute("#exclude-past", "aria-pressed"), "true")  # 見出しのトグルも復元
        self.assertEqual(self.cells(page, "最初の締切")["X1"], "27/7/1")  # 復元されて、反映済み
        self.assertEqual(page.evaluate("JSON.parse(localStorage.getItem('viewerDisplay')).previous"), True)  # ほかの設定は残る
        self.toggle(page)
        self.assertEqual(page.evaluate("JSON.parse(localStorage.getItem('viewerDisplay')).excludePast"), False)
        page.reload()
        page.wait_for_selector("#tb tr")
        self.assertEqual(page.get_attribute("#exclude-past", "aria-pressed"), "false")

    def test_popover_marks_closed_records_and_highlights_the_displayed_one(self):
        page = self.open()
        self.toggle(page)
        deadline = self.col(page, "最初の締切")
        page.click(f"#tb tr:nth-child(1) td[data-col='{deadline}']")
        page.wait_for_selector("#pop:not([hidden])")
        info = page.evaluate("""()=>{const pop=document.getElementById('pop');return {shown:pop.querySelector('.displayed').textContent,
          rows:[...pop.querySelectorAll('.record-table tbody tr')].map(r=>[r.className,r.querySelector('td').textContent.replace(/\\s+/g,' ').trim()])}}""")
        self.assertIn("27/7/1", info["shown"])
        classes = [r[0] for r in info["rows"]]
        self.assertEqual(sorted(classes), ["chosen", "past"])  # 表に出ている 2次の記録が採用、終了した 1次は「終了」
        self.assertTrue(any("終了（締切済み）" in r[1] and r[0] == "past" for r in info["rows"]))
        self.assertTrue(any("27/7/1" in r[1] and r[0] == "chosen" for r in info["rows"]))
        page.keyboard.press("Escape")
        # 全回が終了した行: 表示中は「—（すべて締切済み）」。記録はすべて「終了」
        y = page.evaluate("[...document.querySelectorAll('#tb tr')].findIndex(r=>r.querySelector('td.c1').textContent==='Y1')+1")
        page.evaluate("[...document.querySelectorAll('#tb tr')][%d].querySelector(`td[data-col='${%d}']`).click()" % (y - 1, deadline))
        page.wait_for_selector("#pop:not([hidden])")
        info = page.evaluate("""()=>{const pop=document.getElementById('pop');return {shown:pop.querySelector('.displayed').textContent,classes:[...pop.querySelectorAll('.record-table tbody tr')].map(r=>r.className)}}""")
        self.assertIn("—（すべて締切済み）", info["shown"])
        self.assertEqual(info["classes"], ["past"])
        # オフに戻せば、従来どおり（終了の印なし）
        page.keyboard.press("Escape")
        self.toggle(page)
        page.evaluate("[...document.querySelectorAll('#tb tr')][%d].querySelector(`td[data-col='${%d}']`).click()" % (y - 1, deadline))
        page.wait_for_selector("#pop:not([hidden])")
        self.assertEqual(page.evaluate("[...document.querySelectorAll('#pop .record-table tbody tr')].map(r=>r.className)"), ["chosen"])

    def test_mobile_bottom_sheet_has_the_toggle_and_help_explains_the_new_place(self):
        page = self.open(width=390)
        page.click("#filter-toggle")
        self.assertIsNone(page.query_selector("#exclude-past-wrap"))  # 絞込・表示の引き出しには入れない
        page.click("#filter-toggle")
        y = page.evaluate("document.querySelector('#tb tr:nth-child(1)').getBoundingClientRect().top+10")
        page.mouse.click(250, y)  # 行のタップでボトムシート
        page.wait_for_timeout(400)
        self.assertTrue(page.is_visible("#panel .panel-exclude-past"))
        page.click("#panel .panel-exclude-past")  # シートの中から切り替えられる
        self.assertEqual(page.get_attribute("#panel .panel-exclude-past", "aria-pressed"), "true")
        self.assertEqual(page.get_attribute("#exclude-past", "aria-pressed"), "true")
        self.assertEqual(page.evaluate("document.querySelectorAll('#panel details.past-windows').length"), 1)
        page.evaluate("document.getElementById('help-btn').click()")
        text = page.inner_text("#help-modal")
        self.assertIn("「日程」見出し（と右パネル「募集回」の見出し）の「締切済除外」", text)
        self.assertIn("幅のある日付は終端日で判定", text)
        self.assertNotIn("ツールバーの「締切済みを除外」", text)

    def test_without_the_test_hook_the_browser_local_date_is_used(self):
        page = self.open(today=None)
        today = page.evaluate("(()=>{const d=new Date(),p=n=>String(n).padStart(2,'0');return d.getFullYear()+'-'+p(d.getMonth()+1)+'-'+p(d.getDate())})()")
        self.assertRegex(today, r"^\d{4}-\d{2}-\d{2}$")
        self.toggle(page)  # 実行日（2027-06-15 より後）では、この日程はすべて終了
        self.assertEqual(page.evaluate("document.querySelectorAll('#tb tr').length"), 5)
        if today > "2028-12-31":
            self.assertEqual(self.cells(page, "最初の締切")["X1"], "—")


if __name__ == "__main__":
    unittest.main()
