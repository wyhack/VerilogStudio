# 仅演示 XDC 端口核对。引脚为示例值，请勿用于实际硬件。
create_clock -name clk -period 10.000 [get_ports clk]
set_property -dict {PACKAGE_PIN A1 IOSTANDARD LVCMOS33} [get_ports clk]
set_property -dict {PACKAGE_PIN A2 IOSTANDARD LVCMOS33} [get_ports rst_n]
set_property -dict {PACKAGE_PIN B1 IOSTANDARD LVCMOS33} [get_ports enable]
set_property -dict {PACKAGE_PIN B2 IOSTANDARD LVCMOS33} [get_ports {count[0]}]
set_property -dict {PACKAGE_PIN C1 IOSTANDARD LVCMOS33} [get_ports {count[1]}]
set_property -dict {PACKAGE_PIN C2 IOSTANDARD LVCMOS33} [get_ports {count[2]}]
set_property -dict {PACKAGE_PIN D1 IOSTANDARD LVCMOS33} [get_ports carry]
