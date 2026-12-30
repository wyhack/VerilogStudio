"""Portable offline regression evidence with CI-friendly JUnit and Excel-friendly CSV."""

import csv
import io
import re
import xml.etree.ElementTree as ET
from html import escape
from pathlib import PurePosixPath
from urllib.parse import quote

from .i18n import tr
from .storage import atomic_write
from .suite import SUCCESS, TITLES
from .wave_data import safe_cell


def _clean(text):
    return re.sub("[^\x09\x0a\x0d\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]", "�", str(text))


def _params(row):
    flags = ["+define+" + d for d in row["defines"]] + row["plusargs"]
    return " ".join(flags)


def _links(row):
    for run in row["runs"]:
        for key, caption in (("log", tr("日志")), ("snapshot", tr("清单")), ("wave", tr("波形"))):
            rel = run[key]
            if rel:
                yield rel, run["engine"] + " " + caption
    if row.get("comparison"):
        yield row["comparison"]["path"], tr("逐信号结果")


def junit(report):
    rows = report["cases"]
    skipped = sum(x["status"] not in SUCCESS | {"error", "failed"} for x in rows)
    root = ET.Element(
        "testsuite",
        name=_clean(report["name"]),
        tests=str(len(rows)),
        failures=str(report["counts"].get("failed", 0)),
        errors=str(report["counts"].get("error", 0)),
        skipped=str(skipped),
        time=f"{report['seconds']:.3f}",
        timestamp=report["started"],
    )
    for row in rows:
        status = row["status"]
        case = ET.SubElement(
            root,
            "testcase",
            name=_clean(row["case"]),
            classname=_clean(row["top"] + "." + row["engine"]),
            time=f"{row['seconds']:.3f}",
        )
        props = ET.SubElement(case, "properties")
        for k, v in [
            ("status", status),
            ("args", _params(row)),
            ("seed", row["seed"]),
            ("queue_wait", row["queue_wait"]),
            ("previous", row["previous"]),
        ]:
            if v is not None:
                ET.SubElement(props, "property", name=k, value=_clean(v))
        if status not in SUCCESS:
            kind = {"failed": "failure", "error": "error"}.get(status, "skipped")
            detail = ET.SubElement(case, kind, message=_clean(row["note"][:500]))
            detail.text = _clean(row["note"])
        info = ET.SubElement(case, "system-out")
        info.text = _clean("\n".join([row["note"], *[f"{name}    {link}" for link, name in _links(row)]]))
    ET.indent(root)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def csv_bytes(report):
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(
        [
            tr("用例"),
            tr("测试顶层"),
            tr("仿真器"),
            tr("种子"),
            tr("状态"),
            tr("前次状态"),
            tr("输入摘要一致"),
            tr("耗时秒"),
            tr("排队和采样秒"),
            tr("宏与激励"),
            tr("摘要"),
            tr("自检首错时间_fs"),
            tr("日志"),
            tr("快照"),
            tr("波形"),
            tr("对照结果"),
        ]
    )
    for r in report["cases"]:
        files = r["runs"]
        row = [
            r["case"],
            r["top"],
            r["engine"],
            str(r["seed"]) if r["seed"] is not None else "",
            r["status"],
            r.get("previous", ""),
            str(r.get("same_inputs", "")),
            str(r["seconds"]),
            str(r["queue_wait"]),
            _params(r),
            r["note"],
            " | ".join(str(x["failure_fs"]) for x in files if x["failure_fs"] is not None),
            *[" | ".join(x[k] for x in files if x[k]) for k in ("log", "snapshot", "wave")],
            r.get("comparison", {}).get("path", ""),
        ]
        writer.writerow(safe_cell(_clean(v)) for v in row)
    return buffer.getvalue().encode("utf-8-sig")


def _e(text):
    return escape(_clean(text))


def _tag(state):
    tone = "ok" if state in SUCCESS else "fail" if state in ("error", "failed") else "warn"
    return f'<span class="badge {tone}">{_e(TITLES.get(state, state))}</span>'


def _link(rel, caption):
    path = PurePosixPath(rel)
    if path.is_absolute() or ".." in path.parts or "\\" in rel or ":" in rel or not rel.startswith("runs/"):
        return _e(caption)
    return f'<a href="{quote(rel, safe="/")}">{_e(caption)}</a>'


STYLE = """
:root{color-scheme:light;--fg:#19354a;--dim:#5c7081;--bg:#f4f7fa;--line:#dee6eb;--good:#007664;--bad:#b52e41}
*{box-sizing:border-box}body{margin:0;color:var(--fg);background:var(--bg);font:14px/1.65 "Segoe UI","Microsoft YaHei UI",sans-serif}
header{padding:26px 0 32px;background:#132433;color:#e8f6ff}main,header>div{width:min(1380px,94%);margin:auto}
.brand{color:#7be5c2;font-weight:600;letter-spacing:.06em}h1{font-size:26px;line-height:1.4;overflow-wrap:anywhere;margin:14px 0 9px}
.sub{color:#abc5cf;font-size:13px}main{padding:23px 0 40px}.cards{display:grid;grid-template-columns:repeat(5,1fr);gap:12px}
article,.results{border:1px solid var(--line);background:white;border-radius:10px;overflow:hidden}
article{padding:12px 17px}article div{color:var(--dim);font-size:13px}article b{display:block;font-size:25px}
.good{color:var(--good)}.bad{color:var(--bad)}nav{display:flex;gap:18px;align-items:center;margin:22px 2px 13px;flex-wrap:wrap}
nav b{font-size:17px;margin-right:auto}a{color:#086b95;text-decoration:none}a:hover{text-decoration:underline}
table{width:100%;border-collapse:collapse;table-layout:fixed}th,td{text-align:left;vertical-align:top;padding:12px 13px;overflow-wrap:anywhere}
th{color:var(--dim);background:#e9f0f5;font-weight:500}td{border-top:1px solid var(--line)}tr:hover{background:#f8fbff}
small,.detail{display:block;font-size:12px;color:var(--dim);margin:4px 0}code{font:12.5px/1.55 Consolas,monospace;white-space:pre-wrap}
.badge{display:inline-block;padding:2px 9px;font-size:12px;font-weight:600;white-space:nowrap;border-radius:5px}
.ok{background:#dff5ed;color:var(--good)}.fail{background:#ffeaec;color:var(--bad)}.warn{background:#fff2d8;color:#865614}
td a{font-size:12.5px;display:inline-block;margin:0 12px 4px 0}footer{color:var(--dim);font-size:12px;margin:17px 3px}
@media(max-width:880px){.cards{grid-template-columns:repeat(2,1fr)}thead{display:none}table,tr,td,tbody{display:block;width:100%}
tr{border-bottom:2px solid var(--line);padding:8px 12px}td{border:0;padding:5px}.cards article:first-child{grid-column:span 2}}
@media print{header{background:none;color:black}.sub,.brand{color:#516577}main,header>div{width:100%}tr{break-inside:avoid}}
"""


def html(report):
    counts = report["counts"]
    rows = report["cases"]
    failed = sum(counts.get(k, 0) for k in ("failed", "error"))
    unknown = len(rows) - failed - sum(counts.get(k, 0) for k in SUCCESS)
    metrics = (
        (tr("测试用例"), len(rows), ""),
        (tr("自检通过"), counts.get("passed", 0), "good"),
        (tr("仅编译通过"), counts.get("checked", 0), ""),
        (tr("失败或异常"), failed, "bad" if failed else ""),
        (tr("未完成自检"), unknown, ""),
    )
    cards = "".join(
        f'<article><div>{label}</div><b class="{tone}">{num}</b></article>' for label, num, tone in metrics
    )
    cells = []
    for row in rows:
        links = " ".join(_link(path, title) for path, title in _links(row))
        previous = row.get("previous")
        prior = tr("上次 ") + _e(TITLES.get(previous, previous)) if previous else ""
        if "same_inputs" in row:
            prior += " · " + (tr("源码与数据相同") if row["same_inputs"] else tr("输入变化或不可比"))
        args = _e(_params(row)) or tr("采用工程设置")
        times = [str(r["failure_fs"]) + " fs" for r in row["runs"] if r["failure_fs"] is not None]
        detail = tr("首错 ") + "、".join(times) if times else _e(row.get("comparison", {}).get("note", ""))
        cells.append(
            tr(
                "<tr><td><b>{0}</b><small>{1} · {2}</small></td>\n        <td>{3}<small>{4}</small></td><td><code>{5}</code></td>\n        <td>{6:.3f} s<small>队列 {7:.2f} s</small></td>\n        <td><code>{8}</code><small>{9}</small></td><td>{10}</td></tr>",
                _e(row["case"]),
                _e(row["engine"]),
                _e(row["top"]),
                _tag(row["status"]),
                prior,
                args,
                row["seconds"],
                row["queue_wait"],
                _e(row["note"]),
                detail,
                links or "—",
            )
        )
    name = _e(report["name"])
    return tr(
        '<!doctype html><html lang="zh-CN"><head><meta charset="UTF-8">\n    <meta name="viewport" content="width=device-width,initial-scale=1">\n    <meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">\n    <title>{0} · 回归结果</title><style>{1}</style></head><body>\n    <header><div><div class="brand">VERILOG STUDIO　/　回归测试</div><h1>{2}　{3}</h1>\n    <div class="sub">{4}　·　总耗时 {5:.2f} s　·　排队和采样 {6:.2f} s　·　版本 {7}</div></div></header>\n    <main><section class="cards">{8}</section><nav><b>用例明细</b><a href="suite.json">回归方案</a><a href="results.csv">CSV</a>\n    <a href="junit.xml">JUnit XML</a><a href="summary.json">完整 JSON</a></nav>\n    <section class="results"><table><thead><tr><th style="width:19%">用例与顶层</th><th style="width:14%">结论</th>\n    <th style="width:16%">宏和参数</th><th style="width:12%">耗时</th><th style="width:23%">自检摘要</th>\n    <th>查看原始记录</th></tr></thead><tbody>{9}</tbody></table></section>\n    <footer>仅编译的用例没有执行测试激励。无明确通过标记时不能判定自检通过。输入比较只核对运行快照中的源码和数据文件。<br>\n    本地记录含工程信息与源码副本。会话 {10}　·　方案摘要 {11}</footer></main></body></html>',
        name,
        STYLE,
        name,
        _tag(report["status"]),
        _e(report["started"]),
        report["seconds"],
        report["queue_wait"],
        _e(report["version"]),
        cards,
        "".join(cells),
        _e(report["session"]),
        _e(report["identity"][:16]),
    )


def write_reports(folder, report):
    for file, body in (
        ("junit.xml", junit(report)),
        ("results.csv", csv_bytes(report)),
        ("report.html", html(report).encode()),
    ):
        atomic_write(folder / file, body)
