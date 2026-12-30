"""Explicit allowlist shared by the desktop, freezer and offline package."""

EXAMPLES = {
    "clock_bridge": [
        "rtl/clock_bridge.v",
        "rtl/flag_sync.v",
        "sim/tb_clock_bridge.sv",
        ".verilog-studio/folder/project.json",
    ],
    "pulse_counter": [
        "rtl/pulse_counter.v",
        "sim/tb_pulse_counter.v",
        "sim/tb_hold.sv",
        "constraints/pulse_counter.xdc",
        ".verilog-studio/folder/project.json",
    ],
    "mixed_gate": ["sim/tb_gated_word.sv", "models/gated_word.vhd", ".verilog-studio/folder/project.json"],
    "stream_stage": [
        "rtl/stream_stage.v",
        "sim/tb_stream_stage.sv",
        "sim/tb_stream_random.sv",
        "regression.json",
        ".verilog-studio/folder/project.json",
    ],
    "gray_variants": [
        "rtl/gray_encoder.v",
        "sim/gray_model.v",
        "sim/tb_gray_encoder.sv",
        "vectors/gray.hex",
        "vectors/invalid.hex",
        "regression.json",
        ".verilog-studio/folder/project.json",
    ],
}

DEMO_INPUTS = tuple(f"{name}/{item}" for name, files in EXAMPLES.items() for item in files)
