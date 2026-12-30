# Verilog Studio 第三方组件

本清单对应 Windows x64 版 2.1.0。版本号来自本次构建所用的本地发行包、Windows 版本信息和程序自身的版本输出。第三方名称、版权和许可证归各自作者或权利人。随附的上游文本见 [docs/notices](docs/notices)。

| 组件 | 本次版本和用途 | 上游及随附文本 |
| --- | --- | --- |
| CPython | 3.12.10，解释器和标准库 | [Python 发行页](https://www.python.org/downloads/release/python-31210/) · [随附说明](docs/notices/Python.txt) |
| PyQt5 | 5.15.11，桌面界面绑定。构建包元数据标明 GPL v3 | [PyQt5 发行页和许可选项](https://pypi.org/project/PyQt5/5.15.11/) · [含 GPL v3 的随附文本](docs/notices/PyQt5-Qt5.txt) |
| Qt 5 | PyQt5-Qt5 5.15.2，Qt 库和 Windows 平台插件 | [发行页](https://pypi.org/project/PyQt5-Qt5/5.15.2/) · [随附说明](docs/notices/PyQt5-Qt5.txt) |
| PyQt5_sip | 12.19.0，绑定运行时 | [项目](https://github.com/Python-SIP/sip) · [随附说明](docs/notices/PyQt5_sip.txt) |
| pyslang | 12.3.0，SystemVerilog 语法和语义分析 | [源码](https://github.com/MikePopoloski/slang) · [随附说明](docs/notices/pyslang.txt) |
| nanobind-backend | 1.0.0，pyslang 依赖的绑定运行时 | [发行页](https://pypi.org/project/nanobind-backend/1.0.0/) · [上游说明](https://github.com/wjakob/nanobind/blob/master/LICENSE) · [副本](docs/notices/nanobind.txt) |
| Icarus Verilog | 12.0 devel，标识 `s20150603-1539-g2693dd32b`。包括 iverilog、vvp、lib/ivl 和安装包中的配套 DLL | [对应源码](https://github.com/steveicarus/iverilog/tree/2693dd32b) · [上游 COPYING 副本](docs/notices/Icarus.txt) |
| Monaco Editor | 0.58.0，本地编辑区和编辑器工作线程 | [项目](https://github.com/microsoft/monaco-editor) · [MIT 许可](docs/notices/Monaco/LICENSE) · [第三方声明](docs/notices/Monaco/ThirdPartyNotices.txt) |
| Monaco 依赖 | @vscode/diff 0.0.2-145、DOMPurify 3.4.17、marked 14.0.0 | [diff](docs/notices/Monaco/@vscode-diff-LICENSE) · [DOMPurify](docs/notices/Monaco/dompurify-LICENSE) · [MPL](docs/notices/Monaco/dompurify-LICENSE-MPL) · [marked](docs/notices/Monaco/marked-LICENSE.md) |
| Microsoft Edge WebView2 | SDK 1.0.4443.33，原生宿主静态链接加载器。使用机器上已有的 WebView2 Runtime | [项目](https://developer.microsoft.com/microsoft-edge/webview2/) · [许可](docs/notices/WebView2/LICENSE.txt) · [声明](docs/notices/WebView2/NOTICE.txt) |
| PyInstaller | 6.22.0，构建器和启动程序 | [项目](https://pyinstaller.org/) · [随附许可和启动程序例外说明](docs/notices/pyinstaller.txt) |

Icarus 的原始命令行版本信息可在相应安装目录执行 `iverilog -V`、`vvp -V` 读取。打包时按原目录携带 Icarus 运行文件，使用子进程调用。配套 DLL 包含 GCC、MinGW 运行库以及 zlib、bzip2、readline、history 和 termcap 组件。如需向第三方重新分发，请结合实际使用的上游发行包、运行库、源代码与许可选项复核分发要求。

## 外部工具和服务

- Vivado、XSim、Surfer、GTKWave 及可选的 pcb2xdc 均使用本机安装或指定的路径。软件包不携带这些程序和用户工程中的厂商模型。
- OpenAI、Kimi、DeepSeek、Gemini、Claude、百炼和自定义服务使用用户选择的 HTTP 接口。打包文件没有平台账户、可用 API 密钥、模型权重或用户私有模型列表。协议验收仅使用本地模拟接口和测试值。
- WebView2 Runtime 由本机提供。无法加载时可使用经典编辑器。编辑资源和字体随程序携带。
- Cython 3.3.2 和 esbuild 0.28.2 用于构建，使用者无需安装。操作与示例见 [使用说明](README.md)。
