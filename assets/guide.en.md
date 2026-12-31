# Verilog Studio · Getting started

## Open the Windows folder build

Extract the entire archive to a local folder. Open **VerilogStudio.exe** inside **VerilogStudio**, keeping **_internal** beside it. For desktop access, create a shortcut to the executable. Copy the whole directory when moving between machines. Save your work and close the old version before extracting an update into a separate directory.

## Language and workspace

Open **View → Language / 语言**, choose English or 简体中文, and reopen the application. The current window stays open so you can save your work. In a Chinese window look for **视图 → Language / 语言**. `--lang en` and `--lang zh` override the preference for one launch. File names, source comments, log text from external tools and user notes are kept verbatim.

- **Ctrl+P** opens Quick Open. Type `tb_pulse_counter.v:17:5` to jump to a file, line and column, or `:16` to stay in the current file. Prefix searches with `#` for modules or entities, `@` for file symbols, or `>` for commands. Tab changes scope. Ctrl+Enter opens the selection in the other editor group.
- **F11** focuses on code. **Shift+F11** focuses on waveforms. Press the current shortcut again to return to the original layout. The Code, Debug and Wave controls are also available on the status bar.
- **Ctrl+Shift+E** opens Explorer. **Ctrl+Shift+O** opens the module outline. Expand a module to see its ports and signals. Filter by signal name or clear the filter to return to your expanded modules.
- Resize using the Windows border or corners. During continuous drags the trace preview reuses the latest rendered waveforms. Pause or release the border for an exact redraw before measuring edges.

## Run the first simulation

1. The default example is a local copy of a pulse counter. The initial reference waveform is prerecorded. Pick **tb_pulse_counter** and **Icarus** in Explorer.
2. Press **F7** to compile and elaborate, then **F5** to save edits and simulate. Look for `TEST_PASS 8 checks` in Output. Press **Shift+F5** to stop. Use File → Create Fresh Example Project to keep an edited copy and start again.
3. In Wave → Set Waveform Cursors, set A to `120 ns`. Expect `count=0` and `carry=1`. Use **Ctrl+Alt+F** to measure the rising edges of `clk`. The expected period is 10 ns, equivalent to 100 MHz.
4. Double-click a diagnostic to locate its source. **F8** and **Shift+F8** move between problems. Open **Ctrl+Shift+M** to compare diagnostics with a prior run and export CSV or SARIF.

A successful process exit alone is inconclusive. Print an explicit `TEST_PASS` or `PASS` line only after all checks succeed. Use `TEST_FAIL`, `FAIL` or a fatal error for failures. Include a timestamp with units in the first failure line, for example `TEST_FAIL t=120 ns`. **Ctrl+Alt+E** locates the failure in the matching waveform.

## Editing and source recovery

Start typing when the status bar says **Editable**. The editor waits for unfinished IME input, then carries your text and cursor into Monaco. **Monaco** in the status bar indicates that the bundled editor is active. It uses the local WebView2 Runtime. If initialization fails, the classic editor stays available. Click the editor name or use **View → Use Monaco Editor** to switch. Neither editor needs an AI account.

- In `sim/tb_pulse_counter.v`, remove the port name after the dot in `.count  (count )` while retaining the expression in parentheses. Press **Ctrl+Space** after the dot to suggest missing ports. Named parameter suggestions include defaults. Use Edit → Monaco Editor → Show Suggestions if the input method owns this shortcut.
- **F12** on the formal port jumps to its declaration in the design. On the expression inside parentheses it jumps to the local signal. **Alt+Left** and **Alt+Right** navigate history. **Shift+F12** finds references.
- **Ctrl+\\** opens the file in the other group. Groups share content and undo history, with independent cursors and searches. Use **Ctrl+1 / Ctrl+2** to switch groups, **Ctrl+Alt+\\** to move the current tab and **Ctrl+Shift+\\** to rotate the split.
- **Ctrl+F / Ctrl+H** find and replace. **Ctrl+Shift+F / Ctrl+Shift+H** search and preview project replacements. **F2** previews a symbol rename. Verify conditional compilation, hierarchy and constraints separately. **Ctrl+Alt+Z** undoes a project replacement while affected editors still match.
- Alt+click adds a cursor. **Ctrl+F2** selects all occurrences. Press **Alt+Shift+F** to preview named instance formatting, **Ctrl+Alt+I** for a named instance or **Ctrl+Alt+T** for a testbench skeleton. Generated HDL follows the project's Chinese block-comment convention.
- **Ctrl+S** saves this file. **Ctrl+Shift+S** saves all. Saving and simulation pause if the last editor changes are unconfirmed. Review disk conflicts using File → Merge External Changes.
- The status bar shows encoding and line endings. For mixed endings, unchanged lines retain their original terminators where possible. After extensive moves or repeated lines, verify the diff. Save As writes UTF-8.
- **Ctrl+Alt+J** shows local file history. Use File → Recover Unsaved Drafts after an interrupted session. Restore into the editor, compare and save deliberately. Drafts and history contain source and paths. They are per-user local data without additional encryption. Configure them under File → Draft and Local History Settings.

## Your design

Open a folder, a source, a Vivado `.xpr` or a file list (`.f`, `.flist`, `.filelist`). You can also drag a project into the window. Review the compile order, language, defines, include directories, data and simulation top in **Ctrl+,**. A project audit reads existing files without executing project Tcl. Simulate only trusted designs.

- **Ctrl+F7** checks semantics using current buffers. Check the selected top and source set before interpreting results. It does not establish functional correctness.
- **Ctrl+Shift+F7** compares sources and XSim exports. Choose an exported `*_vlog.prj` or `*_vhdl.prj` when needed. Unresolved export paths and missing design dependencies are reported separately.
- **Ctrl+Shift+D** inspects dependencies. Verify stubs, duplicate modules and IP versions. **Ctrl+Alt+M** previews XSim model, library and data bindings. The application does not generate vendor IP or edit the XPR.
- In Stimuli and data, `ip/ram/init.mif => init.mif` copies a project input to the run root without changing the original. **Ctrl+Shift+F5** selects temporary files and substitute models for one run. Use **Ctrl+Alt+V** to compare a run snapshot with current source.
- **Ctrl+Alt+C** traces RTL clock crossings. Verify clock constraints, black boxes and transfer protocols separately. **Ctrl+Alt+F8** analyzes existing English Vivado timing and implementation reports. Verify the build revision, constraints and timing stage before drawing conclusions.

## Engines and regression

**Ctrl+F5** runs Icarus and the local Vivado XSim sequentially for the same top. Review signal coverage, first differences and shared time range. Agreement on recorded values is limited to that test and those signals. Vivado tasks wait in order until a reliable system CPU sample is below 70%. Queue time is reported separately.

The XSim mixed-language example uses a Verilog or SystemVerilog top and VHDL models. Press F5 with a working local Vivado installation. Check for `TEST_PASS 4 checks` and binary `data_out=1XZ1` at 11 ns. Add .vhd or .vhdl files in order under Run → XSim Models and Libraries. Review VHDL-2008, local mappings, glbl and --relax explicitly. F7 verifies mixed-language binding.

**Ctrl+Shift+R** selects test tops. **Ctrl+Alt+R** opens test suites and results. Import a supplied `regression.json`, verify enabled cases, macros, arguments, timeouts and seeds, then run. Retry non-passing cases or compare against a baseline. HTML, JSON, CSV and JUnit XML are available in the result folder. Compile-only cases do not execute test stimuli.

## Waveforms and stream protocols

Select signals in the Wave panel. Left and right clicks place A and B. Ctrl+click snaps to a transition. The wheel zooms, middle-drag pans and Home fits the trace. Left and right arrows navigate transitions of the selected signal. Set radix per signal using the context menu. Use **Ctrl+Alt+N** for a bookmark and **Ctrl+Shift+B** to manage bookmarks. Save layouts to keep signal order, cursors, radices, plots and notes.

Use **Ctrl+Alt+O** to load selected VCD signals and a time interval. Full loading is limited to 256 MiB and three million changes. Dense transitions merge into bands. Red marks unknown values (X) and gray marks high impedance (Z). A brief exception can occupy a whole pixel. Zoom in and use cursors to measure its duration. Selective loading scans to the end of the requested range and retains up to 12,000 signals, three million changes or 96 MiB of sample text. Reduce the range if necessary. **Ctrl+Alt+Q** plots a bus or a real signal with time-weighted statistics. Unknown values are excluded. Export visible signals to CSV or compare with a reference VCD.

Open Help → Open Stream Handshake Example and press F5. Expect `TEST_PASS 9 checks`. **Ctrl+Alt+H** inspects Valid and Ready one tick before each selected edge. After Valid=1 and Ready=0, Valid must remain high and the data and sideband must remain stable. Double-click a sample to inspect adjacent cycles. Add `+BREAK_HOLD` to the runtime arguments to reproduce a violation, then remove it and rerun. A VCD cannot reveal the full ordering of events within the same timestamp.

## Optional AI assistance

Configure your own provider under **AI → Configure API and List Models**. Choose OpenAI, Kimi, DeepSeek, Gemini, Claude, Qwen or a compatible endpoint. Enter your own API platform key on your computer. Use List Models to query the selected endpoint or enter an ID manually. Search for a text-capable model. Select a supported reasoning level or keep Model default. Only supported options are offered. If capabilities are unknown, the default omits the reasoning parameter.

Test Model sends a short request asking for OK without code or logs. Both tests and normal requests may incur provider charges. Check your organization's source-sharing rules before sending any input.

- **Ctrl+Alt+D** prepares code review. **Ctrl+Alt+L** includes the simulation log. **Ctrl+Alt+Y** uses the selected waveform interval. **Ctrl+Alt+B** proposes a self-checking testbench. Select excerpts and earlier turns deliberately. Review the editable preview and remove sensitive content.
- **Ctrl+Alt+Space** requests quick completion using up to 2,600 preceding and 1,000 following characters. Repeated previews can be skipped for the current project session by explicit choice. Click Quick AI to restore previews. Tab accepts and Esc dismisses a suggestion.
- Review changes in the diff view. Local Precheck elaborates the proposed text without calling AI or running a simulation. Validate the result with your own testbench before relying on it.

## Command line and data

Use `VerilogStudio.exe "project" --lang en --audit "new-report"` for a static audit or `VerilogStudio.exe "project" --lang en --batch "new-result" --all-tests --backend Icarus` for a test run. Source users can replace the executable with `python run_studio.py`. Choose a new output directory for every run.

Project records live in `.verilog-studio`. Preferences and example copies are under `%LOCALAPPDATA%/VerilogStudio` by default. Keep local settings, run folders, source snapshots, logs, conversation exports and private design data out of shared archives.
