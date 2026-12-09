# Synthesize and route one frozen ascon2 variant, either bare or in the
# extracted tight RISC-V SoC. This intentionally tolerates cores without the
# jitter clock buffer while applying the same device and optimization flow.
if {$argc != 3} {
    error "usage: route.tcl <bare|soc> <source-dir> <output-dir>"
}
lassign $argv target source output
if {$target ni {bare soc}} {
    error "target must be bare or soc"
}
set source [file normalize $source]
set output [file normalize $output]
file mkdir $output
if {[info exists ::env(ASCON2_VIVADO_THREADS)]} {
    set_param general.maxThreads $::env(ASCON2_VIVADO_THREADS)
} else {
    set_param general.maxThreads 24
}

if {$target eq "bare"} {
    read_verilog -sv [file join $source component.sv]
    read_verilog -sv [file join $source ascon_rsrs_cep.sv]
    set top ascon
} else {
    foreach file [lsort [concat [glob -directory $source *.v] [glob -directory $source *.sv]]] {
        read_verilog -sv $file
    }
    read_xdc [file join $source clock.xdc]
    set top top_riscv_ascon
}

synth_design -top $top -part xc7k160tfbg676-1 -mode out_of_context \
    -flatten_hierarchy rebuilt -max_dsp 0 -directive AreaOptimized_high
set unresolved [get_cells -quiet -hierarchical -filter {IS_BLACKBOX == 1}]
set latches [get_cells -quiet -hierarchical -filter {REF_NAME =~ LDCE* || REF_NAME =~ LDPE*}]
if {[llength $unresolved] || [llength $latches]} {
    error "unresolved black boxes or inferred latches"
}

if {$target eq "bare"} {
    # Match the archived bare-core flow exactly; the SoC uses clock.xdc.
    create_clock -name host -period 41.670 [get_ports clk]
    if {[llength [get_ports -quiet hclk]]} {
        create_clock -name fast -period 4.167 [get_ports hclk]
    }
    set host_clock [get_clocks host]
    set fast_clock [get_clocks -quiet fast]
} else {
    set host_clock [get_clocks -quiet clk_out1_clk_wiz_24_to_240]
    set fast_clock [get_clocks -quiet clk_out2_clk_wiz_24_to_240]
}

# Only RSRS_CEP uses the randomized generated clock. The other variants may
# retain hclk as a public input while not instantiating this BUFG.
set core_buf [get_cells -hierarchical -quiet -filter {REF_NAME == BUFG && NAME =~ *u_core_clock_buffer*}]
if {[llength $core_buf] > 1} {
    error "unexpected multiple jitter core buffers: $core_buf"
}
if {[llength $core_buf] == 1} {
    create_clock -name core_worst -period 33.333 [get_pins [lindex $core_buf 0]/O]
    set core_clock [get_clocks core_worst]
    if {[llength $host_clock]} {
        set_max_delay -datapath_only 25.000 -from $host_clock -to $core_clock
        set_max_delay -datapath_only 25.000 -from $core_clock -to $host_clock
    }
    if {[llength $fast_clock]} {
        set_max_delay -datapath_only 3.000 -from $core_clock -to $fast_clock
    }
}

report_clocks -file [file join $output clocks.rpt]
report_utilization -file [file join $output utilization-synth.rpt]
report_utilization -hierarchical -hierarchical_depth 10 \
    -file [file join $output hierarchical-synth.rpt]
write_checkpoint -force [file join $output synth.dcp]

if {$target eq "bare"} {
    opt_design
} else {
    opt_design -directive ExploreArea
}
place_design
phys_opt_design
route_design
report_utilization -file [file join $output utilization-route.rpt]
report_utilization -hierarchical -hierarchical_depth 10 \
    -file [file join $output hierarchical-route.rpt]
report_timing_summary -report_unconstrained -file [file join $output timing-route.rpt]
report_route_status -file [file join $output route-status.rpt]
write_checkpoint -force [file join $output route.dcp]
puts "ASCON2_AREA_DONE target=$target top=$top"
