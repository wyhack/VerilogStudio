<p align="center">
  <img src="docs/media/logo.svg" width="68" alt="Verilog Studio">
</p>
<h1 align="center">Verilog Studio</h1>
<p align="center"><strong>把 RTL、测试平台和波形放在同一个窗口。</strong></p>
<p align="center">
  <strong><a href="https://wyhack.github.io/VerilogStudio/#scope">在线测量 10 ns 进位脉冲</a></strong>　·　<a href="https://github.com/wyhack/VerilogStudio/releases/tag/v2.2.0">获取 v2.2.0 源码</a>
</p>
<p align="center">
  简体中文 · <a href="README.en.md">English</a>　|　<a href="assets/guide.md">快速上手</a> · <a href="MANUAL.md">使用手册</a> · <a href="CHANGELOG.md">版本说明</a> · <a href="LICENSE">GPL-3.0-only</a>
</p>

![Verilog Studio 中文界面，计数器仿真通过，A 和 B 游标标出 10 ns 进位脉冲](docs/media/workspace-zh.png)

**Verilog Studio 2.2.0** 面向 Windows x64，支持 Verilog 和 SystemVerilog 工程。用 Icarus 运行本地自检，用 Vivado XSim 验证混合语言设计。可以从问题列表跳到源文件，也能从第一处失败定位到波形。日常编辑、仿真和测量均可离线进行。

**2.2.0 的变化**　Windows 默认构建为目录版，启动时直接加载本地组件。看到右下角的「可编辑」就能输入。Monaco 就绪后会保留输入内容和光标。AI 助手在首次使用时加载。拖动窗口边框时，即使打开了查找栏或 AI 侧栏，也会保留编辑区和波形预览。[查看改动和复测方法](CHANGELOG.md)

[双栏编辑截图](docs/media/split-zh.png) · [AI 上下文预览](docs/media/assistant-zh.png) · [示例工程](examples) · [交互式发布页源码](docs/index.html)

## 先跑一次仿真

准备 Windows x64、64 位 Python 3.12 和 Icarus Verilog。请确认 PowerShell 能找到 `iverilog` 和 `vvp`。下载并解压源码，在项目根目录运行下面的命令。首次安装依赖需要联网或本地安装源。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe run_studio.py --demo --lang zh
```

基础源码版使用经典编辑器。要启用截图中的 Monaco，请按下文构建本地组件。**界面语言**可在 **视图 → Language / 语言** 中选择简体中文或 English，重新打开程序后生效。`--lang en` 和 `--lang zh` 仅覆盖本次启动。源文件、用户注释和外部工具的原始输出保持原文。

1. 示例工程会打开一份可编辑的计数器副本。初始波形是参考数据。选中 `tb_pulse_counter` 和 **Icarus**，按 **F7** 检查，再按 **F5** 运行。
2. 输出中应出现 `TEST_PASS 8 checks`。只有进程正常退出、没有明确自检标记时，结果会保留为未确认。
3. 在波形中将 A、B 游标放在 `115 ns` 和 `125 ns`。计数器从 7 回零时，`carry` 拉高一个时钟周期。把 A 移到 `120 ns` 应读到 `count=0`、`carry=1`。

在浏览器中打开本地 `docs/index.html` 或 `docs/en.html`，可直接拖动游标读同一份[参考波形](assets/reference.vcd)。网页演示使用预先记录的数据。

## 日常工作

| 任务 | 操作 |
| --- | --- |
| 导入工程 | 打开文件夹、Vivado `.xpr` 或 `.f` 清单。查看编译顺序、宏、头文件、仿真顶层、IP 依赖和缺失文件。 |
| 写 RTL | 使用双栏、端口与参数补全、例化生成、测试平台生成、定义跳转、语义检查、历史和草稿恢复。 |
| 快速定位 | **Ctrl+P** 搜文件，输入 `tb_pulse_counter.v:17:5` 跳到行列。`#` 查模块，`@` 查本页符号，`>` 查命令。**Ctrl+Enter** 在另一栏打开，**Alt+← / →** 后退和前进。 |
| 调试 | **F11** 专注代码，**Shift+F11** 专注波形，再按一次恢复联调布局。用 A/B 游标、边沿搜索、时间书签和 Valid/Ready 检查定位异常。 |
| 对照和回归 | **Ctrl+F5** 顺序运行 Icarus 和 XSim，对比共有信号。按用例批量运行、重试失败项、比较基线并导出 HTML、CSV 和 JUnit。 |
| 分析工程 | 静态检查 RTL 跨时钟域路径、依赖、仿真模型和已有 Vivado 时序报告。对未解析的黑盒和约束仍需在工程工具中核实。 |

**大波形**　按 **Ctrl+Alt+O** 选信号和绝对时间区间。整份 VCD 的上限为 256 MiB 和 300 万次变化。Windows 构建对至少 1 MiB 的 VCD 优先使用 C++ 读取组件。没有该组件时仍可直接运行源码。缩小波形时，密集跳变会合并显示，短暂的 `X` 和 `Z` 保留颜色提示。放大后可用游标核对实际时间和数值。

[五个示例](examples)包括脉冲计数器、流式握手与故障注入、Gray 编码回归、时钟域桥、SystemVerilog 与 VHDL 混合仿真。XSim 和厂商库依赖本机安装的 Vivado。工作台对 Vivado 仿真阶段排队，整机 CPU 采样低于 70% 才放行队首任务。

## 可选 AI 助手

在 **AI** 菜单中配置自己的服务。提供 OpenAI / ChatGPT、Kimi、DeepSeek、Gemini、Claude、通义千问和兼容接口。可向所选服务查询可用模型、筛选或手动输入模型名。思考档位按模型能力提供，能力未知时可使用模型默认值。

- **Ctrl+Alt+Space** 请求补全，**Ctrl+Alt+D** 排查代码，**Ctrl+Alt+L** 辅助分析仿真输出。先核对预览范围和附件，再决定是否发送。
- 建议可查看差异、做本地预检、再重新仿真。模型回答本身不能证明 RTL 正确。
- 仓库只提供通用接口和离线模拟测试。每位使用者自行配置服务。外部请求可能产生费用，也可能将选定代码发送给服务商。请遵守所在组织的数据规则。
- 提交问题时请使用最小示例。不要提交凭据、个人配置、私有设计、运行目录、历史记录或完整日志。

## 命令行

在根目录执行。每次指定新的输出目录。第二条命令会按计划运行多组测试。

```powershell
.\.venv\Scripts\python.exe run_studio.py examples/pulse_counter --lang zh --batch outputs/pulse-01 --top tb_pulse_counter --backend Icarus
.\.venv\Scripts\python.exe run_studio.py examples/gray_variants --lang zh --batch outputs/gray-01 --suite examples/gray_variants/regression.json
.\.venv\Scripts\python.exe run_studio.py --help
```

## 构建 Monaco 和 Windows 程序

安装 Node.js 与 npm、Visual Studio C++ x64 构建工具、Windows SDK 和 WebView2 Runtime。需要能从 PATH 找到 Icarus，或把 `IVERILOG_ROOT` 指向含 `bin` 和 `lib/ivl` 的目录。下面的命令接续前面的 Python 环境，在当前 PowerShell 窗口执行。

```powershell
$env:Path = "$PWD\.venv\Scripts;$env:Path"
python -m pip install --target .deps/build-tools Cython==3.3.2
python tools/prepare_editor.py
.\build.ps1
```

默认构建生成 `dist/VerilogStudio/`。双击其中的 `VerilogStudio.exe`，保留相邻的 `_internal`。移动或更新时请先关闭程序，再整体替换文件夹。需要桌面入口时，可以为 EXE 创建快捷方式。需要单文件构建时，运行 `.\build.ps1 -SingleFile -Destination outputs/single`。

构建脚本会核对编辑器依赖，在本机生成 [Monaco Editor](https://github.com/microsoft/monaco-editor) 资源和原生组件。缺少 WebView2 时可使用经典编辑器。工作台没有 VS Code 扩展宿主。

## 验证与贡献

```powershell
python tools/verify_local.py outputs/check-source.log
python tools/verify_local.py outputs/check-native.log --native
```

第二条命令要求已完成本地构建。要在使用电脑的同时测试目录版，运行 `python tools/verify_background.py outputs/desktop-220 --full`。脚本在独立的 Windows 桌面上验证输入、撤销、缩放和中英文工作台。无法隔离时会停止。重复运行请换一个新目录。

桌面验收和双引擎测试见[使用手册](MANUAL.md)。运行仿真前请确认工程和测试平台来源可信。提交改动时请附最小复现、预期行为和验证方法。界面文案变更请同时更新中英文并检查两种布局。

项目自研代码按 [GPL-3.0-only](LICENSE) 发布。第三方组件各自的版权和许可见[组件清单](THIRD_PARTY.md)。仓库提供源码与构建步骤，未包含个人配置、预编译 Windows 包或 Vivado。
