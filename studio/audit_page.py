"""Offline, printable design report. All project-controlled text is escaped."""

from collections import Counter
from html import escape

from . import VERSION
from .audit import LEGEND
from .dependencies import LABELS
from .i18n import html_language, tr

STYLE = """
:root{color-scheme:dark;--bg:#10161f;--panel:#161f2c;--ink:#e4ecf5;--muted:#9fb2c8;--line:#2a3949;--accent:#55dfbe;--blue:#86b7ff;--warn:#f3c178;--bad:#ff9393}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:14px/1.7 'Segoe UI','Microsoft Yahei',sans-serif}main{max-width:1380px;margin:auto;padding:28px clamp(14px,4vw,64px) 60px}
header,nav,.strip,.tags{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
header{border-bottom:1px solid var(--line);padding-bottom:16px;justify-content:space-between}
header strong{font-size:17px}b.logo{display:inline-block;border-radius:6px;padding:1px 7px;background:var(--accent);color:#0a2824;margin-right:9px}
a{color:var(--accent);text-decoration:none}a:hover{text-decoration:underline}nav{gap:24px}
h1{font-weight:600;font-size:clamp(25px,3.5vw,38px);line-height:1.3;margin:27px 0 6px;overflow-wrap:anywhere}
h2{font-size:19px;font-weight:600;margin:28px 0 10px}small,p,li,summary{color:var(--muted)}p{margin:6px 0 14px}small{font-size:12px}
code,.number{font-family:Consolas,'Cascadia Mono',monospace;color:var(--ink);overflow-wrap:anywhere}
.cards{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin:22px 0}
.card,.sheet,details{background:var(--panel);border:1px solid var(--line);border-radius:9px;overflow:hidden}
.card{padding:14px 18px}.card .number{font-weight:600;font-size:32px;line-height:1.3}.card small{display:block}
.sheet{overflow:auto}.tags{margin:10px 0 15px;gap:8px}.tag{display:inline-block;border:1px solid var(--line);border-radius:6px;padding:2px 8px;white-space:nowrap;color:var(--blue);background:var(--panel);font-size:13px}
.bad,.missing,.ambiguous,.blackbox,.unsafe,.ip{color:var(--bad)!important}.warn,.vhdl,.wrapper,.netlist,.excluded,.conflict,.duplicate,.available{color:var(--warn)!important}
.good,.rtl,.bound_vhdl,.active{color:var(--accent)!important}.strip{justify-content:space-between}
table{border-collapse:collapse;width:100%;font-size:13px;text-align:left}
th,td{padding:10px 13px;vertical-align:top;overflow-wrap:anywhere;border-bottom:1px solid var(--line)}
th{color:var(--muted);white-space:nowrap;font-weight:500;background:#ffffff04}td:first-child{width:117px}td:last-child{min-width:170px}
tbody tr:last-child td{border-bottom:none}tbody tr:hover{background:#6f9bc611}
.callout{border-left:3px solid var(--accent);background:#51ddc00b;padding:11px 18px;margin:14px 0;overflow-wrap:anywhere}
.callout ul,details ul{padding:0 0 0 18px;margin:4px 0}
details{margin-top:12px;padding:10px 15px}summary{cursor:pointer;color:var(--ink);font-weight:500}
details .sheet{margin:12px 0 4px}footer{border-top:1px solid var(--line);padding-top:16px;margin-top:30px;color:var(--muted)}li{overflow-wrap:anywhere}strong{font-weight:600}
@media(max-width:700px){.cards{grid-template-columns:1fr 1fr}.card{padding:10px}table{min-width:670px}.card .number{font-size:26px}nav{gap:12px}}
@media print{:root{color-scheme:light;--bg:white;--ink:#162433;--panel:white;--muted:#44566c;--line:#d2dbe6;--accent:#08705d;--bad:#ae2020;--warn:#844300;--blue:#2460a1}main{padding:0}nav{display:none}table{font-size:10px;min-width:0}td,th{padding:5px}tr{break-inside:avoid}.sheet{overflow:visible}h2{break-after:avoid}}
"""


def esc(value):
    return escape(str(value), quote=True)


def code(value):
    return "<code>" + esc(value) + "</code>"


def tag(state, title):
    return '<span class="tag ' + esc(state) + '">' + esc(title) + "</span>"


def sheet(head, rows):
    return (
        '<div class="sheet"><table><thead><tr>'
        + "".join(f"<th>{esc(title)}</th>" for title in head)
        + "</tr></thead><tbody>"
        + "".join("<tr>" + "".join(f"<td>{v}</td>" for v in row) + "</tr>" for row in rows)
        + "</tbody></table></div>"
    )


def bullets(items):
    return "<ul>" + "".join("<li>" + esc(x) + "</li>" for x in items) + "</ul>"


def render(a):
    p = a.project
    d = a.deps
    items = a.pending
    counts = Counter(row.state for row in d.rows)
    missing = [r for r in a.rows if r.state == "missing"]
    other = [r for r in a.rows if r.state != "missing"]
    title = p.title + " · " + d.top
    badge = tag("warn", tr("待核对")) if a.attention else tag("good", tr("静态检查已完成"))
    html = [
        f'<!doctype html><html lang="{html_language()}"><head><meta charset="utf-8">',
        '<meta http-equiv="Content-Security-Policy" content="default-src &#39;none&#39;; style-src &#39;unsafe-inline&#39;; base-uri &#39;none&#39;; form-action &#39;none&#39;">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        "<title>" + esc(title) + tr(" · 工程体检</title><style>") + STYLE + "</style></head><body><main>",
        tr(
            '<header><strong><b class="logo">V</b>Verilog Studio</strong><nav><a href="#scope">体检概况</a><a href="#modules">模块依赖</a><a href="#export">XSim 清单</a><a href="#config">配置</a></nav></header>'
        ),
        '<div class="strip" id="scope"><h1>' + esc(p.title) + "</h1>" + badge + "</div>",
        tr("<p>仿真顶层　")
        + code(d.top)
        + tr("　　　已选引擎　")
        + esc(p.options.backend)
        + "　　　"
        + esc(a.when.replace("T", " "))
        + "</p>",
        '<div class="cards">',
    ]
    for label, value, tone, note in [
        (
            tr("当前编译集"),
            len(p.sources) + len(p.options.vhdl),
            "",
            tr("{0} 个 RTL · {1} 个 VHDL", len(p.sources), len(p.options.vhdl)),
        ),
        (tr("顶层依赖项"), len(d.rows), "good", tr("{0} 处源码例化", sum(len(r.sites) for r in d.rows))),
        (
            tr("待核对依赖"),
            len(items),
            "warn" if items else "good",
            tr("功能网表 {0} · 仅 IP 引用 {1}", counts["netlist"], counts["ip"]),
        ),
        (
            tr("导出路径失效"),
            a.missing if a.manifests else "—",
            "bad" if a.missing else "",
            tr("共 {0} 条导出记录", len(a.rows)) if a.manifests else tr("未读取同名清单"),
        ),
    ]:
        html.append(
            f'<div class="card">{esc(label)}<div class="number {tone}">{esc(value)}</div><small>{esc(note)}</small></div>'
        )
    html.append(tr('</div><div class="callout"><strong>建议先核对这些项目</strong>'))
    advice = list(a.unready)
    if counts["netlist"]:
        advice.append(
            tr("发现同名功能仿真网表，请核对 IP 版本、初始化文件、全局模块与库映射。")
            + "、".join(row.name for row in items if row.state == "netlist")
        )
    if counts["ip"]:
        advice.append(
            tr("请先在 Vivado 中检查以下 IP 的仿真输出和版本，再在本工具中检查依赖。")
            + "、".join(row.name for row in items if row.state == "ip")
        )
    if any(counts[x] for x in ("ambiguous", "missing", "blackbox", "excluded")):
        advice.append(tr("先确认重名、缺失、仅有桩文件或已排除的模块，核对条件宏和参与编译的源文件。"))
    if counts["wrapper"] or counts["vhdl"] or counts["netlist"]:
        advice.append(
            tr(
                "Ctrl+Shift+D 可查看候选模型及来源。核对版本后再加入编译。加入 VHDL 或功能网表时会切换到 XSim。"
            )
        )
    if a.missing:
        advice.append(
            tr("已发现失效的导出路径。请检查导出时间、目录迁移和 IP 输出，必要时重新导出同一顶层的仿真清单。")
        )
    if counts["primitive"] or a.libraries:
        advice.append(tr("请在本机检查厂商库映射。需要时在“运行 → XSim 模型和仿真库”中添加相应逻辑库。"))
    if not advice:
        advice.append(tr("请按 F7 检查编译和展开，再用 F5 运行自检。"))
    html.append(bullets(advice) + "</div>")
    if a.modified:
        html.append(
            tr("<details open><summary>本次包含未保存的编辑内容</summary>")
            + bullets(a.modified)
            + "</details>"
        )
    html.append(
        tr(
            '<h2 id="modules">当前顶层的模块依赖</h2><p>从源码中的具名例化位置统计。尚未展开 generate 实例或验证厂商库绑定。点击展开已列入项可查看其他依赖。</p>'
        )
    )
    html.append(
        '<div class="tags">'
        + "".join(tag(k, f"{label}  {counts[k]}") for k, label in LABELS.items() if counts[k])
        + "</div>"
    )

    def modules(rows):
        def detail(r):
            loc = code(p.rel(r.location)) if r.location else "—"
            sites = "<br>".join(
                code(site.parent + "." + site.instance)
                + "<br><small>"
                + esc(p.rel(site.source))
                + tr("　行 {0}</small>", site.line)
                for site in r.sites
            ) or tr("顶层")
            return [
                tag(r.state, LABELS[r.state]),
                code(r.name),
                sites,
                loc + "<br><small>" + esc(r.note) + "</small>",
            ]

        return sheet(
            [tr("状态"), tr("模块"), tr("实例与引用位置"), tr("定义、候选或关联文件")],
            (detail(r) for r in rows),
        )

    if items:
        html.append(modules(items))
    active = [r for r in d.rows if r.state in ("rtl", "bound_vhdl")]
    if active:
        html.append(
            tr("<details><summary>已列入的依赖项　{0}</summary>", len(active))
            + modules(active)
            + "</details>"
        )
    html.append(tr('<h2 id="export">Vivado XSim 导出清单</h2>'))
    if not a.manifests:
        html.append(
            tr(
                "<p>未读取同名的 XSim 导出清单。可在工程体检窗口手动选择 .prj。无导出文件时仍可使用模块依赖分析。</p>"
            )
        )
    else:
        html.append(
            tr(
                "<p>导出路径按清单所在目录解析。清单可能来自旧工程，失效路径计数与当前工程缺失的模块数相互独立。仅记录同名线索，不自动替换文件。</p>"
            )
        )
        html.extend([code(p.rel(file)) + "<br>" for file in a.manifests])
        totals = Counter(x.state for x in a.rows)
        html.append(
            '<div class="tags">'
            + "".join(tag(k, f"{v}  {totals[k]}") for k, v in LEGEND.items() if totals[k])
            + "</div>"
        )

        def exports(rows):
            return sheet(
                [tr("状态"), tr("来源"), tr("语言与库"), tr("条目和同名线索")],
                (
                    [
                        tag(r.state, LEGEND[r.state]),
                        code(r.manifest.name) + "<br>" + esc(tr("行 {0}", r.line)),
                        code(r.language) + "<br>" + code(r.library),
                        code(r.reference)
                        + "".join(
                            tr("<br><small>同名线索　") + esc(p.rel(f)) + "</small>" for f in r.candidates
                        ),
                    ]
                    for r in rows
                ),
            )

        if missing:
            html.append(exports(missing))
        if other:
            html.append(
                tr("<details><summary>其他导出记录　{0}</summary>", len(other))
                + exports(other)
                + "</details>"
            )
        if a.current_only:
            html.append(
                tr(
                    "<details><summary>当前编译集内、导出清单未列入　{0}</summary><p>包含独立测试平台。仅按路径比对，尚未应用测试隔离。</p>",
                    len(a.current_only),
                )
                + bullets(p.rel(f) for f in a.current_only)
                + "</details>"
            )
    html.append(tr('<h2 id="config">库与工程配置</h2>'))
    if a.libraries:
        html.append(
            tr(
                '<p>从同目录展开脚本里识别到与当前顶层匹配的额外逻辑库名。未执行脚本，未验证库是否存在。</p><div class="tags">'
            )
            + "".join(tag("", v) for v in a.libraries)
            + "</div>"
        )
    html.append(tr("<p>已配置的额外逻辑库　") + esc("、".join(p.options.xsim_libraries) or tr("无")) + "</p>")
    warnings = a.unready + p.warnings + d.warnings + a.notes
    if warnings:
        html.append(bullets(warnings))
    html.append(
        "<footer>Verilog Studio "
        + esc(VERSION)
        + tr(
            "　·　仅做本机静态分析，未运行仿真或连接 AI。报告含文件路径、模块及实例名，请按项目的保密范围保管。</footer></main></body></html>"
        )
    )
    return "\n".join(html).encode("utf-8")
