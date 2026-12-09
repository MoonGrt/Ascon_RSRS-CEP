# Pin assignments adapted from AIST pin_sasebo_giii_k7.ucf (version 1.1,
# APR/25/2013, designed by Toshihiro Katashita). Original notice follows:
# -------------------------------------------------------------------------
# Copyright (C) 2012, 2013 AIST
#
# By using this code, you agree to the following terms and conditions.
#
# This code is copyrighted by AIST ("us").
#
# Permission is hereby granted to copy, reproduce, redistribute or
# otherwise use this code as long as: there is no monetary profit gained
# specifically from the use or reproduction of this code, it is not sold,
# rented, traded or otherwise marketed, and this copyright notice is
# included prominently in any copy made.
#
# We shall not be liable for any damages, including without limitation
# direct, indirect, incidental, special or consequential damages arising
# from the use of this code.
#
# When you publish any results arising from the use of this code, we will
# appreciate it if you can cite our webpage.
# (http://www.risec.aist.go.jp/project/sasebo/)
# -------------------------------------------------------------------------
#
# SASEBO-GIII XC7K160T-FBG676-1 cryptographic FPGA.
# The current controller image forwards 24 MHz without division.
# Match this constraint if the controller clock is changed.
# Use literal XDC commands for Vivado project-managed constraint loading.
create_clock -name lbus_clk -period 41.666667 [get_ports lbus_clkn]

set_property PACKAGE_PIN AB11 [get_ports lbus_clkn]
set_property PACKAGE_PIN AA13 [get_ports lbus_rstn]
set_property PACKAGE_PIN AD10 [get_ports lbus_wrn]
set_property PACKAGE_PIN Y13 [get_ports lbus_rdn]
set_property IOSTANDARD LVCMOS15 [get_ports {lbus_clkn lbus_rstn lbus_wrn lbus_rdn lbus_do[*]}]
set_property IOSTANDARD LVCMOS25 [get_ports {lbus_di_a[*] trig}]

set_property PACKAGE_PIN V4 [get_ports {lbus_do[0]}]
set_property PACKAGE_PIN V2 [get_ports {lbus_do[1]}]
set_property PACKAGE_PIN W1 [get_ports {lbus_do[2]}]
set_property PACKAGE_PIN AB1 [get_ports {lbus_do[3]}]
set_property PACKAGE_PIN Y3 [get_ports {lbus_do[4]}]
set_property PACKAGE_PIN U7 [get_ports {lbus_do[5]}]
set_property PACKAGE_PIN V3 [get_ports {lbus_do[6]}]
set_property PACKAGE_PIN AF10 [get_ports {lbus_do[7]}]
set_property PACKAGE_PIN AC13 [get_ports {lbus_do[8]}]
set_property PACKAGE_PIN AE12 [get_ports {lbus_do[9]}]
set_property PACKAGE_PIN U6 [get_ports {lbus_do[10]}]
set_property PACKAGE_PIN AE13 [get_ports {lbus_do[11]}]
set_property PACKAGE_PIN AA10 [get_ports {lbus_do[12]}]
set_property PACKAGE_PIN AB12 [get_ports {lbus_do[13]}]
set_property PACKAGE_PIN AA4 [get_ports {lbus_do[14]}]
set_property PACKAGE_PIN AE8 [get_ports {lbus_do[15]}]
set_property PACKAGE_PIN T22 [get_ports {lbus_di_a[0]}]
set_property PACKAGE_PIN M24 [get_ports {lbus_di_a[1]}]
set_property PACKAGE_PIN K25 [get_ports {lbus_di_a[2]}]
set_property PACKAGE_PIN R26 [get_ports {lbus_di_a[3]}]
set_property PACKAGE_PIN M25 [get_ports {lbus_di_a[4]}]
set_property PACKAGE_PIN U17 [get_ports {lbus_di_a[5]}]
set_property PACKAGE_PIN N26 [get_ports {lbus_di_a[6]}]
set_property PACKAGE_PIN R16 [get_ports {lbus_di_a[7]}]
set_property PACKAGE_PIN T20 [get_ports {lbus_di_a[8]}]
set_property PACKAGE_PIN R22 [get_ports {lbus_di_a[9]}]
set_property PACKAGE_PIN M21 [get_ports {lbus_di_a[10]}]
set_property PACKAGE_PIN T24 [get_ports {lbus_di_a[11]}]
set_property PACKAGE_PIN P23 [get_ports {lbus_di_a[12]}]
set_property PACKAGE_PIN N21 [get_ports {lbus_di_a[13]}]
set_property PACKAGE_PIN R21 [get_ports {lbus_di_a[14]}]
set_property PACKAGE_PIN N18 [get_ports {lbus_di_a[15]}]
set_property PACKAGE_PIN D19 [get_ports trig]
set_property DRIVE 4 [get_ports {lbus_do[*] trig}]
set_property SLEW SLOW [get_ports {lbus_do[*]}]
set_property SLEW FAST [get_ports trig]

# The controller launches/samples on its rising edge, which corresponds to
# the falling edge of its ODDR-forwarded lbus_clkn. Reserve 5 ns for each
# external clock-to-output/board/setup path; do not false-path the local bus.
set_input_delay -clock lbus_clk -clock_fall -max 5.000 [get_ports {lbus_di_a[*] lbus_wrn lbus_rdn}]
set_input_delay -clock lbus_clk -clock_fall -min 0.500 [get_ports {lbus_di_a[*] lbus_wrn lbus_rdn}]
set_output_delay -clock lbus_clk -clock_fall -max 5.000 [get_ports {lbus_do[*]}]
set_output_delay -clock lbus_clk -clock_fall -min 0.500 [get_ports {lbus_do[*]}]
set_false_path -from [get_ports lbus_rstn]
# The trigger probe has no synchronous external receiver.
set_false_path -to [get_ports trig]
