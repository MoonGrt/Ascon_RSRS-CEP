if {$argc != 1} { error "usage: program.tcl <Kintex-7 bitstream|--probe>" }
set probe_only [expr {[lindex $argv 0] eq "--probe"}]
if {!$probe_only} {
    set bitstream [file normalize [lindex $argv 0]]
    if {![file exists $bitstream]} { error "bitstream not found: $bitstream" }
}
open_hw_manager
if {[info exists ::env(SASEBO_HW_SERVER)]} {
    connect_hw_server -url $::env(SASEBO_HW_SERVER)
} else {
    connect_hw_server
}
set targets [get_hw_targets]
if {[info exists ::env(SASEBO_HW_TARGET)]} {
    set targets [get_hw_targets -quiet $::env(SASEBO_HW_TARGET)]
    if {[llength $targets] != 1} {
        error "expected exactly one selected hardware target: $::env(SASEBO_HW_TARGET)"
    }
} else {
    # SASEBO uses a Xilinx Platform Cable. Prefer those targets so that an
    # unrelated Digilent adapter is not opened merely because it enumerates
    # first. An explicit SASEBO_HW_TARGET still permits other cable types.
    set xilinx_targets [get_hw_targets -quiet -filter {NAME =~ *Xilinx*}]
    if {[llength $xilinx_targets] > 0} {
        set targets $xilinx_targets
    }
}
set matches [list]
foreach target $targets {
    current_hw_target $target
    if {[catch {open_hw_target} reason]} {
        puts "TARGET_UNAVAILABLE: target=$target reason=$reason"
        catch {close_hw_target}
        continue
    }
    foreach device [get_hw_devices] {
        puts "DEVICE: target=$target device=$device part=[get_property PART $device]"
        if {[string match -nocase "xc7k160t*" [get_property PART $device]]} {
            lappend matches [list $target $device]
        }
    }
    close_hw_target
}
if {$probe_only} {
    puts "SASEBO_CANDIDATES: [llength $matches]"
    close_hw_manager
    exit 0
}
if {[llength $matches] != 1} {
    error "expected exactly one SASEBO xc7k160t device, found [llength $matches]"
}
lassign [lindex $matches 0] target device
current_hw_target $target
open_hw_target
set device [lindex [get_hw_devices -filter {PART =~ xc7k160t*}] 0]
current_hw_device $device
puts "PROGRAM_TARGET: target=$target device=$device bitstream=$bitstream"
set_property PROGRAM.FILE $bitstream $device
program_hw_devices $device
refresh_hw_device $device
set done [get_property REGISTER.CONFIG_STATUS.BIT14_DONE_PIN $device]
set crc_error [get_property REGISTER.CONFIG_STATUS.BIT00_CRC_ERROR $device]
puts "PROGRAM_STATUS: DONE=$done CRC_ERROR=$crc_error"
if {$done != 1 || $crc_error != 0} {
    error "Kintex-7 configuration status failed after programming"
}
close_hw_target
close_hw_manager
