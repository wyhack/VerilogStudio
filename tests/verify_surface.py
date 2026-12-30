"""Standalone native WebView2 smoke test on the local offline sample only."""

import json, os, sys, time
from studio import ROOT
from studio.ui.webview import Surface, available
from studio.ui.editor import KEYWORDS, TYPES, VHDL_KEYS, VHDL_TYPES, XDC_KEYS
from studio.storage import read_source
from PyQt5.QtCore import Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QWidget, QApplication


def main():
    out = ROOT / "outputs/v2/web-native"
    out.mkdir(parents=True, exist_ok=True)
    os.environ["VERILOG_STUDIO_HOME"] = str(out / "profile")
    os.environ.pop("QT_QPA_PLATFORM", None)
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling)
    app = QApplication([sys.argv[0]])
    app.setQuitOnLastWindowClosed(False)
    win = QWidget()
    win.setWindowTitle("Verilog Studio · 离线编辑器测试")
    win.resize(960, 580)
    win.setAttribute(Qt.WA_ShowWithoutActivating)
    surface = Surface(win)
    surface.setGeometry(win.rect())
    trace = []
    opened = []
    source = read_source(ROOT / "examples/pulse_counter/rtl/pulse_counter.v")

    def receive(v):
        trace.append({k: str(t)[:260] for k, t in v.items() if k not in ("text", "changes")})
        print(trace[-1], flush=True)
        if v["kind"] == "connected":
            surface.send(
                dict(
                    kind="init",
                    styles=dict(
                        words=sorted(KEYWORDS),
                        types=sorted(TYPES),
                        vWords=sorted(VHDL_KEYS),
                        vTypes=sorted(VHDL_TYPES),
                        xdc=sorted(XDC_KEYS),
                    ),
                )
            )
        if v["kind"] == "ready":
            surface.send(
                dict(
                    kind="open",
                    id="reference",
                    epoch=1,
                    language="verilog",
                    text=source,
                    position=22,
                    anchor=22,
                    config=dict(font=16, map=True),
                    shortcuts=[],
                    markers=[[2, 11, 22, "测试提示", "Studio"]],
                )
            )
        if v["kind"] == "opened":
            surface.show()
            opened.append(v)

    surface.message.connect(receive)
    errors = []
    surface.failed.connect(errors.append)
    win.show()
    try:
        print("Supported", available(), flush=True)
        surface.start()
        then = time.monotonic()
        while not opened and not errors and time.monotonic() - then < 36:
            QTest.qWait(25)
        QTest.qWait(425)
        if errors:
            print(errors)
        assert opened and not errors, (errors, trace)
        assert opened[0]["size"] == len(source.encode("utf-16le")) // 2
        shot = surface.grab_editor()
        assert not shot.isNull()
        assert shot.save(str(out / "surface.png"))
        print("PASS", shot.width(), shot.height(), flush=True)
    finally:
        (out / "result.json").write_text(
            json.dumps(dict(events=trace, errors=errors), ensure_ascii=False, indent=2), encoding="utf8"
        )
        surface.shutdown()
        win.close()
        QTest.qWait(80)


if __name__ == "__main__":
    main()
