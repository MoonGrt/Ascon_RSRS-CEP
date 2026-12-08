if {$argc == 2} {
    set target bare
    lassign $argv source output
} elseif {$argc == 3} {
    lassign $argv target source output
} else {
    error "usage: fpga-compact-area-high.tcl ?bare|soc? <source-dir> <output-dir>"
}
if {$target ni {bare soc}} {
    error "target must be bare or soc, got $target"
}

set script_dir [file dirname [file normalize [info script]]]
set source [file normalize $source]
set output [file normalize $output]
file mkdir $output
set_param general.maxThreads 24

if {$target eq "bare"} {
    read_verilog -sv [file join $source component.sv]
    read_verilog -sv [file join $source ascon_rsrs_cep.sv]
    set top ascon
} else {
    cd $source
    foreach file [lsort [glob -nocomplain -directory $source *.v *.sv]] {
        read_verilog -sv $file
    }
    set xdc [file join $output clock.xdc]
    if {![file exists $xdc]} {
        set xdc [file normalize [file join $script_dir ../fpga/config/clock.xdc]]
    }
    read_xdc $xdc
    set top top_riscv_ascon
}

synth_design -top $top -part xc7k160tfbg676-1 -mode out_of_context -flatten_hierarchy rebuilt -max_dsp 0 -directive AreaOptimized_high
if {$target eq "soc"} {
    set unresolved [get_cells -quiet -hierarchical -filter {IS_BLACKBOX == 1}]
    set latches [get_cells -quiet -hierarchical -filter {REF_NAME =~ LDCE* || REF_NAME =~ LDPE*}]
    if {[llength $unresolved] || [llength $latches]} {
        error "unresolved black boxes or inferred latches"
    }
} else {
    create_clock -name host -period 41.670 [get_ports clk]
    create_clock -name fast -period 4.167 [get_ports hclk]
}

set core_buf [get_cells -hierarchical -quiet -filter {REF_NAME == BUFG && NAME =~ *u_core_clock_buffer*}]
if {[llength $core_buf] != 1} {
    error "expected one jittered core BUFG, found [llength $core_buf]: $core_buf"
}
if {$target eq "bare"} {
    create_clock -name core_worst -period 33.333 [get_pins [lindex $core_buf 0]/O]
    set host_clock [get_clocks host]
    set fast_clock [get_clocks fast]
    set core_clock [get_clocks core_worst]
} else {
    # The shortest selected RSRS_CEP core period is eight 240 MHz ticks.
    create_clock -name rsrs_cep_core_worst -period 33.333 [get_pins [lindex $core_buf 0]/O]
    set host_clock [get_clocks clk_out1_clk_wiz_24_to_240]
    set fast_clock [get_clocks clk_out2_clk_wiz_24_to_240]
    set core_clock [get_clocks rsrs_cep_core_worst]
}
set_max_delay -datapath_only 25.000 -from $host_clock -to $core_clock
set_max_delay -datapath_only 25.000 -from $core_clock -to $host_clock
set_max_delay -datapath_only 3.000 -from $core_clock -to $fast_clock

if {$target eq "soc"} {
    report_clocks -file [file join $output clocks.rpt]
}
report_utilization -file [file join $output utilization-synth.rpt]
if {$target eq "bare"} {
    report_utilization -hierarchical -hierarchical_depth 6 -file [file join $output hierarchy-synth.rpt]
} else {
    report_utilization -hierarchical -hierarchical_depth 10 -file [file join $output hierarchical-synth.rpt]
    write_checkpoint -force [file join $output synth.dcp]
}

if {$target eq "bare"} {
    opt_design
} else {
    opt_design -directive ExploreArea
}
place_design
phys_opt_design
route_design
report_utilization -file [file join $output utilization-route.rpt]
if {$target eq "bare"} {
    report_utilization -hierarchical -hierarchical_depth 6 -file [file join $output hierarchy-route.rpt]
    write_checkpoint -force [file join $output route.dcp]
    report_timing_summary -report_unconstrained -file [file join $output timing-route.rpt]
    report_cdc -details -file [file join $output cdc-route.rpt]
    report_route_status -file [file join $output route-status.rpt]
    puts FPGA_STREAM_ROUTE_DONE
} else {
    report_utilization -hierarchical -hierarchical_depth 10 -file [file join $output hierarchical-route.rpt]
    report_timing_summary -report_unconstrained -file [file join $output timing-route.rpt]
    report_route_status -file [file join $output route-status.rpt]
    report_drc -file [file join $output drc.rpt]
    write_checkpoint -force [file join $output route.dcp]
    puts FPGA_SOC_COMPACT_AREA_HIGH_DONE
}
