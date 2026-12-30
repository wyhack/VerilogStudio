"""Generate reviewable Verilog fragments without changing the original module."""

import re
from pathlib import Path

from .hdl import Module, clear_comments, parse
from .i18n import tr
from .project import IDENTIFIER


def validate_bench(source, dut, expected):
    """Reject common unusable responses before offering a new file. This is not a sandbox."""
    if len(source) > 1024 * 1024 or not IDENTIFIER.fullmatch(expected):
        raise ValueError(tr("请确认测试顶层名并限制测试平台在 1 MiB 以内。"))
    plain = clear_comments(source)
    control = re.sub(r'"(?:\\.|[^"\\])*"', "", plain)
    if re.search(
        r"`(?!timescale\b)|\b(?:import|export|bind)\b|\$(?:system|fopen|fclose|fwrite|fdisplay|readmem\w*|writemem\w*|dump\w*|sdf_annotate)\b",
        control,
    ):
        raise ValueError(tr("请移除外部操作、文件访问、波形任务与额外预处理指令。波形由仿真器自动生成。"))
    info = parse(Path(expected + ".sv"), source)
    error = next((i for i in info.issues if i.kind in (tr("错误"), tr("规范"))), None)
    if error:
        raise ValueError(tr("第 {0} 行  {1}", error.line, error.message))
    if len(info.modules) != 1 or info.modules[0].name != expected or info.modules[0].ports:
        raise ValueError(tr("只保留一个无端口的测试顶层 {0}。", expected))
    if not any(i.module == dut for i in info.modules[0].instances):
        raise ValueError(tr("未找到对 {0} 的例化，请核对被测模块。", dut))
    if not (
        re.search(r"\b(?:if|assert|case)\b", control)
        and re.search(r"\bTEST_PASS\b", plain)
        and re.search(r"\bTEST_FAIL\b|\$(fatal|error)\b", plain)
    ):
        raise ValueError(tr("未找到条件检查或通过、失败标记，请完善自检逻辑后另存。"))
    return info.modules[0]


def new_module(name):
    if not IDENTIFIER.fullmatch(name):
        raise ValueError(tr("模块名应以字母或下划线开头，仅包含字母、数字、下划线或 $。"))
    return f"""`timescale 1ns / 1ps
// {name} 模块
module {name}(
    // 时钟与复位
    input  wire clk,
    input  wire rst_n,

    // 数据信号
    input  wire data_in,
    output reg  data_out
);


    // 输入数据延迟一个时钟周期
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            data_out <= 1'b0;
        end else begin
            data_out <= data_in;
        end
    end

endmodule
"""


def _named(pairs):
    if not pairs:
        return []
    n = max(len(k) for k, value in pairs)
    w = max(len(value) for k, value in pairs)
    rows = []
    for ix, (key, value) in enumerate(pairs):
        port = "(" + value.ljust(w) + ")" if value else "()"
        rows.append(f"        .{key.ljust(n)} {port}" + ("," if ix + 1 < len(pairs) else ""))
    return rows


def instance(module: Module, parameters=None, empty=False):
    if module.unsupported:
        raise ValueError(tr("请手工处理以下连接 ") + "、".join(module.unsupported))
    if not all(
        IDENTIFIER.fullmatch(name)
        for name in [module.name, *module.parameters, *(p.name for p in module.ports)]
    ):
        raise ValueError(tr("转义标识符或端口名需要人工确认。"))
    params = module.parameters if parameters is None else parameters
    if any(not v or re.search(r"\bclog2\b", v) for v in params.values()):
        raise ValueError(tr("参数没有默认值或含自动位宽计算，请先填写并核对实际参数。"))
    lines = ["    // 例化 " + module.name]
    if params:
        lines.extend(
            ["    " + module.name + "#(", *_named(list(params.items())), "    )", f"    u_{module.name}("]
        )
    else:
        lines.append(f"    {module.name} u_{module.name}(")
    lines += _named([(p.name, "" if empty else p.name) for p in module.ports]) + ["    );"]
    return "\n".join(lines) + "\n"


def width_note(width):
    m = re.fullmatch(r"\[\s*(\d+)\s*:\s*(\d+)\s*\]", width)
    if not m:
        return "  // 沿用 DUT 端口范围，参数变化时请核对两端及总位数" if width else ""
    left, right = int(m[1]), int(m[2])
    count = abs(left - right) + 1
    return f"  // 位索引 {left}～{right}（含两端），共 {count} 位，与 DUT 一致"


def bench(module: Module):
    inputs = [p for p in module.ports if p.direction == "input"]
    outputs = [p for p in module.ports if p.direction in ("output", "inout")]
    if any(
        p.unpacked
        or p.direction not in ("input", "output", "inout")
        or re.sub(r"\b(?:wire|reg|bit|logic|signed|unsigned|var)\b", "", p.dtype.replace(p.width, "")).strip()
        or re.search(r"\bclog2\b", p.width)
        for p in module.ports
    ):
        raise ValueError(tr("该模块含数组、特殊类型、自动位宽或非普通端口，需人工配置测试激励。"))
    clock = next(
        (p for p in inputs if not p.width and re.search(r"(^|_)(?:clk|clock|aclk)(?:_|$)", p.name, re.I)),
        None,
    )
    resets = [
        p
        for p in inputs
        if not p.width and re.search(r"(^|_)(?:rst|reset|areset)(?:_?n|_?b)?(?:_|$)", p.name, re.I)
    ]
    active_low = lambda p: re.search(r"(?:rst|reset)_?[nb](?:_|$)", p.name, re.I)
    chunks = [
        f"`timescale 1ns / 1ps\n// {module.name} 测试框架，请核对时钟、复位极性和预期结果\nmodule tb_{module.name};"
    ]
    if module.parameters:
        size = max(map(len, module.parameters))
        chunks.append(
            "    // 采用被测模块的默认参数\n"
            + "\n".join(
                f"    localparam {k.ljust(size)} = {value};" for k, value in module.parameters.items()
            )
        )
    for group, label, kind in ((inputs, "输入激励", "reg"), (outputs, "待观察信号", "wire")):
        if not group:
            continue
        types = [" ".join(a for a in (kind, ("signed" if p.signed else ""), p.width) if a) for p in group]
        size = max(map(len, types))
        chunks.append(
            f"    // {label}\n"
            + "\n".join(f"    {ty.ljust(size)} {p.name};{width_note(p.width)}" for ty, p in zip(types, group))
        )
    chunks.append(instance(module, {key: key for key in module.parameters}).rstrip())
    if clock:
        chunks.append(f"""    // 产生 100 MHz 时钟
    initial begin
        {clock.name} = 1'b0;
        forever #5 {clock.name} = ~{clock.name};
    end""")
    drive = ["    // 初始化输入，在时钟采样沿之外解除复位", "    initial begin"]
    size = max((len(p.name) for p in inputs), default=0)
    for p in inputs:
        if p != clock:
            val = ("1'b0" if active_low(p) else "1'b1") if p in resets else "0"
            drive.append(f"        {p.name.ljust(size)} = {val};")
    if resets:
        drive.append(f"        repeat (3) @(negedge {clock.name});" if clock else "        #30;")
        for p in resets:
            val = "1'b1" if active_low(p) else "1'b0"
            drive.append(f"        {p.name.ljust(size)} = {val};")
    drive += [
        "",
        "        // 在此添加业务激励和结果比较，完成自检后再输出通过标记",
        f"        repeat (20) @(negedge {clock.name});" if clock else "        #200;",
        '        $display("Stimulus complete, no checks defined");',
        "        $finish;",
        "    end",
    ]
    chunks.append("\n".join(drive))
    return "\n\n\n".join(chunks) + "\n\nendmodule\n"
