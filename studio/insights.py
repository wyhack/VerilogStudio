"""Shared offline evidence export. No scripts, remote content or HTML from project text."""

from __future__ import annotations

import csv
import json
import sys
from html import escape
from io import StringIO
from pathlib import Path

from .i18n import html_language, tr
from .storage import atomic_write
from .wave_data import safe_cell

CSS = """
:root{font:15px/1.65 "Segoe UI","Microsoft YaHei",sans-serif;color:#223047;background:#eff3f7}
body{max-width:1480px;padding:30px 4.6%;margin:auto}
header{background:#142332;border-radius:12px;padding:26px 34px;color:white}
header b{color:#64ded4;font-size:12px;letter-spacing:.14em}h1{font-weight:600;margin:8px 0;font-size:27px}
header p{color:#c1cfdf;margin:6px 0;overflow-wrap:anywhere}
h2{font-size:18px;margin:26px 0 10px}main{margin:20px 0}
.notice{padding:12px 20px;border-radius:6px;background:#fff4da;color:#743e0c;margin:14px 0}
section{max-height:68vh;background:white;border-radius:9px;overflow:auto;border:1px solid #dbe4ed}
table{border-spacing:0;width:100%;text-align:left;font-size:14px;font-variant-numeric:tabular-nums}
th{white-space:nowrap;position:sticky;top:0;background:#dfeaf2;color:#385268}td,th{padding:9px 14px}
td{min-width:4.7em;max-width:34em;overflow-wrap:anywhere;vertical-align:top}
td.long{min-width:14em}td.num{white-space:nowrap}tbody tr:nth-child(even){background:#f6f9fb}
tbody tr:hover{background:#e1f4f2}tr.issue td:first-child{color:#ab3523;font-weight:700}
footer{font-size:13px;color:#556b80;margin:22px 0}a{color:#006c75}
@media print{body{padding:0;background:white}section{max-height:none;overflow:visible}th{position:static}
table{font-size:8pt}td,th{padding:2pt;min-width:0}td.long{min-width:0}tr{break-inside:avoid}}
"""


def html(value):
    return escape(str(value) if value is not None else "—")


def grid(heading, headers, rows, highlight=lambda row: False, limit=3000):
    body = []
    count = 0
    for n, row in enumerate(rows):
        count += 1
        if n >= limit:
            continue
        cols = "".join(
            f'<td class="{"long" if len(str(v)) > 30 else "num" if isinstance(v, (int, float)) else ""}">{html(v)}</td>'
            for v in row
        )
        body.append(f'<tr class="{"issue" if highlight(row) else ""}">{cols}</tr>')
    if not count:
        return ""
    title = html(heading) + (
        tr(" · 仅前 {0} 项，共 {1} 项。完整数据见 JSON", limit, count) if count > limit else ""
    )
    head = "".join("<th>" + html(k) + "</th>" for k in headers)
    return f"<h2>{title}</h2><section><table><thead><tr>{head}</tr></thead><tbody>{''.join(body)}</tbody></table></section>"


def page(tag, title, details, notices, sections, foot):
    return (
        f'<!doctype html><html lang="{html_language()}"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
        "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'\">"
        f"<title>{html(tag)} · {html(title)}</title><style>{CSS}</style><body>"
        f"<header><b>VERILOG STUDIO　 /　 {html(tag)}</b><h1>{html(title)}</h1>"
        + "".join(f"<p>{html(line)}</p>" for line in details)
        + "</header>"
        + "".join(f'<div class="notice">{html(n)}</div>' for n in notices if n)
        + "<main>"
        + "".join(sections)
        + f"</main><footer>{html(foot)}</footer></body></html>"
    )


def write_pack(root, stem, data, report, headers, rows):
    root = Path(root)
    names = [root / (stem + ext) for ext in (".json", ".html", ".csv")]
    if any(p.exists() or p.is_symlink() for p in names):
        raise FileExistsError(tr("此目录已有同名报告，请选择其他位置。"))
    s = StringIO(newline="")
    writer = csv.writer(s)
    writer.writerow(headers)
    writer.writerows([safe_cell(str(v)) if v is not None else "" for v in row] for row in rows)
    for path, content, enc in zip(
        names,
        (json.dumps(data, ensure_ascii=False, indent=2), report, s.getvalue()),
        ("utf-8", "utf-8", "utf-8-sig"),
    ):
        atomic_write(path, content.encode(enc))
    return names[1]


def timing_export(root, r, previous=None):
    from .timing import CHECKS, SUMMARY_KEYS, TITLES, TimingPath, differences

    delta, caveats = differences(r, previous)
    src = r.sources[0]
    sections = [
        grid(
            tr("汇总 · ns"),
            [tr("检查"), tr("最差裕量"), tr("总负裕量"), tr("失败端点"), tr("端点总数")],
            ([TITLES[i // 4], *[r.summary.get(k) for k in SUMMARY_KEYS[i : i + 4]]] for i in (0, 4, 8)),
            lambda a: (a[1] or 0) < 0 or (a[3] or 0) > 0,
        )
    ]
    if previous:
        sections.append(
            grid(
                tr("对比 · 当前减基准"),
                [tr("指标"), tr("当前"), tr("基准"), tr("变化")],
                [d.values() for d in delta],
            )
        )
    sections += [
        grid(
            tr("约束检查"),
            [tr("检查项"), tr("报告数量"), tr("核对方向")],
            ([k, n, CHECKS.get(k, tr("请查阅原报告。"))] for k, n in r.checks.items()),
            lambda a: a[1] > 0,
        ),
        grid(
            tr("时钟关系"),
            [
                tr("发起时钟"),
                tr("捕获时钟"),
                tr("路径组"),
                "WNS",
                "WHS",
                "WPWS",
                tr("建立失败"),
                tr("保持失败"),
                tr("脉宽失败"),
            ],
            (
                [
                    g.get(k)
                    for k in (
                        "launch",
                        "capture",
                        "group",
                        "WNS",
                        "WHS",
                        "WPWS",
                        "setup_failed",
                        "hold_failed",
                        "pulse_failed",
                    )
                ]
                for g in r.groups
            ),
            lambda row: any((v or 0) < 0 for v in row[3:6]),
        ),
        grid(
            tr("路径样本 · {0} 条中 {1} 条违例", len(r.paths), sum(p.failed for p in r.paths)),
            [
                tr("裕量"),
                tr("类型"),
                tr("发起端"),
                tr("捕获端"),
                tr("逻辑级数"),
                tr("布线 %"),
                tr("最大数据扇出"),
                tr("报告行"),
                tr("复核建议"),
            ],
            ([p.slack, p.kind, p.start, p.end, p.levels, p.ratio, p.fanout, p.line, p.tip] for p in r.paths),
            lambda a: (a[0] or 0) < 0,
        ),
        grid(
            tr("时钟表"),
            [tr("时钟"), tr("波形 ns"), tr("周期 ns"), tr("频率 MHz")],
            (c.values() for c in r.clocks),
        ),
        grid(
            tr("资源"),
            [tr("资源"), tr("占用"), tr("容量"), tr("利用率 %"), tr("来源"), tr("行")],
            (c.values() for c in r.resources),
        ),
        grid(
            tr("规则"),
            [tr("编号"), tr("级别"), tr("数量"), tr("说明"), tr("来源"), tr("行")],
            (c.values() for c in r.rules),
        ),
        grid(
            tr("来源（各报告分别列明阶段）"),
            [tr("报告"), tr("顶层"), tr("器件"), tr("阶段"), tr("工具"), tr("生成时间"), "SHA-256"],
            ([s.name, s.design, s.device, s.stage, s.tool, s.date, s.sha256] for s in r.sources),
        ),
    ]
    details = [f"{src.design}    ·    {src.device} {src.speed}    ·    {src.stage}", src.name]
    if previous:
        details.append(tr("基准文件　") + previous.sources[0].name)
    view = page(
        tr("时序与资源分析"),
        r.verdict,
        details,
        [*r.warnings, *caveats],
        sections,
        tr(
            "明细取自报告已列出的路径，数量受报告选项限制。请核对生成阶段、约束完整性、报告与当前 RTL 的对应关系。"
        ),
    )
    data = dict(
        format="VerilogStudio.timing.1",
        **r.export(),
        baseline=previous.export() if previous else None,
        differences=delta,
        comparison_notes=caveats,
    )
    headers = list(TimingPath.__annotations__)
    return write_pack(root, "timing", data, view, headers, (vars(p).values() for p in r.paths))


def timing_command(file, out, previous=None, extras=()):
    from .timing import read_bundle

    try:
        r = read_bundle(file, extras)
        result = timing_export(out, r, read_bundle(previous) if previous else None)
        if sys.stdout:
            print(r.verdict, result)
        if r.violated:
            return 1
        return 3 if r.warnings or not r.checks or any(r.checks.values()) else 0
    except (OSError, ValueError) as exc:
        if sys.stderr:
            print(exc, file=sys.stderr)
        return 2
