# Verilog Studio 2.1.1

[简体中文使用说明](README.md) · [English guide](README.en.md) · [GPL-3.0-only](LICENSE)

## 简体中文

- 拖动边框时合并连续的尺寸变更。双栏编辑器按最新位置更新，密集波形在停下后精确重画。拖动期间保留 A/B 游标和未保存的编辑。窗口刚获得焦点时也会继续更新预览。
- 首次打开会为标题栏和任务栏留出空间。高缩放桌面优先保留代码区，Monaco 会补偿应用缩放与系统缩放之间的差值。宽度稳定后再切换缩略图。
- 工程索引不变时复用模块补全信息，减少重复排序和编辑器消息。打开文档后会及时取消等待计时器。
- 在 Windows 上按[手册](MANUAL.md)构建后，运行下方命令检查普通调整、原生拖动循环和连续快速拖动。计时从提交窗口尺寸开始，到应用绘制完预览为止，不代表显示器帧率。

## English

- Rapid border drags coalesce pending sizes. Both editor panes track the latest layout. Dense waveforms redraw at full precision after the drag, preserving A/B cursors and unsaved edits. Receiving focus during the first resize no longer stops the preview.
- The initial window accounts for the title bar and taskbar. Compact desktops leave more room for code. Monaco accounts for the difference between application and system scaling. The minimap waits for a stable width before toggling.
- Reuse module completions while the project index is unchanged, skip redundant sorts and editor messages, and cancel document timers as soon as the editor is ready.
- After a [Windows build](MANUAL.md), run these checks for regular resizing, the native sizing loop and bursts of changes. Timings measure how long the app takes to paint a preview after a size request. They do not measure screen refresh rate.

```powershell
python tools/verify_native.py outputs/resize-211 --resize
python tools/verify_native.py outputs/loop-211 --resize-loop
python -m tests.verify_session outputs/session-211 --lang en --rounds 200
```

# Verilog Studio 2.1.0

[简体中文使用说明](README.md) · [English guide](README.en.md) · [GPL-3.0-only](LICENSE)

## 简体中文

![联调窗口](docs/media/workspace-zh.png)

- **中英文工作台**覆盖菜单、Monaco、快速打开、波形测量、仿真设置、AI 预览和 F1 帮助。用「视图 → Language / 语言」保存偏好，或用 `--lang en` 和 `--lang zh` 选择单次启动语言。
- **快速打开**支持文件、行列、模块、本页信号和命令。Ctrl+Enter 在另一栏打开，Alt+方向键前后跳转。
- **代码、联调、波形**三种视图保留文档和波形游标。用 F11 和 Shift+F11 切换。
- **大工程响应**改为展开模块时再创建信号节点，隐藏的大纲不会在每次编辑时重建。
- **密集波形**会保留短暂的 X/Z 提示。Windows 大文件读取支持 C++ 加速。Ctrl+Alt+O 按信号和时间区间加载。
- **两种 Windows 构建**使用相同的原生模块。目录版直接加载运行组件，单文件版便于携带。
- **可选 AI**保留服务端模型发现、按能力调整思考程度、补全、问题定位和差异预览。服务适配器使用离线模拟数据验证。

### 验证一次进位

运行 `examples/pulse_counter` 的 `tb_pulse_counter`，按 F5。检查 `TEST_PASS 8 checks`，再把 A/B 游标放到 115 ns 和 125 ns。两者之间 `carry` 为高，脉宽 10 ns。用浏览器打开 `docs/index.html` 可以操作相同的参考波形。

### 适用范围

本次为源码发布。Icarus、Vivado 与 WebView2 Runtime 均由使用者的开发环境提供。VHDL 作为 XSim 的混合语言模型使用。外部工具的输出和源文件不随界面翻译。第三方服务的可用模型和参数取决于用户配置及服务端支持。

## English

![Debug workspace](docs/media/workspace-en.png)

- **English and Simplified Chinese** are available in the workbench, Monaco, Quick Open, waveform measurement, simulator settings, AI previews and F1 help. Set the preference under View → Language / 语言 or use `--lang en` or `--lang zh` for one launch.
- **Quick Open** navigates files, lines, columns, modules, local symbols and commands. Press Ctrl+Enter to open the result in the other editor group. Use Alt+Left and Alt+Right to navigate history.
- **Code, Debug and Wave** layouts preserve open documents and waveform cursors. Press F11 or Shift+F11 to toggle focus.
- **Large projects** populate signal nodes on expansion. Editing no longer rebuilds a hidden outline.
- **Dense waveforms** preserve brief X/Z indicators. Windows builds include a C++ reader for large files. Press Ctrl+Alt+O to select signals and a time range.
- **Two Windows builds** share the same native modules. The directory build loads its runtime in place. The single-file build is convenient to carry.
- **Optional AI** includes model discovery, capability-aware reasoning controls, completion, diagnostic review and diff previews. Provider adapters were tested against offline fixtures.

### Reproduce a carry pulse

Run `tb_pulse_counter` in `examples/pulse_counter` with F5. Look for `TEST_PASS 8 checks` and place the two cursors at 115 and 125 ns. The 10 ns interval is the full high pulse of `carry`. Open `docs/en.html` in a browser to try the same reference waveform.

### Scope

This is a source release. Install Icarus, Vivado and WebView2 Runtime locally as required by your workflow. VHDL models use XSim mixed-language simulation. External logs and source files retain their original language. Provider settings and account access determine the available models and parameters.
