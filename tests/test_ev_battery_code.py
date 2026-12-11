# -*- coding: utf-8 -*-
import csv
import datetime as dt
import io
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import ev_battery_code as E  # noqa: E402

REF = dt.date(2026, 12, 11)


def run(argv):
    buf = io.StringIO()
    rc = E.main(["--ref-date", "2026-12-11"] + argv, out=buf)
    return rc, buf.getvalue()


def code(date3, btype="E", serial="0000032", ptype="P"):
    return "0BN" + ptype + btype + "33" + "0001122" + date3 + serial


class TablesTest(unittest.TestCase):
    def test_year_table_matches_standard(self):
        # 表4 原文能看到的格子：2011=1、2020=A、2024=E、2030=L、2033=P、2034=R、2040=Y
        for year, ch in [(2011, "1"), (2019, "9"), (2020, "A"), (2021, "B"), (2022, "C"), (2023, "D"),
                         (2024, "E"), (2030, "L"), (2031, "M"), (2032, "N"), (2033, "P"), (2034, "R"), (2040, "Y")]:
            self.assertEqual(E.YEAR_CHARS[year - 2011], ch, year)
        self.assertEqual(len(E.YEAR_CHARS), 30)
        self.assertFalse(set(E.YEAR_CHARS) & set("0IOQUZ"))

    def test_day_table(self):
        self.assertEqual(len(E.DAY_CHARS), 31)
        self.assertEqual(E.DAY_CHARS[23 - 1], "P")
        self.assertEqual(E.DAY_CHARS[24 - 1], "R")
        self.assertEqual(E.DAY_CHARS[30 - 1], "Y")
        self.assertEqual(E.DAY_CHARS[31 - 1], "0")

    def test_standard_example_880(self):
        d, probs = E.decode_date("880", REF)
        self.assertEqual(d, dt.date(2018, 8, 31))
        self.assertEqual(probs, [])
        self.assertEqual(E.encode_date(dt.date(2018, 8, 31)), "880")

    def test_roundtrip_every_day(self):
        day = dt.date(2018, 2, 1)
        while day <= REF:
            self.assertEqual(E.decode_date(E.encode_date(day), REF)[0], day)
            day += dt.timedelta(days=1)


class DecodeTest(unittest.TestCase):
    def test_e_is_2024(self):
        r = E.decode("0BNPE330001122E7P0000032", REF)
        self.assertEqual(r["date"], dt.date(2024, 7, 23))
        self.assertEqual(r["fields"]["ptype_name"], "电池包")
        self.assertEqual(r["fields"]["btype_name"], "三元材料电池")
        self.assertEqual(r["level"], "ok")

    def test_forum_code_is_july_31(self):
        r = E.decode("07HCBC1P22G06AC700002596", REF)
        self.assertEqual(r["date"], dt.date(2022, 7, 31))
        self.assertEqual(r["fields"]["ptype"], "C")

    def test_lowercase_spaces_dashes(self):
        r = E.decode("0bnpe33-0001122 e7p 0000032", REF)
        self.assertEqual(r["date"], dt.date(2024, 7, 23))

    def test_letter_o_in_day(self):
        r = E.decode(code("D2O"), REF)
        self.assertEqual(r["level"], "error")
        self.assertIsNone(r["date"])

    def test_bad_month(self):
        r = E.decode(code("ED1"), REF)
        self.assertEqual(r["level"], "error")

    def test_feb_29(self):
        self.assertEqual(E.decode(code("E2X"), REF)["date"], dt.date(2024, 2, 29))
        self.assertEqual(E.decode(code("F2X"), REF)["level"], "error")

    def test_future_date(self):
        r = E.decode(code("HC1"), REF)  # H=2027
        # 30 年循环取不晚于参考年次年的一轮，2027 仍在范围内但晚于参考日
        self.assertEqual(r["date"], dt.date(2027, 12, 1))
        self.assertEqual(r["level"], "error")

    def test_old_battery_warn(self):
        r = E.decode(code("611"), REF)
        self.assertEqual(r["date"], dt.date(2016, 1, 1))
        self.assertEqual(r["level"], "warn")

    def test_bad_type_codes(self):
        self.assertEqual(E.decode(code("E7P", ptype="X"), REF)["level"], "error")
        self.assertEqual(E.decode(code("E7P", btype="K"), REF)["level"], "error")

    def test_amendment_sodium_and_alnum_serial(self):
        r = E.decode(code("G8K", btype="J", serial="00A0071"), REF)
        self.assertEqual(r["fields"]["btype_name"], "钠离子电池（第1号修改单新增）")
        self.assertEqual(r["level"], "ok")
        r = E.decode(code("E8K", btype="H"), REF)
        self.assertEqual(r["level"], "ok")
        self.assertTrue(any("提前" in m for _, m in r["msgs"]))

    def test_alnum_serial_before_amendment_warns(self):
        r = E.decode(code("E7P", serial="00O0071"), REF)
        self.assertEqual(r["level"], "warn")

    def test_confusing_trace_letters_info_only(self):
        r = E.decode("0BNPE33OOS1122E7P0000032", REF)
        self.assertEqual(r["level"], "ok")
        self.assertTrue(any("4.3.5" in m for _, m in r["msgs"]))

    def test_wrong_length(self):
        self.assertEqual(E.decode("0BNPE3300011220000032", REF)["level"], "error")

    def test_cascade_17(self):
        r = E.decode("0BNPB33E7P0000032", REF)
        self.assertIn("梯级利用", r["kind"])
        self.assertEqual(r["date"], dt.date(2024, 7, 23))

    def test_parts(self):
        self.assertEqual(E.join_parts("E7P0000032", "0BNPE330001122"), "0BNPE330001122E7P0000032")
        self.assertIn("第一部分", E.decode("0BNPE330001122", REF)["kind"])
        self.assertEqual(E.decode("E7P0000032", REF)["date"], dt.date(2024, 7, 23))

    def test_extract_from_qr_text(self):
        got = E.extract_codes("SN:0BNPE330001122E7P0000032;V=3.2")
        self.assertEqual(got, ["0BNPE330001122E7P0000032"])


class VinTest(unittest.TestCase):
    def test_known_check_digit(self):
        r = E.vin_check("1M8GDM9AXKP042788", REF)
        self.assertTrue(r["ok"])
        self.assertEqual(r["model_year"], 2019)

    def test_bad_check_digit(self):
        self.assertFalse(E.vin_check("1M8GDM9A1KP042788", REF)["ok"])

    def test_vin_letters(self):
        self.assertFalse(E.vin_check("1M8GDM9AXKPO42788", REF)["ok"])

    def test_vin_year_differs_from_battery_year(self):
        r = E.vin_check("L00EVTES8P0000001", REF)
        self.assertEqual(r["model_year"], 2023)
        # 电池码 E=2024，VIN 的 E=2014
        self.assertEqual(E.VIN_YEAR_CHARS[2014 - 2010], "E")


class CompareTest(unittest.TestCase):
    def test_vehicle_gap(self):
        r = E.decode(code("E7P"), REF)
        self.assertEqual(E.compare_vehicle(r, dt.date(2024, 9, 10))[0][0], "info")
        self.assertEqual(E.compare_vehicle(r, dt.date(2025, 9, 10))[0][0], "warn")
        self.assertEqual(E.compare_vehicle(r, dt.date(2024, 7, 1))[0][0], "warn")

    def test_model_year(self):
        r = E.decode(code("E7P"), REF)
        self.assertEqual(E.compare_vehicle(r, model_year=2025)[0][0], "info")
        self.assertEqual(E.compare_vehicle(r, model_year=2021)[0][0], "warn")
        self.assertEqual(E.compare_vehicle(r, model_year=2027)[0][0], "warn")


class CliTest(unittest.TestCase):
    def test_decode_cli(self):
        rc, out = run(["decode", "0BNPE330001122E7P0000032"])
        self.assertEqual(rc, 0)
        self.assertIn("2024-07-23", out)

    def test_decode_json(self):
        rc, out = run(["decode", "--json", "0BNPE330001122E7P0000032"])
        self.assertIn('"2024-07-23"', out)

    def test_table(self):
        rc, out = run(["table"])
        self.assertIn("2024=E", out)
        self.assertIn("31=0", out)

    def test_encode_date(self):
        rc, out = run(["encode-date", "2024-07-23"])
        self.assertIn("E7P", out)

    def test_check_demo(self):
        tmp = tempfile.mkdtemp()
        outp = os.path.join(tmp, "r.csv")
        rc, out = run(["check", os.path.join(ROOT, "examples", "demo_ledger.csv"), "--out", outp])
        self.assertEqual(rc, 1)
        self.assertIn("共 11 条", out)
        self.assertIn("重复", out)
        with open(outp, encoding="utf-8-sig") as fh:
            rows = list(csv.reader(fh))
        self.assertEqual(len(rows), 12)

    def test_check_missing_column(self):
        tmp = tempfile.mkdtemp()
        p = os.path.join(tmp, "x.csv")
        with open(p, "w", encoding="utf-8") as fh:
            fh.write("a,b\n1,2\n")
        rc, out = run(["check", p])
        self.assertEqual(rc, 2)


if __name__ == "__main__":
    unittest.main()
