create_clock -name core_clk -period 41.667 [get_ports {lbus_clkn}]
set_input_jitter [get_clocks core_clk] 0.417
