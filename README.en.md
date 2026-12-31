<p align="center">
  <img src="docs/media/logo.svg" width="68" alt="Verilog Studio">
</p>
<h1 align="center">Verilog Studio</h1>
<p align="center"><strong>Keep your RTL, testbench and waveforms in one window.</strong></p>
<p align="center">
  <strong><a href="https://wyhack.github.io/VerilogStudio/en.html#scope">Measure the 10 ns carry pulse online</a></strong> · <a href="https://github.com/wyhack/VerilogStudio/releases/tag/v2.2.0">Get the v2.2.0 source</a>
</p>
<p align="center">
  <a href="README.md">简体中文</a> · English　|　<a href="assets/guide.en.md">User guide</a> · <a href="CHANGELOG.md">Release notes</a> · <a href="LICENSE">GPL-3.0-only</a>
</p>

![Verilog Studio showing the pulse counter with two cursors measuring a 10 ns carry pulse](docs/media/workspace-en.png)

**Verilog Studio 2.2.0** is a Windows x64 workbench for Verilog and SystemVerilog. Run a local self-check with Icarus or simulate a mixed-language design with Vivado XSim. Jump from a diagnostic to its source or from a failing test to the corresponding waveform. Editing, simulation and measurement work offline.

**New in 2.2.0**　The default Windows build loads its runtime directly from a folder. Start typing as soon as the status bar says **Editable**. Monaco keeps your edits and cursor position when ready. The AI assistant loads on first use. The editor and waveform previews stay in place during a resize with Find or the assistant open. [Changes and verification steps](CHANGELOG.md)

[Split editor](docs/media/split-en.png) · [AI request preview](docs/media/assistant-en.png) · [Example projects](examples) · [Interactive release page source](docs/en.html)

## Run your first simulation

Install 64-bit Python 3.12 and Icarus Verilog on Windows x64. Check that PowerShell can find both `iverilog` and `vvp`. Extract the source and run the following from the project root. The first install needs internet access or a local package mirror.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe run_studio.py --demo --lang en
```

This setup uses the classic editor. To enable the Monaco editor shown above, build the local components below. To save a language preference, open **View → Language / 语言** or **视图 → Language / 语言** and choose English or 简体中文. Reopen the app to apply it. The flags `--lang en` and `--lang zh` override the preference for one launch. Source comments, user notes and raw output from external tools stay in their original language.

1. The demo opens an editable copy of the counter. Its initial waveform is a reference trace. Select `tb_pulse_counter` and **Icarus**. Press **F7** to check the design, then **F5** to simulate.
2. Look for `TEST_PASS 8 checks` in Output. A successful process exit without an explicit self-check marker is inconclusive.
3. Set cursors A and B to `115 ns` and `125 ns`. When the counter wraps from 7 to 0, `carry` stays high for one clock cycle. Move A to `120 ns` to read `count=0` and `carry=1`.

Open `docs/en.html` or `docs/index.html` locally in a browser to move the cursors on the same [reference trace](assets/reference.vcd). The web demo uses recorded data.

## Everyday tasks

| Task | What to try |
| --- | --- |
| Import a design | Open a folder, Vivado `.xpr` or `.f` file list. Inspect compile order, defines, include paths, simulation tops, IP dependencies and missing inputs. |
| Write RTL | Split the editor, complete ports and parameters, generate instances or testbenches, navigate to definitions, run semantic checks and recover local drafts. |
| Navigate | **Ctrl+P** opens files. Try `tb_pulse_counter.v:17:5`. Use `#` for modules, `@` for file symbols and `>` for commands. **Ctrl+Enter** opens an item in the other group. **Alt+Left / Right** navigates history. |
| Debug a waveform | Press **F11** for code or **Shift+F11** for waveforms. Repeat the shortcut to restore the prior layout. Use A/B cursors, edge search, time bookmarks and Valid/Ready checks. |
| Compare and regress | **Ctrl+F5** runs Icarus and XSim sequentially and compares shared signals. Run suites, retry failures, compare a baseline and export HTML, CSV and JUnit. |
| Inspect a project | Review RTL clock crossings, dependencies, simulation models and existing Vivado timing reports. Check unresolved black boxes and constraints in the original tools. |

The [five examples](examples) cover a pulse counter, a streaming handshake with fault injection, Gray code regression, clock crossings and SystemVerilog/VHDL simulation. XSim and vendor libraries require a local Vivado installation. Vivado simulation tasks run in order once a system-wide CPU sample is below 70%.

**Large traces**　Press **Ctrl+Alt+O** to select signals and an absolute time range. Full loading is limited to 256 MiB and three million changes. Windows builds prefer the C++ reader for VCD files of 1 MiB or more. The portable reader works without it. Zoomed-out traces combine dense transitions while preserving color cues for brief `X` and `Z` states. Zoom in and use the cursors to check exact times and values.

## Optional AI assistance

Choose a provider in the **AI** menu. Adapters are available for OpenAI / ChatGPT, Kimi, DeepSeek, Gemini, Claude, Qwen and compatible services. Query the selected service for its model list, filter the results or enter an ID manually. Reasoning controls depend on the selected model. Use **Model default** when capabilities are unknown.

- **Ctrl+Alt+Space** requests a completion. **Ctrl+Alt+D** prepares a code review. **Ctrl+Alt+L** includes simulator output. Review the preview and any attached excerpts before sending.
- Inspect the diff, run a local precheck and simulate the change against your testbench. Treat generated suggestions as unverified.
- The repository includes provider code and offline fixtures. Each user configures their own access locally. Sending a request may share selected source with a provider and incur charges. Follow your organization’s rules for design data.
- Use a minimal public example when reporting an issue. Keep credentials, personal settings, private designs, run folders, history and full logs out of contributions.

## Command line

Use a fresh output path for each run. The second command runs a suite.

```powershell
.\.venv\Scripts\python.exe run_studio.py examples/pulse_counter --lang en --batch outputs/pulse-01 --top tb_pulse_counter --backend Icarus
.\.venv\Scripts\python.exe run_studio.py examples/gray_variants --lang en --batch outputs/gray-01 --suite examples/gray_variants/regression.json
.\.venv\Scripts\python.exe run_studio.py --help
```

## Build Monaco and the Windows app

Install Node.js with npm, Visual Studio C++ x64 Build Tools, the Windows SDK and WebView2 Runtime. Put Icarus on PATH or point `IVERILOG_ROOT` at its installation directory containing `bin` and `lib/ivl`. Continue from the Python setup above in the same PowerShell window.

```powershell
$env:Path = "$PWD\.venv\Scripts;$env:Path"
python -m pip install --target .deps/build-tools Cython==3.3.2
python tools/prepare_editor.py
.\build.ps1
```

Run `dist/VerilogStudio/VerilogStudio.exe`. Keep the adjacent `_internal` folder. Close the app before moving or replacing the entire directory. To launch it from your desktop, create a shortcut to the EXE. For an optional single-file build, run `.\build.ps1 -SingleFile -Destination outputs/single`.

The build checks the pinned editor dependencies and compiles [Monaco Editor](https://github.com/microsoft/monaco-editor) assets and native modules locally. The classic editor remains available without WebView2. The workbench does not include a VS Code extension host.

## Test and contribute

```powershell
python tools/verify_local.py outputs/check-source.log
python tools/verify_local.py outputs/check-native.log --native
```

The second command requires a completed local build. To keep working during UI tests, run `python tools/verify_background.py outputs/desktop-220 --full` after building the Windows folder version. This checks input, undo, resizing and both workbench languages on a separate desktop. The check stops if Windows cannot isolate the test windows. Pick a new output directory each time.

For an interactive Windows check, run `python tools/verify_native.py outputs/workbench-en --workbench en`. Use a second folder and `--workbench zh` for Chinese. Only simulate trusted projects. Include a small reproducer, expected behavior and test steps when proposing a change. For UI changes, update the translations and check both languages.

Original project code is licensed under [GPL-3.0-only](LICENSE). See [third-party notices](THIRD_PARTY.md) for the licenses of individual components. The repository ships source and build instructions. It excludes personal settings, prebuilt Windows packages and Vivado.
