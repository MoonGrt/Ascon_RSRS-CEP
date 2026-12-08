if {$argc != 5} {
    error "usage: route.tcl <source-dir> <top> <clock-port> <normal|area> <output-dir>"
}
lassign $argv source top clock mode output
set source [file normalize $source]
set output [file normalize $output]
file mkdir $output
set_param general.maxThreads 24
cd $source

foreach file [lsort [glob -nocomplain -directory $source *.v *.sv]] {
    read_verilog -sv $file
}
read_xdc [file join $output clock.xdc]

set synth_args [list -top $top -part xc7k160tfbg676-1 -mode out_of_context -flatten_hierarchy rebuilt -max_dsp 0]
if {$mode eq "area"} {
    lappend synth_args -directive AreaOptimized_high
} elseif {$mode ne "normal"} {
    error "unknown mode: $mode"
}
synth_design {*}$synth_args
set unresolved [get_cells -quiet -hierarchical -filter {IS_BLACKBOX == 1}]
set latches [get_cells -quiet -hierarchical -filter {REF_NAME =~ LDCE* || REF_NAME =~ LDPE*}]
if {[llength $unresolved] || [llength $latches]} {
    error "unresolved black boxes or inferred latches"
}
# RSRS_CEP's selected core edges can be as close as eight 240 MHz ticks.
# They must be timed at 33.333 ns even though the nominal interface is 24 MHz.
if {$mode in {normal area}} {
    set core_buf [get_cells -hierarchical -quiet -filter {REF_NAME == BUFG && NAME =~ *u_core_clock_buffer*}]
    if {[llength $core_buf] != 1} {
        error "expected one jittered core BUFG, found [llength $core_buf]: $core_buf"
    }
    create_clock -name rsrs_cep_core_worst -period 33.333 [get_pins [lindex $core_buf 0]/O]
    # FPGA input is consumed directly on the fixed early core edge; CT/tag
    # remain in an output mailbox. These bounds limit physical path delay,
    # but this independent worst-case core clock does not prove the exact
    # host-to-early-edge setup relationship. Check that in the full SoC timing
    # report. Control crossings use two-flop synchronizers.
    set host_clock [get_clocks clk_out1_clk_wiz_24_to_240]
    set fast_clock [get_clocks clk_out2_clk_wiz_24_to_240]
    set core_clock [get_clocks rsrs_cep_core_worst]
    set_max_delay -datapath_only 25.000 -from $host_clock -to $core_clock
    set_max_delay -datapath_only 25.000 -from $core_clock -to $host_clock
    # The random bits are synchronized into hclk with two FFs. Their source
    # edge may occur at any of three phases, so bound routing delay only.
    set_max_delay -datapath_only 3.000 -from $core_clock -to $fast_clock
}
report_clocks -file [file join $output clocks.rpt]
report_utilization -file [file join $output utilization-synth.rpt]
report_utilization -hierarchical -hierarchical_depth 10 -file [file join $output hierarchical-synth.rpt]
write_checkpoint -force [file join $output synth.dcp]

if {$mode eq "area"} {
    opt_design -directive ExploreArea
} else {
    opt_design
}
place_design
phys_opt_design
route_design
report_utilization -file [file join $output utilization-route.rpt]
report_utilization -hierarchical -hierarchical_depth 10 -file [file join $output hierarchical-route.rpt]
report_timing_summary -report_unconstrained -file [file join $output timing-route.rpt]
report_route_status -file [file join $output route-status.rpt]
report_drc -file [file join $output drc.rpt]
write_checkpoint -force [file join $output route.dcp]
puts "FIVE_AREA_DONE top=$top mode=$mode"
