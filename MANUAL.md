# Verilog Studio 2.2.0

面向 Windows 的中英双语 Verilog / SystemVerilog 桌面工作台。编辑器、工程树、仿真配置、波形和 AI 检查放在同一个窗口。首启会打开一份可编辑的脉冲计数器示例，离线即可运行。无需安装 VS Code、Python 或单独配置 Icarus。

## 界面语言和工作视图

- **视图 → Language / 语言** 可以选择简体中文或 English。关闭工作台并重新启动后生效。当前窗口会保留正在编辑的内容。运行时加 `--lang en` 或 `--lang zh` 可以只切换这一次启动的语言。源码、原始日志和文件名保持原文。
- 点击顶部搜索框或按 **Ctrl+P**，输入 `tb_pulse_counter.v:17:5` 打开指定行列。输入 `:16` 直接跳到本页第 16 行。用 `#` 查模块或实体，`@` 查本页符号，`>` 查命令。Tab 切换范围，Ctrl+Enter 将文件或符号打开在另一栏。**Alt+← / Alt+→** 后退和前进。
- **F11** 专注代码，**Shift+F11** 专注波形。再按当前视图的快捷键恢复原布局。也可以使用状态栏的「代码」「联调」「波形」按钮。切换时保留光标、撤销记录、未保存内容和波形游标。
- 工程树按需展开模块符号。用 **Ctrl+Shift+O** 打开模块与端口，输入信号名即可筛选，清空筛选后恢复展开状态。

## 最短上手路径

1. 双击 `dist/VerilogStudio/VerilogStudio.exe`，保留旁边的 `_internal` 文件夹。员工包请先完整解压，再从目录内启动。右下角显示 **可编辑** 时即可输入。**Monaco** 加载完成后会接续当前文档，保留已输入的内容和光标。输入法组词期间会延后切换。F1 打开内置指南。
2. 左下角选择顶层 `tb_pulse_counter` 和引擎 `Icarus`。按 F5 时保存当前打开的修改，然后编译和仿真。第一次显示的“示例参考”来自预先录制的 VCD，以本次运行的新日志为准。
3. 在输出里找到 `TEST_PASS 8 checks`。打开波形，选择“波形 → 定位波形游标”，将 A 设为 `120 ns`。此时 `count=0`、`carry=1`。按 Ctrl+Alt+F，选中 `clk` 检查平均周期 10 ns 和频率 100 MHz。
4. 在“文件 → 打开文件夹”载入工程，或选择“文件 → 导入 Vivado 工程”读取 .xpr。新设计可从“文件 → 新建工程”起步，自动创建 rtl、sim、constraints 和基本测试平台。拖入源文件、文件夹和 .xpr 也可打开。
5. 想单独再跑一次演练时，用“文件 → 新建一份示例工程”。这会创建新目录，保留自己改过的示例。用户已有的旧版示例也会保留。

## 调整窗口大小

直接拖动窗口边框或四角，编辑区会随窗口大小变化。双栏模式下两边分别更新。连续拖动时，程序复用工具栏图标和波形轨迹，按新宽度画时间标尺。停下或松开鼠标后，波形按最终尺寸精确重画。测量窄脉冲和读取边沿时，请以停下后的波形和游标值为准。

首次显示会根据当前屏幕的可用工作区调整窗口，给标题栏和任务栏留出位置。桌面空间较小时，工作台会压缩工具栏，并优先保留代码显示区域。若应用额外放大或缩小界面，Monaco 只补偿与 Windows 当前缩放之间的差值，保持代码与工具栏的相对大小。拖动时会合并来不及显示的中间尺寸，编辑器缩略图在宽度稳定后决定是否显示。按 Esc 取消或松开鼠标后会恢复正常绘制。未启用嵌入式编辑器或预览暂时不可用时，窗口使用常规绘制。

以上加速自动启用。经典模式、侧边助手打开、跨屏切换、特别大的窗口或预览不可用时，工作台仍可用常规方式绘制。调整窗口不会运行仿真，也不会写入设计文件。

## 复现一次故障并修复

建议在全新示例中操作。将 `rtl/pulse_counter.v` 中进位有效分支的 `carry <= 1'b1` 临时改为 `carry <= 1'b0`。按 F5，输出会提示 `TEST_FAIL t=120 ns count=0 carry=0 expected=0/1`。

- 点击输出区“首错”或按 Ctrl+Alt+E，波形游标 A 跳到 120 ns。查看复位、使能、计数及进位。也可在运行记录右击这次失败，重新定位。
- 在编辑器内按 Ctrl+Z 撤销改动。按 Ctrl+Alt+V，对比这次失败的快照和当前编辑器。红色行显示当时仿真的代码，绿色行显示现在的代码。点击“跳到首处改动”回到进位赋值行。
- 按 F7 检查，再按 F5 自检。修复后应重新通过。需要两个引擎交叉验证时，先在“工具 → 工具路径”配置本机 Vivado 的 bin 目录，按 Ctrl+F5。

失败定位只接受第一条失败信息中有明确单位的 `t=120 ns`、`time=1.25 us`、`@ 900 ps` 等形式，也识别紧跟 ERROR/FATAL 的带单位 Time 行。对无单位数字、未记录的时刻和不对齐 VCD 最小时间步长的时间，保留原始日志并提示。示例按 1 ns 时间单位输出整数，分数时刻应按实际精度明确输出。

## 编辑区和文件保护

默认在 Windows 的 WebView2 中运行本地 Monaco 0.58.0。编辑区与工程树、错误列表、AI 助手和仿真使用同一份内存文档。本地补全不依赖模型账户。程序没有嵌入完整的 VS Code，也不提供它的扩展商店。

| 目标 | 用法 |
| --- | --- |
| 对照两份代码 | 按 `Ctrl+\` 打开第二栏，在任一栏切换文件。`Ctrl+1`、`Ctrl+2` 选择栏，`Ctrl+Alt+\` 移动标签，`Ctrl+Shift+\` 切换左右和上下。两栏打开同一文件时共用编辑和撤销历史 |
| 在多处同时修改 | Alt+单击或“编辑 → Monaco 编辑 → 在下方添加光标”。Ctrl+F2 选中所有相同内容，Esc 退出多光标。跨文件重命名仍用 F2 并确认预览 |
| 使用局部代码提示 | Ctrl+空格，或“编辑 → Monaco 编辑 → 显示代码建议”。在具名例化的点号后，优先列出子模块尚未连接的端口或尚未覆盖的参数。复杂宏、未解析模块、位置连接等可能只出现通用候选 |
| 切换编辑器 | 点击右下角的模式名称或“视图 → 使用 Monaco 编辑器”。没有可用的 WebView2 Runtime 时自动保留经典编辑器。可以在公司允许的条件下安装 [Microsoft WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/) 后再切换 |
| 恢复文件 | Ctrl+Alt+J 查看本地历史，选中版本查看差异并恢复到编辑器。文件菜单提供草稿恢复和合并外部修改。恢复后确认内容再保存。Ctrl+Alt+Z 可整组撤回上次工程替换 |
| 在问题间跳转 | F8 / Shift+F8 前后定位。Ctrl+Shift+M 按文件、规则或严重性筛选，查看基线差异，导出 CSV、SARIF 或本地诊断快照 |

**试一次端口补全。** 打开示例 `sim/tb_pulse_counter.v`，在 `.count  (count )` 中只删除点号后的名称，保留括号内的信号。在点号后按 Ctrl+空格，候选中应有 `count`，并显示 `output reg [2:0]`。选择后保留原表达式。此处按 F12 定位到子模块的输出，Alt+← 返回。再在括号里的 `count` 上按 F12，定位到测试平台的本地声明。

**参数覆盖。** 在模块的 `#(...)` 中输入点号，可查看未覆盖的参数及其默认值。下图在示例的临时副本中添加了 `RESET_CARRY` 参数，红线表示顶层还没有填完参数名。接受候选后，括号中的 `1'b0` 保持不变。请等待本地语法检查刷新再核对提示。这个过程不需要 AI，也不会自动保存设计文件。

### 未保存修改和隐私

单个编辑文件的打开上限为 16 MiB。XSim 和 Icarus 会将源文件、头文件和指定的数据复制到独立的运行目录。历史快照与草稿请按下述规则保存和管理。

Windows 上其他程序正在读文件时，保存可能暂时不能替换原文件。工作台会短暂重试并核对版本。若仍被占用或没有写权限，修改会留在编辑器中，可稍后重试或另存为副本。若其他程序已修改原件，先检查差异再合并。

草稿与本地历史默认开启。停笔约 1.2 秒记录草稿，连续编辑约每 8 秒记录一次。异常退出前最后一小段内容可能尚未记录。保存或明确放弃时移除当前草稿。本地历史按文件保留最近 32 份保存前版本，正文压缩后合计最多 128 MiB。未恢复的草稿单独保留。“文件 → 草稿与本地历史设置”可以分别关闭自动记录与清理已保存的历史。

历史、草稿和仿真输入快照包含源码。它们保存在本地，未额外加密，必须按工程资料管理。向同事交付程序时仅复制内部程序包。不要一并复制用户配置、工程缓存、测试输出和开发目录。

## 编辑和工程导航

| 操作 | 快捷键或入口 | 说明 |
| --- | --- | --- |
| 快速打开和执行命令 | Ctrl+P、Ctrl+Shift+P | 输入部分名称筛选工程文件或命令 |
| 导航 | Ctrl+T、Ctrl+G、F12、Alt+← | 查模块、跳行、跳定义、返回上一处。Ctrl+单击也能跳转 |
| 找引用 | Shift+F12 | 列出当前模块内引用和跨文件具名例化连接。在 `.count(count)` 中区分子模块端口和父模块信号 |
| 查找替换 | Ctrl+F、Ctrl+H、Ctrl+Shift+F | 当前文档查找、替换和跨工程搜索 |
| 编辑 | Ctrl+/、Ctrl+空格、Ctrl+滚轮 | 行注释、本地关键字和符号补全、字体缩放。支持折叠、缩略图、缩进、多标签。分栏太窄时自动隐藏缩略图 |
| 保存 | Ctrl+S、Ctrl+Shift+S | 支持 UTF-8、带 BOM 的 UTF-8、GBK、GB18030、带 BOM 的 UTF-16 和常见换行。磁盘内容变更时会提示 |
| 显示区域 | Ctrl+B、Ctrl+J、Ctrl+Alt+A | 开关资源侧栏、底部面板、AI 助手。各面板可拖动调整 |
| 生成具名例化 | Ctrl+Alt+I | 预览并复制具名参数与端口，也可选空连接。每个端口一行 |
| 整理当前例化 | Alt+Shift+F | 比对格式化前后的词法符号、注释内容和顺序，再交由用户确认。位置连接、宏、复杂表达式等不强行重排 |
| 生成基础测试平台 | Ctrl+Alt+T | 自动按端口生成声明、例化和基础激励。请复核时钟、复位、协议延迟和期望值 |
| 端口和管脚 | 工具 → 核对顶层与 XDC | 核对常见 PACKAGE_PIN、LOC、IOSTANDARD 文本约束，查看缺失、重复及不匹配，支持导出 CSV |

本地模板和 AI 编码规则以四空格、中文功能分组、显式位宽、具名逐行连接、wire 声明与 assign 分离和寄存器单过程驱动为准。静态提示会检查部分不合规范的写法。参数调整后须复核位宽、索引范围、边界及注释。综合器、编译器、仿真器和不同语言版本对复杂语法的支持有差别。层次和引用工具主要针对 RTL 常见写法，宏生成、嵌套作用域、同名对象及 generate 需结合语义检查复核。

程序会从 EXE 同目录及上一级查找工作区已有的 `pcb2xdc.exe`。也可在工具路径中指定。只有手动点击“启动 pcb2xdc”才运行它。示例的引脚仅用于测试核对功能。上板前仍需核实芯片封装、原理图、Bank 电压和电气条件。

## 按现成清单导入和导出

选择“文件 → 打开编译清单”，选取 `.f`、`.flist` 或 `.filelist`。先核对预览里的文件顺序、宏、包含目录、顶层和警告，再载入。清单和嵌套清单发生变动时，下一次运行会重新读取。工程设置里的局部覆盖另存于 `.verilog-studio/list-清单文件名/project.json`。直接使用编辑器编辑并保存清单会写回所选文件。

下面是一个可在 `examples/pulse_counter` 下使用的清单。顶层目录相对于本清单解析，含空格的路径用英文双引号括起。

```text
-g2012
-s tb_hold
rtl/pulse_counter.v
sim/tb_hold.sv
```

- 支持 `+incdir+`、`+define+`、`-I`、`-D`、`-s`、`-sv`、`-g2005`、`-g2005-sv` 和 `-g2012`。`-v 文件` 按普通编译单元处理。头文件应由源文件 include。注释支持 `#`、`//` 和 `/* */`。
- `-f 子清单` 沿用当前解析的基准目录，`-F 子清单` 以子清单所在目录为基准。重复清单仅展开一次。依赖环境展开、脚本、工具特有选项或循环引用时请先整理输入。
- “文件 → 导出编译清单”将勾选的 Verilog 编译单元、顺序、语言、顶层、显式宏和包含目录写到新文件。路径尽量相对于新文件。不会复制源码，运行参数、激励数据、独立测试隔离、XSim 专用模型和库要另行配置。不同编译器对引号、路径和选项的支持有差别。

## 先做工程体检

按 **Ctrl+Shift+F7** 或打开“运行 → 工程体检与 XSim 清单”。带有旧 Vivado 仿真输出的工程，建议先检查顶层名与导出目录。

| 页面 | 应核对的内容 |
| --- | --- |
| 当前模块 | 当前仿真顶层引用的模块、实例名、源文件位置、已列入状态和模型候选。可定位源码或进入仿真依赖窗口 |
| XSim 导出记录 | 历史 .prj 的语言、逻辑库、文件名、行号和原路径，区分有效路径、失效路径、同名线索和全局模块 |
| 仅当前编译集 | 当前勾选的文件中没有出现在清单里的部分。可能包含独立测试平台，尚未应用测试隔离 |
| 配置与库 | 缺少的文件、未保存的编辑内容、工具和工程提示，以及导出目录里与当前顶层匹配的额外逻辑库名 |

工具会按 XPR 的活动仿真集寻找 `<工程>.sim/<仿真集>/behav/xsim/<顶层>_vlog.prj` 和同顶层的 `_vhdl.prj`。也可以手动选择一个 .prj 自动查找配对文件。仅识别常见 Vivado 导出语句，按清单目录解析 HDL 路径，不替换同名文件。旧记录中找不到的文件可能已移动、改名或被从设计中移除，路径数量不能当作当前工程缺失的模块数。可用 Ctrl+Shift+D 查看当前依赖。

识别库名时只读取相同目录 `elaborate.bat` 或 `elaborate.sh` 中明确指向当前顶层的 xelab 命令里的 `-L` 参数。不会执行工程脚本，也不会自动修改配置。“预填库设置”仅将额外名称填入 XSim 设置，取消即放弃。请先核实版本和本机库映射。导出静态 HTML、JSON 或路径 CSV 时，选择新文件名。报告含本机路径和设计层次，不含完整源文件。

## 定位缺失模块和 IP

打开工程后在左下角选测试顶层，按 **Ctrl+Shift+D**。静态分析按 Verilog 例化关系列出可达模块，区分已加入的源码、已排除文件、黑盒桩、同名候选模型、厂商原语及未找到的定义。可按名称或实例筛选，选择引用位置，跳转到源文件，或只生成 AI 排查预览。导出 CSV 时每个例化位置一行。

导入 XPR 会额外读取 BlockSrcs 中的 IP 和 BD 引用。工具在已知引用附近的 sim、simulation、.gen 及 ip_user_files 等常见位置找同名模型。先查看来源，再决定是否“加入编译”。加入只修改本工具的本地项目设置，保留原有 XPR 和清单。加入 VHDL 或功能网表时会选择 XSim。对多个候选请手工核实。完成后重新按 Ctrl+Shift+D，并用 F7 和 F5 验证。

**如何区分 IP 输出。** 优先查找文件名和定义都匹配的模型。没有同名模型时，再检查以 `_sim_netlist` 或 `_funcsim` 结尾的功能仿真网表。同一目录同名的 Verilog、VHDL 成对网表优先展示 Verilog，另一份列为关联文件。存在多个不同目录或版本时请手动选择。`_stub` 等综合桩只可查看，不能从依赖页直接加入。查找范围不含所有可能的厂商目录，文件超过 8 MiB 时不做自动候选索引。参见 [AMD UG896 的 IP 输出说明](https://docs.amd.com/r/2025.1-English/ug896-vivado-ip/Examining-Generated-Output-Products)。

**全局模块。** 在依赖页加入内含 `glbl` 的 Verilog 功能网表时，会勾选展开全局模块。XSim 使用网表里的定义，不再额外编译安装目录的 `glbl.v`。多份网表时，只在工具识别出相同的末尾 `GLBL` 保护块、块内有时间单位且内容一致时，才给后续相同网表单独传 `-d GLBL`。源码不变，编译顺序不变，分组和宏作用范围记录在日志及 `snapshot.json`。不同定义、混入手工全局模块或保护条件不明确时会停止，需核对输入版本。直接扫描源码时仍可能提示同名模块，请用 XSim 的 F7 检查实际展开。该处理只覆盖已列入的 Verilog 编译单元，无法推断所有条件宏、包含文件或加密模型。

静态结果按源码中的例化位置统计，没有展开 generate 的每一份硬件实例。宏、加密文件、VHDL 内部层次、库映射和初始化数据需要用仿真器确认。找到了同名原语或外层封装也可能缺少下层定义。

## 配置、运行与回归

**按 Ctrl+, 进入工程与仿真设置。** 选择设计顶层和仿真顶层。通常设计顶层有输入输出端口，仿真顶层是产生时钟和激励的无端口 Testbench。可以配置语言版本、超时、自动波形及是否隔离独立的测试平台。

- 选择参与编译的 .v / .sv，拖动调整顺序。package 建议放在引用文件前。未勾选文件保留在工程中。.vh / .svh 等用 include 引入。
- 宏和头文件目录按行填写，例如 `SIMULATION`、`DATA_WIDTH=8` 和 `rtl/include`。运行参数每行一个，例如 `+SEED=100`。直接双引号 include 优先定位到源文件所在目录和已配置目录。宏拼接的动态路径可能需要手工处理。
- 需要 `$readmemh`、`$readmemb` 或其他数据时，在“激励与数据”加入工程内的相对路径，例如 `vectors/input.hex`。运行时按相对位置复制。模型只写文件名时，可点“按文件名放入运行根目录”，或填写 `ip/ram/init.mif => init.mif`。右边也可以是 `vectors/init.mif`。相同目标不可对应多个输入。模拟器收到原始文件字节，本工具不转换初始化格式。网表中识别到的文件名仅供核对，实际所需数据以模型配置为准。
- 测试平台内的绝对路径不会重定向。仅运行可信任的 RTL 和测试平台，独立运行目录不能阻止任意外部文件操作。
- 文件夹模式忽略 .runs、.cache、.gen、.sim、.verilog-studio 等常见生成目录，防止重复编译历史副本。最多列出 8,000 个文件。文件超过 8 MiB 时跳过自动索引，编辑器单文件上限 16 MiB，语义检查单文件上限 32 MiB、总计 96 MiB。

| 操作 | 功能与证据 |
| --- | --- |
| Ctrl+F7 | 用 slang 在内存展开当前顶层，检查端口连接、位宽转换、未声明标识符等。包含未保存编辑，不写回源码，不运行仿真 |
| F7 | 保存后用所选引擎编译和展开，不执行测试激励 |
| F5 | 保存后在独立目录编译和运行。双击问题行定位，右键可生成该诊断的 AI 请求预览 |
| Shift+F5 | 停止当前任务，仿真超时也会终止运行进程 |
| Ctrl+Shift+R | 选择多个测试顶层进行批量回归，查看每项结论并导出 CSV |
| Ctrl+F5 | 依次用 Icarus 和 XSim 对同一顶层运行自检、记录 VCD，并核对两次输入清单和信号变化 |
| Ctrl+Alt+V | 核对本次清单所记载的源文件、头文件及设置，查看与编辑器或当前磁盘版本的逐行差异 |
| 运行记录 | 双击载入历史结果，右击打开目录、日志、VCD、对比当前波形、对比源码，或用当前配置重跑该顶层 |

推荐在自检测试末尾单行打印 `TEST_PASS` 或 `TEST_PASS 8 checks`。失败用 `TEST_FAIL` 或 `$fatal`，错误退出、`$error` 和失败标记优先。无明确通过标记时显示“结束 · 无自检结论”。普通模板不会自动给出通过结论。以实际测试覆盖范围判断通过的意义。

**交叉验证范围。** Icarus 已随 Windows 程序打包，XSim 依赖本机 Vivado。按物理时间换算到飞秒，在两侧同名信号的所有跳变时刻及端点核对最终值。优先比较直接顶层的信号，最多 128 根。没有顶层信号时使用默认显示信号。独立标出信号缺失、时长不同、输入快照不一致、未完成自检和首次差异。在交叉验证页点击引擎名可回到对应波形。该结果只覆盖选中信号、当前输入和仿真时间段。

**XPR 导入范围。** 只读解析活动设计、仿真、约束文件集及部分工程参数，不执行工程 Tcl，也不修改 XPR。导入后对源文件按保存仍会修改相应原文件。含 IP、BD、VHDL、加密核或外部仿真库的工程需要补足仿真模型和依赖。工具不会自动生成 IP 输出、执行综合实现或连接开发板。

### 复用回归方案

按 **Ctrl+Alt+R** 打开回归方案，先试用“帮助 → 打开替代模型与数据示例”。通过工程根目录的 `regression.json` 比较组合逻辑与查表行为模型。正常用例应通过，故障演练默认关闭。开启故障项后运行，核对首次失败和错误波形。可在“帮助 → 新建随机反压回归示例”中检查不同随机种子的握手行为。

每个用例可独立指定顶层、引擎、宏、激励参数、种子、替代文件和数据。按 **Ctrl+Shift+F5** 仅修改本次仿真输入。替代模型必须提供所需的同名模块。请复核端口、位宽、数据、复位极性、有效周期和延迟。使用行为模型得到的通过结论仅适用于该测试配置。基线比较和重试要使用可追溯的输入和报告。

### 处理实际 FPGA 工程

- **Ctrl+Alt+M** 生成 XSim 的模型和 IP 绑定建议。先检查来源文件、引用链、目标名称、逻辑库和初始化文件。存在同名候选时人工核对后采用。工具可撤回上一次应用的绑定。
- XSim 编译模式支持依据工程条目和后缀区分 Verilog 与 SystemVerilog。宽松语言检查会改变部分问题的严重性，只在确认需要与原工程脚本兼容后启用。展开优化和线程数默认沿用工程选择。
- 软件在 XSim 每个外部工具阶段放行前测量本机 CPU。利用率未低于 70% 时按顺序排队，采样不可用时继续等待。队列中的任务可以停止。日志记录放行时的数值。正在执行的阶段不会因为后续负载变化而被强行中止。
- **Ctrl+Alt+C** 做 RTL 跨时钟域结构检查。可从“帮助 → 打开双时钟握手示例”练习。核对多位总线、同步链、握手和复位。静态候选不能作为亚稳态、数据一致性或时序收敛的证明。
- **Ctrl+Alt+F8** 离线查看已有的实现报告，比较时序摘要、时钟组和路径。对比前核对器件、顶层、约束和实现阶段。“帮助 → 查看时序分析演示”使用随程序携带的示例报告，不会启动综合或生成比特流。

### XSim 混合语言模型

在已安装 Vivado 的电脑上，选择“帮助 → 打开 XSim 混合仿真示例”，按 F5。SystemVerilog 测试顶层 `tb_gated_word` 例化一个 VHDL-2008 门控模型。输出应有 `TEST_PASS 4 checks`。把波形进制切换成二进制，查看 `data_out` 在 1、6、11、16 ns 时的值，应依次为 `0000`、`1001`、`1XZ1`、`0000`。第三个值用于核实未知态和高阻态通过语言边界后的结果。

在 `tb_gated_word.sv` 第 15 行的 `.data_out(data_out)` 中，对左侧端口名按 F12 会跳到 VHDL 第 9 行。对括号内的信号按 F12 会回到 Verilog 本地声明。Shift+F12 列出声明、模型内用法和关联的具名连接。层次树和 Ctrl+T 也可以定位已配置的 VHDL 实体。双击下层波形信号可返回对应声明。VHDL 导航只识别常见实体、接口和同文件内的基本声明，复杂作用域、跨文件 architecture 和库绑定请结合仿真器复核。

1. 进入“运行 → XSim 模型和仿真库”。按依赖顺序添加 .vhd 或 .vhdl，先列包和公共定义。勾选 VHDL-2008 时列表内所有模型使用同一版本，统一编译到 `xil_defaultlib`。
2. 若 IP 依赖工程外的库，先核实该库在本机 XSim 中已映射，在设置中每行填一个逻辑库名。勾选全局仿真模块时，优先使用功能网表内嵌定义。未识别到内嵌定义时才从本机安装目录加载 `glbl.v`。EXE 不携带 Vivado 组件。
3. 保持 Verilog 或 SystemVerilog 测试顶层。用 F7 依次执行 xvlog、xvhdl 和 xelab，用 F5 运行 xsim。Ctrl+F7 仅分析 Verilog/SystemVerilog 部分，可能把 VHDL 实体报告为缺失模块。混合语言、额外库或 glbl 启用后不支持 Icarus 和双引擎核对。

不同版本支持的混合语言边界、数据类型和库映射各有约束。可参考 [AMD UG900 编译和仿真](https://docs.amd.com/r/2025.2-English/ug900-vivado-logic-simulation/Compiling-and-Simulating) 和 [AMD 混合语言绑定说明](https://adaptivesupport.amd.com/s/article/64050?language=en_US)。本工作区验收使用 Vivado 2020.1。

## 波形和测量

- Windows 构建对至少 1 MiB 的 VCD 优先使用 C++ 流式读取。组件缺失、版本不匹配或遇到不支持的文件格式时会使用内置读取器。缩小时相邻跳变可能合并为色带，同一像素里的未知态 X 优先于高阻态 Z 显示。颜色提示最少占一个像素，脉宽以放大后用 A/B 游标测出的时间差为准。导出、边沿跳转和波形比对均使用原始采样。
- **Ctrl+Alt+O** 分段打开大 VCD。选取信号和带单位的绝对时间段。保留起点之前每根信号的最后值，时间轴沿用原始时标。工具顺序扫描到所选区间，接近文件末尾时仍需等待。单个窗口最多选 12,000 根信号，受 300 万次变化和 96 MiB 数据预算限制。若超出，请缩小时段或减少信号。
- **Ctrl+Alt+Q** 查看无符号、补码或实数波形，设置小数位，测量最小值、最大值、均值和有效值。统计按信号值持续时间加权，未知时长单列。
- **Ctrl+Alt+N** 在游标处添加书签，**F6 / Shift+F6** 在书签之间跳转，**Ctrl+Shift+B** 管理书签。

XSim 的 VCD 可能只写到最后一次跳变。每次成功记录波形时，工具尝试读取 [XSim 当前仿真时间](https://docs.amd.com/r/2022.1-English/ug835-vivado-tcl-commands/current_time) 并把终点和波形文件摘要记录在同目录的 `result.json` 中。只有时间对齐、波形完整且摘要匹配才在查看和比对时延长末尾的稳定区间。原始 VCD 不会被改写，不添加跳变。单独打开没有相应记录的 VCD 时使用文件内的终点。

- 左键放置 A，右键放置 B，Esc 清 B，Ctrl+单击吸附邻近跳变。滚轮缩放时间，Shift+滚轮平移，Alt+滚轮调行高，中键拖动，Home 恢复全范围。方向键在选中信号的跳变之间移动。
- 在“信号”选择层次和显示信号。右击信号名可改变进制和顺序。双击信号名定位源码，编辑器内 Ctrl+Alt+W 反向定位同名信号。多个实例同名时可选择层次。
- Ctrl+Alt+F 按信号值、边沿或未知态查找。示例中搜索计数器 `3'd7` 应在 105 ns 命中。频率依据区间内相邻确定上升沿计算，非周期信号的平均间隔不能作为时钟规格。
- 波形菜单可保存或载入 .wave.json。复用信号、排序、进制、选中项、行高、缩放及 A/B 游标。重新仿真时按工程与顶层恢复显示。
- 导出区间 CSV 时，设置 B 可导出两个游标间的数据，无 B 则导出整段。输出端点和每个跳变时刻，`time_fs` 保留整数时间。最多 512 根、合计 65,536 位、100 万行与 256 MiB。数据按时间顺序排列，同一时刻保留该时刻最后记录值。
- 整份打开 VCD 时，内置查看器用于常见标量和向量，限 256 MiB 和 300 万次变化。截断波形不参与比对或区间导出。大工程优先在 Testbench 中限定记录范围。已定义导出任务的 Icarus 测试顶层沿用自身设置。可配置 Surfer 或 GTKWave 作为外部查看器。

## 逐拍检查 Valid / Ready 握手

用 **Ctrl+Alt+H** 或右击波形信号名进入。只读取已打开的完整 VCD，也适用于其他工具输出的同类波形。先在“信号”里选出时钟、复位和同一通道的接口。程序按名称和当前选中信号尝试预选，请核对层次、边沿和复位极性。可以只检查 Valid、Ready，也可指定一根数据总线和一根旁带信号，例如 Last 或 Keep。

### 在示例中定位一次反压故障

1. 打开“帮助 → 打开流接口握手示例”，按 F5。自检应显示 `TEST_PASS 9 checks`。按 Ctrl+Alt+H，选择 `clk` 的上升沿、低有效 `rst_n`、`m_valid`、`m_ready`、`m_data` 和 `m_last`。
2. 默认情况下，10 个上升沿里有 2 拍复位、2 拍空闲、3 拍反压和 3 拍传输。筛选“仅传输”可以读到 55 ns 的 0x31、65 ns 的 0x82、85 ns 的 0xE7。最后一拍 Last 为 1。
3. 在“运行 → 工程与仿真设置 → 激励与数据”的仿真运行参数里单独添加一行 `+BREAK_HOLD`。保存，再按 F5。按 Ctrl+Alt+E 定位首次失败，再按 Ctrl+Alt+H，检查上述输出通道。测试平台在 40～50 ns 翻转最低位，故意破坏保持关系。
4. 选择“定位时将接口信号置顶”，点“定位首处违例”。45 ns 和 55 ns 分别发生数据翻转和恢复，前一拍均处于反压。首次违例的上拍值 B 为 0x31，本拍值 A 为 0x30。两个游标分别在 34.999 ns 和 44.999 ns，显示上升沿前一个 VCD 时间步的值。
5. 改为仅传 `+BREAK_VALID` 可以复现 45 ns 的 Valid 提前撤销。去掉故障参数，保存并再次按 F5，恢复正常结果。演示开关仅位于测试平台。

### 结果解读

- **采样。** 上升沿只认 0 到 1，下降沿只认 1 到 0。对所选时钟边沿 t，采样使用 t 前一个 VCD 时间步，避免误读沿后非阻塞赋值。若刺激恰好和采样沿同时发生，VCD 无法恢复同一时刻内部的全部调度顺序。建议让测试激励避开采样沿。
- **保持。** 上拍 Valid=1 且 Ready=0 时，下一拍需保持 Valid=1 及选中数据和旁带不变，即使下一拍可以传输。复位有效时跳过，时钟失去确定状态后中断前后拍关联。X/Z 和拍间复位变化会提示疑点。同一总线即使含有 X/Z，其他已知位发生变化仍会给出违例。违例按拍计，同一拍可同时有违例和疑点。
- **范围。** 默认分析整个波形。勾选 A、B 区间后，包含端点处的时钟沿，允许向前读取一拍来核对首拍保持。无复位信号时按复位始终无效处理。时钟不定记录独立于有效边沿总数。该功能只检查所选通道的保持约定，不能证明传输内容、跨时钟域设计或完整总线协议符合要求。
- **显示和导出。** 候选列表取自波形面板，最多 2,048 根，单根数字信号上限 4,096 位。每个筛选项展示前 500 行，计数包含选定时段内的全部采样。CSV 按时间导出全部采样与时钟不定记录，含边沿和沿前取样时间、路径、四态数据和违例原因。最多 100 万行、256 MiB。

## AI 助手

进入“AI → 设置 API 与获取模型”。先选择服务，再填 API 平台密钥或勾选对应环境变量。点击“获取模型”，列表按该地址和当前凭据的接口返回结果建立，可输入部分名称搜索，也可手动填写精确模型 ID。选择文本模型和思考程度后点击“保存设置”。模型与思考程度也可在右侧面板随时切换。

| 服务 | 接口与模型发现 | 适用说明 |
| --- | --- | --- |
| OpenAI / ChatGPT | [模型列表](https://developers.openai.com/api/reference/resources/models/methods/list/) 和 [推理设置](https://developers.openai.com/api/docs/guides/reasoning) | 预置 Responses，也可切换 Chat Completions。分别使用 `reasoning.effort` 和 `reasoning_effort`。环境变量 `OPENAI_API_KEY` |
| Kimi / 月之暗面 | [模型列表](https://platform.kimi.com/docs/api/list-models) 和 [Chat 接口](https://platform.kimi.com/docs/api/chat) | 国内和国际站分开配置。按模型使用分档强度、`thinking.type` 开关或固定开启。`MOONSHOT_API_KEY` |
| DeepSeek | [模型列表](https://api-docs.deepseek.com/api/list-models/) 和 [思考模式](https://api-docs.deepseek.com/guides/thinking_mode/) | 按支持情况组合思考开关和强度。`DEEPSEEK_API_KEY` |
| Google Gemini | [OpenAI 兼容接口](https://ai.google.dev/gemini-api/docs/openai) | 解析模型名和分页，按已知模型系列或 API 提示选择档位。`GEMINI_API_KEY` |
| Claude | [模型与能力](https://platform.claude.com/docs/en/api/models/list) 和 [effort](https://platform.claude.com/docs/en/build-with-claude/effort) | 原生 Anthropic Messages，使用 `x-api-key`，读取模型能力和分页，按支持情况传 `output_config.effort`。`ANTHROPIC_API_KEY` |
| 通义千问 / 阿里云百炼 | [模型列表](https://help.aliyun.com/zh/model-studio/list-models) 和 [兼容接口](https://help.aliyun.com/zh/model-studio/qwen-api-via-openai-chat-completions) | 先填业务空间 ID 与地域，再填密钥。模型列表走独立分页地址。按模型使用 `enable_thinking` 或思考强度 |
| 自定义服务 | 可选 Chat Completions、Responses 或 Anthropic Messages | 填基础地址，去掉 /models、/messages、/chat/completions、/responses 等末端路径。可显式选择参数类型。支持回环地址上的本地兼容服务 |

**模型列表和思考程度是两件事。** 获取模型只查询该服务的模型接口。模型列表可能含图像、音频等非文本模型，也可能不提供推理档位。工具优先使用返回的能力信息，结合已知协议和模型家族选择可用参数。未知型号保留“模型默认”，此时不传强度字段。有些模型只能开或关，还有些固定开启。模型 ID 可见不保证账户有实际生成权限。实际模型、可用档位、计费、访问区域和支持的协议均以服务端为准。OpenAI 需要 [API 平台密钥](https://developers.openai.com/api/docs/quickstart)，请分别核对 API 额度与聊天产品订阅。

**先验证可用性。** “测试模型”使用当前地址、鉴权、模型、思考与流式选择，只提交一条固定消息“请只回复 OK”。不会附加编辑器、日志、工程路径或编码规则。此操作可能消耗额度。收到非 OK 正文时会单独提示。若测试时报参数错误，可选“模型默认”并检查服务商文档和模型权限。

点“选文件”从当前工程选择文件和行范围，最多 12 个片段。“会话”可选择本机保留的问答，“追问”引用上一轮完整对话及其前文。每轮预览时请核对实际要发出的内容和接收地址。已修改的附件需要重新预览。请求上限为 60,000 字符，本机对话在内存中最多保留 16 轮，合计至多 240,000 字符。可在面板中一键清空。

### 提交前能看到什么

| 动作 | 进入预览的内容 |
| --- | --- |
| Alt+反斜杠 | 当前光标前最多 7,500 个字符、后最多 4,000 个字符及所选范围 |
| Ctrl+Alt+空格 | 无选区时快捷补全，限当前光标前 2,600 字符、后 1,000 字符和固定提示。不会另附文件名、日志、手填问题或子模块 |
| Ctrl+Alt+D 排查 Bug | 有选区时用选区，无选区时用当前文件。可选附带直属子模块 |
| Ctrl+Alt+L 分析日志 | 在排查预览上附加最近运行日志尾部，最多 9,000 个字符 |
| 问题表右键排查 | 问题信息和附近最多 49 行源码。没有可定位文件时仅预览该条诊断 |
| Ctrl+Alt+Y 波形分析 | A、B 之间当前显示信号的端点和跳变数据，可同时提供选区。限 16 根、合计 4,096 位、128 行、28,000 个字符 |
| Ctrl+Alt+B 自检平台 | 当前设计模块、预期测试顶层名和手填协议约束。预览通过后创建独立 .sv 文件，人工复核后再运行 |
| 修复选区、解释代码、自定义提问 | 修复必须先选中目标。自定义提问默认只附加选区 |

1. 常规模式下用快捷键打开“发送预览”。可删减不需要的代码、日志、路径或业务数据。“编码规则”中的系统指示会一同发送。普通编辑、静态分析、仿真、预览不会调用第三方模型。
2. 点“发送请求”或在预览内按 Ctrl+Enter 才提交。可停止请求。流式连接异常中断、明确截断或回答不完整时禁用自动应用。若代理只支持 JSON，可关闭流式开关再试。
3. 无选区补全在光标附近展示，Tab 接受、Esc 取消。也可“查看差异”，编辑建议后确认。文件已切换、关闭或内容已变更时拒绝套用旧建议。Ctrl+Z 可撤销编辑。明确选择“应用、保存并仿真”会执行保存和仿真。
4. AI 生成的测试和修改需要人工核对。程序会检查自检平台的顶层名、设计实例、自检标记及部分高风险操作。静态筛查存在局限，特别要确认期望值来源、复位时序、握手协议和文件操作。

密钥默认仅在本次会话使用。可选用 Windows 当前用户 DPAPI 保存，密文与服务和基础地址关联。修改自定义地址或凭据后重新获取模型。环境变量仅适用于对应官方基础地址。子仿真器和外部工具启动时会移除已知服务密钥变量。禁止远程明文 HTTP，允许 localhost、127.0.0.1 或 ::1 连接本机服务。请求不跟随重定向。工具会检查预览中是否包含已配置的密钥，无法代替用户对项目保密范围的判断。不要提交受限源代码、无关企业信息或密钥。

### 快捷补全和本地预检

**快捷补全**　光标放在工程源文件中，按 Ctrl+Alt+空格。确认地址、模型、档位和要发送的片段后再点“发送本次补全”。若勾选跳过重复预览，下次按快捷键或选择该菜单会直接提交。只对当前工程目录内已列入工程的源文件、当前模型和本次会话生效。点击状态栏“快捷补全”或“AI → 恢复快捷补全预览”可立即取消。切换工程、修改服务、模型、凭据或思考档位后需重新预览。普通打字不会触发请求。按 Esc 可停止请求或放弃候选。想编辑上下文时请使用 Alt+反斜杠。

下图由本机模拟接口返回固定示例。`dout` 和 `din` 在当前计数器中没有声明，可以按 Esc 放弃这条建议。实际使用中，先核对信号、时序和相关状态，再决定是否按 Tab 接受。

**本地预检**　对补全或修复点“查看差异 → 本地预检”。工具把当前打开的代码、未保存的头文件和候选替换放在内存中，按当前顶层比较前后语义诊断和当前文件的规范提示。相同文件、类别、来源和消息按出现次数配对，避免插入空行后把旧诊断当成新增。未再报告的诊断不一定已修复，严重语法错误可能让后续分析中断。调整建议后旧预检会失效，可再次检查。改动了 include 的建议需先人工核对。AI 生成的测试平台也能在新建文件前用候选顶层预检。全过程不写工程文件、不调用模型、不运行仿真。

### 接口异常排查

- HTTP 401、403 时检查对应站点和账号的 API Key、模型授权。429 时核对速率和额度。
- HTTP 400 时检查所选模型对当前协议和思考参数的支持。先选“模型默认”并关闭流式，有助于区分参数问题和代理流式兼容问题。
- 获取列表失败时核对基础地址和代理路径。若服务不提供模型发现接口，手工填写服务商提供的模型 ID。请勿把密钥放入 URL。
- 本工程使用本机 HTTP 服务验证请求路径、认证头、分档字段、分页、流式和非流式解析、错误提示及建议应用。未拿真实第三方账户进行扣费请求，无法验证具体账户的额度和模型权限。

## 命令行和自动回归

### 检查跨时钟域、时序和模型

`--cdc OUTPUT` 从设计顶层分析 RTL 跨时钟域结构。`--timing OUTPUT` 改为读取报告文件或实现目录，可加 `--previous` 指定对比文件，或重复传入 `--include-report` 补充资源、DRC、方法学和 CDC 报告。`--plan-xsim JSON` 结合工程和可选的单个顶层生成模型建议。以上是独立命令，都不会启动 Vivado 仿真或实现。模型建议返回码为 3 时查看 JSON 内的 `review` 字段。例如，本机未配置 Vivado 库时，即使所有 RTL 都已找到，库映射也仍需核对。

### 执行多用例回归

以下 PowerShell 示例都在本手册所在目录执行。桌面版进程需等待退出，然后再读结果。测试工程和输出目录建议分别指定。

```powershell
$exe = (Resolve-Path -LiteralPath '.\dist\VerilogStudio\VerilogStudio.exe').Path
$arguments = '"examples\gray_variants" --batch "outputs\gray" --suite "examples\gray_variants\regression.json"'
$job = Start-Process -FilePath $exe -WindowStyle Hidden -ArgumentList $arguments -PassThru -Wait
$job.ExitCode
$index = Get-Content -Raw -Encoding UTF8 -LiteralPath 'outputs\gray\latest.json' | ConvertFrom-Json
Get-Content -Raw -Encoding UTF8 -LiteralPath $index.report | ConvertFrom-Json
```

回归方案输出目录中的 `latest.json` 指向本次的 JSON、CSV、HTML 和 JUnit 报告。`--only` 按用例全名选择，可重复指定。`--retry-from` 从旧的 summary.json 选择失败或未完成的用例。`--baseline` 传入旧结果做对照。用例的顶层、种子、仿真器与输入文件由方案指定。

### 只做静态体检

```powershell
$exe = (Resolve-Path -LiteralPath '.\dist\VerilogStudio\VerilogStudio.exe').Path
$argsForAudit = '"examples\pulse_counter" --audit "outputs\first audit" --top tb_pulse_counter'
$job = Start-Process -FilePath $exe -WindowStyle Hidden -ArgumentList $argsForAudit -PassThru -Wait
$job.ExitCode
Get-Content -Raw -Encoding UTF8 -LiteralPath 'outputs\first audit\audit.json' | ConvertFrom-Json
```

`--audit` 可搭配单个 `--top` 和可选的 `--xsim-prj "路径"`。仅用磁盘内容，不保存工程或运行仿真。写出 `audit.html`、`audit.json`、`dependencies.csv`、`xsim-paths.csv`。出现同名报告时保留原文件。体检返回码 0 表示检查完成且没有列出的待核对项，3 表示已生成报告但有待核对项，2 表示参数、输入或输出错误。静态体检没有验证行为或时序。

### 运行仿真

以下示例以本地程序和随附的示例目录为准。Windows 桌面程序可能没有标准输出，请等待进程退出并读取报告。

```powershell
$exe = (Resolve-Path -LiteralPath '.\dist\VerilogStudio\VerilogStudio.exe').Path
$project = (Resolve-Path -LiteralPath '.\examples\pulse_counter').Path
$output = Join-Path (Get-Location) 'outputs\my regression'
$arguments = '"{0}" --batch "{1}" --all-tests --backend Icarus --timeout 120' -f $project, $output
$process = Start-Process -FilePath $exe -ArgumentList $arguments -WindowStyle Hidden -PassThru -Wait
$process.ExitCode
Get-Content -Raw -Encoding UTF8 -LiteralPath (Join-Path $output 'summary.json') | ConvertFrom-Json
```

| 参数 | 用途 |
| --- | --- |
| 工程位置 | 文件夹、.xpr、.f、.flist 或 .filelist 的路径。仅运行可信项目 |
| `--batch OUTPUT` | 无界面运行，所有结果写入指定目录 |
| `--top tb_name` | 可重复指定多个顶层。与 `--all-tests` 互斥。不指定时使用工程设置或自动选择 |
| `--all-tests` | 运行识别到的独立测试顶层 |
| `--backend Icarus`、`--backend XSim`、`--backend both` | 单引擎、Vivado 或双引擎加波形比对 |
| `--check` | 只编译和展开。配合 both 分别检查，不生成对照波形 |
| `--timeout 120` | 每个顶层每个引擎的运行时限，单位秒，范围 1～86,400 |
| `--define NAME=VALUE`、`--plusarg +SEED=101` | 当次运行的宏和参数，可重复。不会写到项目配置 |
| `--data "ip/ram/init.mif => init.mif"` | 追加本次运行的数据文件或路径映射，可重复。包含空格或映射符时，请把整个参数放在引号中 |
| `--vhdl models/part.vhd`、`--vhdl-2008` | 本次运行添加 VHDL 模型（按顺序，可重复）及选择 2008 语法。路径基于工程目录。请指定 `--backend XSim` |
| `--xsim-lib 库名`、`--glbl` | 追加已映射库（可重复），或展开全局根模块。优先使用已加入的功能网表中的定义 |
| `--substitute "rtl/gray_encoder.v => sim/gray_model.v"` | 只为本次批处理替代同名模块实现。需要的数据另传 `--data "vectors/gray.hex => gray.hex"`，路径相对工程 |
| `--auto-models` | 配合 `--backend XSim` 采用本次模型建议。先用 `--plan-xsim` 核对，不修改原工程 |
| `--xsim-relax`、`--xsim-opt 0`、`--xsim-mt 1` | 可选宽松检查、展开优化等级 0～3 和子编译线程数 0～64。线程数 0 表示自动，1 表示关闭并行。默认沿用工程配置 |

**返回码**　0 表示全部自检通过或本次仅检查成功。1 表示运行失败、超时或波形有差异。2 表示参数、输入、输出目录或环境错误。3 表示缺少明确自检或交叉验证范围不完整。130 表示命令行进程接收到键盘中断。参数解析阶段退出或目录不可写时可能没有新报告，请同时核对退出码、`started` 和 `session`。

`OUTPUT/summary.json` 指向最新结果，`OUTPUT/.verilog-studio/batch/<session>/summary.json` 保留各次记录。程序拒绝覆盖不属于它的同名报告。字段包括顶层、引擎、耗时、状态、首条自检信息、首错飞秒时间、日志、波形、输入清单和可选双引擎对比。

## 文件位置和复现

- 桌面工程配置位于 `.verilog-studio/folder/project.json` 或 `.verilog-studio/<XPR主文件名>/project.json`。运行在对应的 `runs/<时间和随机标识>/` 下，包含 `run.log`、`result.json`、`snapshot.json`、编译副本、可选 `wave.vcd` 和 `crosscheck.json`。请将这些包含源码和激励的运行记录纳入保密与容量管理。
- 运行快照使用 UTF-8 和 LF，短英文文件名供仿真器读取，原路径与内容摘要保存在清单。字面量 include 路径被重写时另存原始文本以便对比。历史核对只覆盖清单中的源码与设置。外部运行库、动态构造文件名、实时外设和未纳入工程的数据不包含在保证范围内。
- 界面设置、最近项目、示例副本、工具路径、波形视图和服务配置默认在 `%LOCALAPPDATA%\VerilogStudio`。环境变量 `VERILOG_STUDIO_HOME` 可指定独立配置目录。请避免将配置目录和私有工程运行目录打入共享压缩包。
- 在“工具 → 工具路径”指定 Icarus 或 Vivado 的 **bin** 目录，可单独指定波形查看器和 pcb2xdc 的可执行文件。F1 查看快捷键，“帮助 → 关于 Verilog Studio”查看实际检测路径。

[第三方组件及许可文本](THIRD_PARTY.md) 列出了随包组件、外部依赖和上游出处。

### 编辑区的文件保护

- 中文、表情、不换行空格以及 Unicode 行分隔符和段落分隔符在编辑、双栏同步和撤销时按原字符保留。可从右下角切换到经典编辑器。
- 状态栏显示文件编码和换行方式。若显示“混合 · CRLF”，说明原文件含多种换行符，新增行默认采用 CRLF。换行数量不变时按原来的行号保留各行结尾。增加或删除行时优先保留前后未变的行。重复行、多处大范围移动或删除后重新输入时，无法唯一确定每个分隔符的原位置。另存为使用 UTF-8。
- 保存时，先确认编辑器已同步最后一笔输入。文件被外部改动或持续占用时会保留草稿，核对后可选择合并或另存。

### 开发者构建

员工只需解压 `dist/员工版/VerilogStudio-2.2.0-win64.zip`。请勿共享整个开发目录或整个 dist 目录，旧版存档可能包含源码。离线启动不需要激活、联网、密码或绑定机器。当前构建会将工作台自研 Python 模块编译为 x64 原生扩展，打包时核对清单与哈希。它增加还原实现的难度，仍可被分析。启动引导、第三方运行时、压缩后的前端资源、示例以及用户另存的设计文件均不在此保护范围。

本机开发使用 Windows x64、Python 3.12.10、Node.js 和 npm、Visual Studio 的 MSVC x64 工具和 Windows SDK。可使用已初始化的 x64 开发者终端，或由 vswhere 查找已安装的 C++ 工具。必要时将环境变量 `VS_VCVARS64` 指向 vcvars64.bat。将 iverilog.exe 加入 PATH 或将 `IVERILOG_ROOT` 指向带有 bin 和 lib/ivl 的安装目录。XSim 仅在相应测试需要。

在工程根目录及独立 Python 环境中执行以下命令。首次准备依赖可能需要访问上游，后续构建只核对锁定的依赖。Microsoft.Web.WebView2 SDK 固定为 1.0.4443.33。运行时使用机器上的 WebView2 Runtime，离线编辑资源由项目构建。

```powershell
python -m pip install -r requirements.txt
python -m pip install --target .deps/build-tools Cython==3.3.2
python tools/prepare_editor.py
python tools/prepare_editor.py --verify
node web/build.mjs
python tools/native_build.py
python run_studio.py --demo
```

`.\build.ps1` 默认只生成目录版。构建脚本核对编辑器依赖，生成本地资源、原生模块和图标，并检查程序和运行组件。传入 `-Destination outputs/candidate` 可在独立目录中生成候选版。修改 web 资源后请重新运行 `node web/build.mjs`。更改程序或组件后要对新构建重新验收。

需要独立的单文件程序时，运行 `.\build.ps1 -SingleFile -Destination outputs/single`。单文件版启动时会先解包。对它单独执行验收时，请将命令中的程序改为对应的 EXE，并给打包和解压验证命令都加上 `--single-file`。

### 复核构建

如果正在用电脑工作，可以先运行 `python tools/verify_background.py outputs/desktop-220 --full`。此命令为目录构建创建独立的 Windows 测试桌面，先验证子进程的桌面归属，再在示例中检查首次输入、撤销、四边四角、编辑区、嵌套拖动和中英文界面。省略 `--full` 可只检查打包程序的输入与八方向拖动。用 `--dist` 指定候选构建目录。成功时结果在输出目录的 `background.json` 中。每轮使用新目录，隔离失败会停止。后台桌面仍占用计算资源，不能据此推算物理显示器帧率。

下方是分项复核及打包步骤。直接运行其中的图形测试命令会在当前桌面打开窗口。

下列命令使用新的验收目录，假设待验证文件是 `dist/VerilogStudio/VerilogStudio.exe`。桌面用例会打开临时示例并自动关闭。本组验收只使用本地功能，不连接模型服务。请在可交互的 Windows 会话中进行桌面验证。命令行验证与桌面验证依次进行，启用 XSim 时等待 CPU 放行。仅在开发阶段可去掉 `--xsim` 做快速检查。制作完整员工包时需要两份包含 XSim 结果的报告及同一版本的其余记录。

```powershell
$env:PYTHONUTF8 = '1'
New-Item -ItemType Directory -Force outputs/acceptance
python tools/verify_local.py outputs/acceptance/source.log
python tools/verify_local.py outputs/acceptance/compiled.log --native
python tools/verify_native.py outputs/acceptance/editor --editor
python tools/verify_native.py outputs/acceptance/resize --resize
python tools/verify_native.py outputs/acceptance/loop --resize-loop
$exeDigest = (Get-FileHash -LiteralPath dist/VerilogStudio/VerilogStudio.exe -Algorithm SHA256).Hash
python tools/verify_exe_resize.py outputs/acceptance/frozen dist/VerilogStudio/VerilogStudio.exe $exeDigest
python -m tests.verify_app outputs/acceptance/gui --exe dist/VerilogStudio/VerilogStudio.exe --xsim --local-only
python -m tests.verify_batch outputs/acceptance/cli --exe dist/VerilogStudio/VerilogStudio.exe --xsim --xsim-timeout 600
python tools/package_release.py outputs/acceptance/gui outputs/acceptance/cli outputs/acceptance/source.log outputs/acceptance/compiled.log outputs/acceptance/editor/integrated.json --resize outputs/acceptance/resize/resize.json --resize-loop outputs/acceptance/loop/modal.json --exe-resize outputs/acceptance/frozen/exe_resize.json
python tools/verify_portable.py outputs/acceptance/portable --local-only
python tools/verify_exe_resize.py outputs/acceptance/typing dist/VerilogStudio/VerilogStudio.exe $exeDigest --typing
```

`--resize` 是 Windows 桌面边框拖动回归。它只改变自身测试窗口，测量 304 次尺寸变化的主线程处理时延，覆盖单栏、分栏、密集波形、取消、恢复和隐藏后同步，记录到 `resize.json`。该计时不包含屏幕合成延迟，不能直接作为刷新率。若要复测高 DPI，可为单次测试进程指定 `QT_SCALE_FACTOR`，并换用新的输出目录。

`--resize-loop` 在 Windows 窗口消息循环中检查单栏、双栏、密集波形的实际预览更新。另外会连续发送 73 次快速变更，检查 12 个折返点及松手时的最终尺寸，并在首次调整前和等待绘制时各模拟一次焦点变化。`verify_exe_resize.py` 另建独立示例并启动最终 EXE，按窗口标题和进程路径核实归属，改变测试窗口的尺寸并核对原生编辑区是否跟随。测试不移动系统鼠标。需要验证四边四角时，可另选空目录运行 `python tools/verify_exe_resize.py outputs/acceptance/edges125 dist/VerilogStudio/VerilogStudio.exe $exeDigest --all-edges --scale 1.25`。可用比例为 1、1.25、1.5 或 2。脚本按可用窗口尺寸分配步长，避免连续多步撞上最小高度。打包时可以同时传入这三份结果，工具会先比对原生模块清单、编辑资源和 EXE 指纹，防止混用不同候选版的记录。

长期操作测试可在构建后运行 `python -m tests.verify_session outputs/session-zh --lang zh --rounds 200`。换用新的目录和 `--lang en` 可复测英文版。脚本只使用独立示例，反复打开标签、拆分编辑区、输入与撤销、拖动边框、切换视图并核对波形边沿。每十轮记录工作台主进程的内存和窗口资源，不含 WebView2 子进程。

生成独立候选版时，给 `package_release.py` 和 `verify_portable.py` 传入相同的 `--dist` 项目子目录。请保留构建时生成的 `runtime-files.json`，桌面、批处理和缩放测试都会核对目录版运行组件。任何组件发生变化后旧测试记录都不能用于打包。

用 `--startup` 只测到工程窗口和编辑区可见。用 `--typing` 在一份全新示例里记录首次输入、Monaco 接手、再次输入和撤销还原的时间。`first_edit` 表示首次输入已写入文档，`input` 表示 Monaco 输入已同步到文档。测试不使用日常工作目录，也不需要模型服务。两种测试的示例路径和打开方式不同，请分别比较同一测试的多轮结果。

以上流程只验证本地功能。源码与编译后测试共用同一份清单，预设不包含第三方服务交互。工具生成的日志为 UTF-8。测试通过后，工具以显式清单生成员工包，回读校验文件内容，更新截图、快速开始、验证摘要及校验和。后续仅交付 `dist/员工版` 中本版本的压缩包。
