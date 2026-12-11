# -*- coding: utf-8 -*-
"""ev-battery-code：动力电池 24 位编码（GB/T 34014-2017 及第1号修改单）解码与批量核对。

只用 Python 3.8+ 标准库。用法见 README.md 或 `python ev_battery_code.py -h`。
"""
import argparse
import csv
import datetime as dt
import io
import json
import re
import sys

__version__ = "0.1.0"

# ---- 国标表格 -------------------------------------------------------------
# 表4 年份代码：30 年一循环，2011=1 … 2019=9，2020=A …，不用 0 I O Q U Z
YEAR_CHARS = "123456789ABCDEFGHJKLMNPRSTVWXY"
YEAR_BASE = 2011
# 月份：十六进制 1～9、A=10、B=11、C=12
MONTH_CHARS = "123456789ABC"
# 表5 日期代码：1～9、10=A … 30=Y、31=0
DAY_CHARS = "123456789ABCDEFGHJKLMNPRSTVWXY0"

PRODUCT_TYPES = {"P": "电池包", "M": "模块", "C": "单体"}

# 表3 电池类型代码；H、J 由第1号修改单（XG1-2026，2026-08-01 实施）新增
BATTERY_TYPES = {
    "A": "镍氢电池",
    "B": "磷酸铁锂电池",
    "C": "锰酸锂电池",
    "D": "钴酸锂电池",
    "E": "三元材料电池",
    "F": "超级电容器",
    "G": "钛酸锂电池",
    "H": "磷酸锰铁锂电池（第1号修改单新增）",
    "J": "钠离子电池（第1号修改单新增）",
    "Z": "其他",
}
AMEND_TYPES = {"H", "J"}
AMEND_DATE = dt.date(2026, 8, 1)       # GB/T 34014-2017/XG1-2026 实施日
STD_DATE = dt.date(2018, 2, 1)         # GB/T 34014-2017 实施日
CONFUSING = set("OIQSZ")               # 4.3.5 不建议用在追溯信息代码里的字母

# VIN 第 10 位车型年份（GB 16735 / ISO 3779），2010=A，2031=1，与电池码年份表不同
VIN_YEAR_CHARS = "ABCDEFGHJKLMNPRSTVWXY123456789"
VIN_YEAR_BASE = 2010
VIN_TRANS = {**{str(i): i for i in range(10)},
             **dict(zip("ABCDEFGH", range(1, 9))),
             **dict(zip("JKLMN", range(1, 6))), "P": 7, "R": 9,
             **dict(zip("STUVWXYZ", range(2, 10)))}
VIN_WEIGHTS = [8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2]

TOKEN_RE = re.compile(r"[0-9A-Z]{24}")


# ---- 基础函数 -------------------------------------------------------------
def normalize(text):
    """去掉空格、横线、换行，转大写。扫码枪/二维码里常见的分隔符一并去掉。"""
    return re.sub(r"[\s\-_/.:：，,]", "", str(text or "")).upper()


def extract_codes(text):
    """从二维码内容或一段文字里找出 24 位编码（二维码里有时还带别的字段）。"""
    raw = str(text or "").upper()
    found = TOKEN_RE.findall(re.sub(r"[\s\-]", "", raw))
    if found:
        return found
    n = normalize(text)
    return [n] if n else []


def year_candidates(ch):
    if ch not in YEAR_CHARS:
        return []
    i = YEAR_CHARS.index(ch)
    return [YEAR_BASE + i + 30 * k for k in range(0, 3)]


def pick_year(cands, ref):
    """30 年一循环：取不晚于参考日期次年的最近一个。"""
    ok = [y for y in cands if y <= ref.year + 1]
    return max(ok) if ok else min(cands)


def decode_date(s, ref=None):
    """解 3 位生产日期代码，返回 (date 或 None, 问题列表)。"""
    ref = ref or dt.date.today()
    probs = []
    if len(s) != 3:
        return None, ["生产日期代码应为 3 位"]
    y, m, d = s
    yc = year_candidates(y)
    if not yc:
        probs.append("年份位“%s”不在表4里（年份不用 0、I、O、Q、U、Z）" % y)
    if m not in MONTH_CHARS:
        probs.append("月份位“%s”无效（只能是 1～9、A、B、C）" % m)
    if d not in DAY_CHARS:
        probs.append("日期位“%s”不在表5里（31 日写 0，不用 I、O、Q、U、Z）" % d)
    if probs:
        return None, probs
    year = pick_year(yc, ref)
    month = MONTH_CHARS.index(m) + 1
    day = DAY_CHARS.index(d) + 1
    try:
        return dt.date(year, month, day), []
    except ValueError:
        return None, ["%d 年 %d 月没有 %d 日" % (year, month, day)]


def encode_date(day):
    """日期 → 3 位代码（反查用）。"""
    i = (day.year - YEAR_BASE) % 30
    return YEAR_CHARS[i] + MONTH_CHARS[day.month - 1] + DAY_CHARS[day.day - 1]


def parse_date(text):
    text = str(text or "").strip()
    if not text:
        return None
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%Y%m%d", "%Y-%m", "%Y/%m", "%Y年%m月%d日", "%Y年%m月"):
        try:
            return dt.datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    raise ValueError("看不懂的日期：%s（请写成 2024-07-23）" % text)


# ---- 解码 -----------------------------------------------------------------
def decode(code, ref=None, cascade=False):
    """解一个编码。返回 dict：fields、date、level（ok/warn/error）、msgs。

    24 位 = 厂商 3 + 产品类型 1 + 电池类型 1 + 规格 2 + 追溯信息 7 + 生产日期 3 + 序列号 7；
    梯级利用产品重新编码时没有追溯信息代码，共 17 位（cascade=True 或长度正好 17 时按此解）。
    """
    ref = ref or dt.date.today()
    raw = str(code or "")
    c = normalize(raw)
    msgs = []
    res = {"input": raw.strip(), "code": c, "length": len(c), "fields": {}, "date": None,
           "kind": "", "msgs": msgs}

    def add(level, text):
        msgs.append((level, text))

    if raw.strip() and raw.strip().upper() != raw.strip():
        add("info", "输入有小写字母，已按大写处理（国标只用大写字母和数字）")
    bad = sorted(set(ch for ch in c if not ch.isdigit() and not ("A" <= ch <= "Z")))
    if bad:
        add("error", "含国标不允许的字符：%s" % " ".join(bad))
    if len(c) == 24 and not cascade:
        kind, parts = "新品 24 位", [("maker", 3), ("ptype", 1), ("btype", 1), ("spec", 2),
                                     ("trace", 7), ("date", 3), ("serial", 7)]
    elif len(c) == 17 or (cascade and len(c) == 17):
        kind, parts = "梯级利用 17 位（无追溯信息代码）", [("maker", 3), ("ptype", 1), ("btype", 1),
                                                    ("spec", 2), ("date", 3), ("serial", 7)]
    elif len(c) == 14:
        res["kind"] = "只有第一部分（设计信息 X1～X14）"
        add("warn", "只读到前 14 位（设计信息），生产日期和序列号在第二部分，两部分分开印刷时请拼起来再查（join 命令）")
        kind, parts = res["kind"], [("maker", 3), ("ptype", 1), ("btype", 1), ("spec", 2), ("trace", 7)]
    elif len(c) == 10:
        res["kind"] = "只有第二部分（生产信息 X15～X24）"
        kind, parts = res["kind"], [("date", 3), ("serial", 7)]
    else:
        add("error", "长度 %d 位：国标编码是 24 位（梯级利用重编码 17 位），请检查是否少扫/多扫，"
                     "或两部分分开印刷没拼上" % len(c))
        res["level"] = "error"
        return res
    res["kind"] = kind
    pos = 0
    f = res["fields"]
    for name, n in parts:
        f[name] = c[pos:pos + n]
        pos += n

    if "ptype" in f:
        if f["ptype"] in PRODUCT_TYPES:
            f["ptype_name"] = PRODUCT_TYPES[f["ptype"]]
        else:
            add("error", "第 4 位产品类型“%s”无效（P 电池包、M 模块、C 单体）" % f["ptype"])
    if "btype" in f:
        if f["btype"] in BATTERY_TYPES:
            f["btype_name"] = BATTERY_TYPES[f["btype"]]
        else:
            add("error", "第 5 位电池类型“%s”不在表3里（A～G、H、J、Z）" % f["btype"])
    if "trace" in f:
        conf = sorted(set(f["trace"]) & CONFUSING)
        if conf:
            add("info", "追溯信息代码里有 %s，国标 4.3.5 不建议用（容易和数字混淆），抄录时注意核对" % "、".join(conf))
    if "date" in f:
        d, probs = decode_date(f["date"], ref)
        for p in probs:
            add("error", p)
        if d:
            res["date"] = d
            if d > ref:
                add("error", "生产日期 %s 晚于今天/参考日 %s：编码抄错，或年份位读错" % (d, ref))
            elif d < STD_DATE:
                add("warn", "生产日期 %s 早于 GB/T 34014-2017 实施日 2018-02-01，GB/T 34014 是推荐性国标，更早的电池不一定按它编码，按国标解出的日期不一定可信" % d)
    if f.get("btype") in AMEND_TYPES:
        if res["date"] and res["date"] < AMEND_DATE:
            add("info", "电池类型 %s 是第1号修改单（2026-08-01 实施）新增的，生产日期在此之前，"
                        "说明厂家提前按修改单编码；2017 版里这类电池写 Z（其他）" % f["btype"])
    if f.get("btype") == "Z":
        add("info", "Z=其他：2026-08-01 修改单实施前，磷酸锰铁锂、钠离子电池都归 Z")
    if "serial" in f:
        if not f["serial"].isdigit():
            if res["date"] and res["date"] < AMEND_DATE:
                add("warn", "序列号含字母：2017 版要求 7 位数字，修改单（2026-08-01 起）才允许字母；"
                            "这块电池生产于 %s，请核对是否抄错（比如 0 抄成 O）" % res["date"])
            else:
                add("info", "序列号含字母：第1号修改单（2026-08-01 起）允许，旧版解码器会误报")
    if "maker" in f and f["maker"] in ("000",):
        add("warn", "厂商代码 000 像占位符，请核对")
    levels = [lv for lv, _ in msgs]
    res["level"] = "error" if "error" in levels else ("warn" if "warn" in levels else "ok")
    return res


def join_parts(part1, part2):
    a, b = normalize(part1), normalize(part2)
    if len(a) == 10 and len(b) == 14:
        a, b = b, a
    return a + b


# ---- VIN -------------------------------------------------------------------
def vin_check(vin, ref=None):
    """VIN 校验位（第 9 位）和第 10 位车型年份。返回 dict。"""
    ref = ref or dt.date.today()
    v = normalize(vin)
    out = {"vin": v, "ok": True, "msgs": [], "model_year": None}
    if len(v) != 17:
        out["ok"] = False
        out["msgs"].append("VIN 应为 17 位，现在 %d 位" % len(v))
        return out
    bad = sorted(set(ch for ch in v if ch in "IOQ" or ch not in VIN_TRANS))
    if bad:
        out["ok"] = False
        out["msgs"].append("VIN 不允许出现：%s" % " ".join(bad))
        return out
    total = sum(VIN_TRANS[ch] * w for ch, w in zip(v, VIN_WEIGHTS))
    r = total % 11
    expect = "X" if r == 10 else str(r)
    out["check_expect"] = expect
    if v[8] != expect:
        out["ok"] = False
        out["msgs"].append("第 9 位校验位应为 %s，实际 %s：VIN 抄错一位" % (expect, v[8]))
    ych = v[9]
    if ych in VIN_YEAR_CHARS:
        i = VIN_YEAR_CHARS.index(ych)
        cands = [VIN_YEAR_BASE + i + 30 * k for k in range(-1, 2)]
        ok = [y for y in cands if y <= ref.year + 1]
        out["model_year"] = max(ok) if ok else min(cands)
        out["msgs"].append("第 10 位“%s”= %d 车型年份（是车型年，不是生产日期；VIN 年份表 E=2014，电池码年份表 E=2024，别混用）"
                           % (ych, out["model_year"]))
    else:
        out["msgs"].append("第 10 位“%s”不是年份代码" % ych)
    return out


# ---- 比对与批量 -------------------------------------------------------------
def compare_vehicle(res, vehicle_date=None, model_year=None, gap_days=90):
    """电池生产日期 vs 整车日期，返回追加的提示。"""
    out = []
    d = res.get("date")
    if not d:
        return out
    if vehicle_date:
        diff = (vehicle_date - d).days
        if diff < 0:
            out.append(("warn", "电池生产日期 %s 晚于整车日期 %s（晚 %d 天）：常见原因是换过电池，或整车日期填错" % (d, vehicle_date, -diff)))
        elif diff > gap_days:
            out.append(("warn", "电池比整车早 %d 天（阈值 %d 天）：可能是库存电池、换过电池或事故修复，建议查维保记录" % (diff, gap_days)))
        else:
            out.append(("info", "电池比整车早 %d 天，在常见范围内" % diff))
    elif model_year:
        if d.year > model_year + 1:
            out.append(("warn", "电池 %d 年生产，VIN 车型年份 %d：电池明显比车新，大概率换过电池" % (d.year, model_year)))
        elif d.year < model_year - 1:
            out.append(("warn", "电池 %d 年生产，VIN 车型年份 %d：电池比车型年早 2 年以上，可能是库存或换过旧电池" % (d.year, model_year)))
        else:
            out.append(("info", "电池 %d 年生产，和 VIN 车型年份 %d 对得上（车型年可能比实际生产晚一年）" % (d.year, model_year)))
    return out


FIELD_ALIASES = {
    "code": ["code", "编码", "电池编码", "动力电池编码", "电池码", "二维码"],
    "vehicle_date": ["vehicle_date", "整车日期", "车辆生产日期", "出厂日期", "整车出厂日期", "初登日期"],
    "vin": ["vin", "VIN", "车架号", "车辆识别代号"],
    "part2": ["part2", "第二部分", "生产信息"],
    "direction": ["direction", "出入库", "方向"],
}


def _col(header, key):
    for name in FIELD_ALIASES[key]:
        for h in header:
            if h and h.strip().lstrip("﻿") == name:
                return h
    return None


def check_rows(rows, header, ref=None, gap_days=90):
    ref = ref or dt.date.today()
    cc = _col(header, "code")
    if not cc:
        raise ValueError("CSV 里找不到编码列（列名写 编码/电池编码/code 之一）")
    vc, vinc, p2c = _col(header, "vehicle_date"), _col(header, "vin"), _col(header, "part2")
    seen = {}
    report = []
    for i, row in enumerate(rows, start=2):
        code = row.get(cc, "")
        if p2c and row.get(p2c):
            code = join_parts(code, row.get(p2c))
        res = decode(code, ref)
        extra = []
        vd = None
        if vc and (row.get(vc) or "").strip():
            try:
                vd = parse_date(row[vc])
            except ValueError as e:
                extra.append(("warn", str(e)))
        my = None
        if vinc and (row.get(vinc) or "").strip():
            vr = vin_check(row[vinc], ref)
            my = vr["model_year"]
            if not vr["ok"]:
                extra.append(("warn", "VIN：" + "；".join(m for m in vr["msgs"] if "车型年份" not in m)))
        extra += compare_vehicle(res, vd, my, gap_days)
        if res["code"]:
            if res["code"] in seen:
                extra.append(("error", "和第 %d 行编码重复：编码应唯一（73号令第十条），出入库报送前要查清" % seen[res["code"]]))
            else:
                seen[res["code"]] = i
        msgs = res["msgs"] + extra
        levels = [lv for lv, _ in msgs]
        level = "error" if "error" in levels else ("warn" if "warn" in levels else "ok")
        report.append({"row": i, "code": res["code"], "level": level,
                       "type": res["fields"].get("ptype_name", ""),
                       "battery": res["fields"].get("btype_name", ""),
                       "date": res["date"].isoformat() if res["date"] else "",
                       "msgs": msgs})
    return report


LEVEL_CN = {"ok": "通过", "warn": "要核对", "error": "有错", "info": "说明"}


def fmt_decode(res):
    lines = ["编码：%s（%d 位，%s）" % (res["code"], res["length"], res.get("kind") or "无法识别")]
    f = res["fields"]
    names = [("maker", "厂商代码 X1-X3"), ("ptype", "产品类型 X4"), ("btype", "电池类型 X5"),
             ("spec", "规格代码 X6-X7"), ("trace", "追溯信息 X8-X14"), ("date", "生产日期 X15-X17"),
             ("serial", "序列号 X18-X24")]
    for k, label in names:
        if k in f:
            extra = ""
            if k == "ptype":
                extra = f.get("ptype_name", "?")
            elif k == "btype":
                extra = f.get("btype_name", "?")
            elif k == "date" and res["date"]:
                extra = res["date"].strftime("%Y-%m-%d")
                y, m, d = f["date"]
                extra += "（%s=%d 年，%s=%d 月，%s=%d 日）" % (y, res["date"].year, m, res["date"].month, d, res["date"].day)
            elif k == "maker":
                extra = "由主管部门统一分配，本工具不猜厂家名"
            elif k == "spec":
                extra = "企业自定、备案；修改单后 X8/X8X9 也可当规格代码"
            lines.append("  %-16s %s  %s" % (label, f[k], extra))
    lines.append("结论：%s" % LEVEL_CN[res["level"]])
    for lv, m in res["msgs"]:
        lines.append("  [%s] %s" % (LEVEL_CN[lv], m))
    return "\n".join(lines)


def write_report_csv(report, path):
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["行号", "编码", "结论", "产品类型", "电池类型", "生产日期", "说明"])
        for r in report:
            w.writerow([r["row"], r["code"], LEVEL_CN[r["level"]], r["type"], r["battery"], r["date"],
                        "；".join("[%s]%s" % (LEVEL_CN[lv], m) for lv, m in r["msgs"])])


def table_text():
    out = ["表4 年份代码（30 年一循环；和 VIN 第 10 位年份表不同）："]
    row = []
    for i, ch in enumerate(YEAR_CHARS):
        row.append("%d=%s" % (YEAR_BASE + i, ch))
    for k in range(0, 30, 10):
        out.append("  " + "  ".join(row[k:k + 10]))
    out.append("月份：1～9 月=1～9，10 月=A，11 月=B，12 月=C")
    out.append("表5 日期代码：" + "  ".join("%d=%s" % (i + 1, ch) for i, ch in enumerate(DAY_CHARS) if i >= 9))
    out.append("  （1～9 日就是 1～9；31 日是 0，不是 V）")
    out.append("表3 电池类型：" + "  ".join("%s=%s" % kv for kv in BATTERY_TYPES.items()))
    out.append("产品类型：P=电池包  M=模块  C=单体")
    out.append("VIN 第 10 位车型年份（对照用）：" + "  ".join(
        "%d=%s" % (VIN_YEAR_BASE + i, ch) for i, ch in enumerate(VIN_YEAR_CHARS) if VIN_YEAR_BASE + i >= 2016))
    return "\n".join(out)


# ---- 命令行 -----------------------------------------------------------------
def main(argv=None, out=None):
    out = out or sys.stdout
    p = argparse.ArgumentParser(prog="ev_battery_code",
                                description="动力电池 24 位编码（GB/T 34014-2017 及第1号修改单）解码与批量核对")
    p.add_argument("--ref-date", help="参考日期（默认今天），用于判断“日期在未来”和 30 年循环取哪一轮")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd")
    a = sub.add_parser("decode", help="解一个或多个编码（也可以贴二维码扫出来的整段文字）")
    a.add_argument("codes", nargs="+")
    a.add_argument("--vehicle-date", help="整车生产/出厂日期，用来比对电池是不是原装")
    a.add_argument("--vin", help="车架号 VIN，用第 10 位车型年份粗比对")
    a.add_argument("--gap-days", type=int, default=90)
    a.add_argument("--json", action="store_true")
    j = sub.add_parser("join", help="两部分分开印刷时拼成 24 位再解")
    j.add_argument("part1")
    j.add_argument("part2")
    c = sub.add_parser("check", help="批量核对 CSV（出入库台账、收车清单）")
    c.add_argument("csv")
    c.add_argument("--out", help="把结果写成 CSV")
    c.add_argument("--gap-days", type=int, default=90)
    v = sub.add_parser("vin", help="查 VIN 校验位和车型年份")
    v.add_argument("vin")
    e = sub.add_parser("encode-date", help="把日期换成 3 位生产日期代码（反查）")
    e.add_argument("date")
    sub.add_parser("table", help="打印年份/月份/日期/电池类型代码表")
    args = p.parse_args(argv)
    try:
        ref = parse_date(args.ref_date) if args.ref_date else dt.date.today()
    except ValueError as ex:
        print(str(ex), file=out)
        return 2
    if args.cmd == "table":
        print(table_text(), file=out)
        return 0
    if args.cmd == "encode-date":
        try:
            d = parse_date(args.date)
        except ValueError as ex:
            print(str(ex), file=out)
            return 2
        print("%s → %s" % (d, encode_date(d)), file=out)
        return 0
    if args.cmd == "vin":
        r = vin_check(args.vin, ref)
        print("VIN %s：%s" % (r["vin"], "校验通过" if r["ok"] else "有问题"), file=out)
        for m in r["msgs"]:
            print("  " + m, file=out)
        return 0 if r["ok"] else 1
    if args.cmd == "join":
        r = decode(join_parts(args.part1, args.part2), ref)
        print(fmt_decode(r), file=out)
        return 1 if r["level"] == "error" else 0
    if args.cmd == "decode":
        rc = 0
        vd = None
        if args.vehicle_date:
            try:
                vd = parse_date(args.vehicle_date)
            except ValueError as ex:
                print(str(ex), file=out)
                return 2
        my = vin_check(args.vin, ref)["model_year"] if args.vin else None
        results = []
        for text in args.codes:
            for code in extract_codes(text):
                r = decode(code, ref)
                r["msgs"] = r["msgs"] + compare_vehicle(r, vd, my, args.gap_days)
                levels = [lv for lv, _ in r["msgs"]]
                r["level"] = "error" if "error" in levels else ("warn" if "warn" in levels else "ok")
                results.append(r)
                if r["level"] == "error":
                    rc = 1
        if args.json:
            print(json.dumps([{**r, "date": r["date"].isoformat() if r["date"] else None} for r in results],
                             ensure_ascii=False, indent=1), file=out)
        else:
            print("\n\n".join(fmt_decode(r) for r in results), file=out)
        return rc
    if args.cmd == "check":
        with open(args.csv, encoding="utf-8-sig", newline="") as fh:
            rd = csv.DictReader(fh)
            rows = list(rd)
            header = rd.fieldnames or []
        try:
            report = check_rows(rows, header, ref, args.gap_days)
        except ValueError as ex:
            print(str(ex), file=out)
            return 2
        cnt = {k: 0 for k in LEVEL_CN}
        for r in report:
            cnt[r["level"]] += 1
            if r["level"] != "ok":
                print("第 %d 行 %s [%s] %s" % (r["row"], r["code"], LEVEL_CN[r["level"]],
                                             "；".join(m for lv, m in r["msgs"] if lv != "info")), file=out)
        print("共 %d 条：通过 %d，要核对 %d，有错 %d" % (len(report), cnt["ok"], cnt["warn"], cnt["error"]), file=out)
        if args.out:
            write_report_csv(report, args.out)
            print("结果已写入 %s" % args.out, file=out)
        return 1 if cnt["error"] else 0
    p.print_help(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
