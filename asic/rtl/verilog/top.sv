`timescale 1ns / 1ps
// SASEBO host wrapper; the ASIC area extractor connects the clock directly.
// The controller FPGA supplies the local-bus clock (currently 24 MHz).
module top_riscv_ascon (
    input  wire [15:0] lbus_di_a,
    output wire [15:0] lbus_do,
    input  wire        lbus_wrn,
    input  wire        lbus_rdn,
    input  wire        lbus_clkn,
    input  wire        hclk,
    input  wire        lbus_rstn,
    output wire        trig
);
    wire refclk, clk, ascon_busy;
    IBUF clock_input (.I(lbus_clkn), .O(refclk));
    BUFG clock_global (.I(refclk), .O(clk));

    // D19 is low throughout Ascon execution and high while idle/reset.
    assign trig = ~ascon_busy;
    VexRiscvAscon u_soc (
        .io_rstn(lbus_rstn),
        .io_clk(clk),
        .io_hclk(hclk),
        .io_jtag_tms(1'b0),
        .io_jtag_tdi(1'b0),
        .io_jtag_tdo(),
        .io_jtag_tck(1'b0),
        .io_rx(1'b1),
        .io_tx(),
        .io_lbus_di_a(lbus_di_a),
        .io_lbus_do(lbus_do),
        .io_lbus_wrn(lbus_wrn),
        .io_lbus_rdn(lbus_rdn),
        .io_trig(ascon_busy)
    );
endmodule
