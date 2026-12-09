`timescale 1ns/1ps
// Both clocks come from one MMCM so the RSRS_CEP jitter clock has a stable
// ten-to-one, phase-aligned reference to the local-bus clock.
module top_ascon #(
    parameter logic [127:0] RANDOM_SEED = 128'h6a09e667f3bcc909bb67ae854a6e35c9
) (
    input  wire [15:0] lbus_di_a,
    output wire [15:0] lbus_do,
    input  wire        lbus_wrn,
    input  wire        lbus_rdn,
    input  wire        lbus_clkn,
    input  wire        lbus_rstn,
    output wire        trig
);
    wire clk, hclk, pll_locked;
    clk_wiz_24_to_240 u_clock_generator (
        .clk_in1(lbus_clkn), .reset(!lbus_rstn), .locked(pll_locked),
        .clk_out1(clk), .clk_out2(hclk)
    );
    wire system_rstn = lbus_rstn && pll_locked;
    (* ASYNC_REG = "TRUE" *) logic [1:0] reset_release = 2'b00;
    always_ff @(posedge clk or negedge system_rstn) begin
        if (!system_rstn) reset_release <= 2'b00;
        else reset_release <= {reset_release[0], 1'b1};
    end
    AsconLbusFsm #(
        .RANDOM_SEED(RANDOM_SEED)
    ) u_fsm (
        .clk_i(clk), .hclk_i(hclk), .rst_ni(reset_release[1]),
        .lbus_di_a(lbus_di_a), .lbus_do(lbus_do),
        .lbus_wrn(lbus_wrn), .lbus_rdn(lbus_rdn), .trig(trig)
    );
endmodule

`timescale 1ns / 1ps
// SASEBO-GIII cryptographic Kintex-7 (XC7K160T-FBG676-1) wrapper.
// The controller FPGA supplies the local-bus clock (currently 24 MHz).
module top_riscv_ascon (
    input  wire [15:0] lbus_di_a,
    output wire [15:0] lbus_do,
    input  wire        lbus_wrn,
    input  wire        lbus_rdn,
    input  wire        lbus_clkn,
    input  wire        lbus_rstn,
    output wire        trig
);
    wire clk, hclk, pll_locked, ascon_busy;
    clk_wiz_24_to_240 u_clock_generator (
        .clk_in1(lbus_clkn), .reset(!lbus_rstn), .locked(pll_locked),
        .clk_out1(clk), .clk_out2(hclk)
    );
    wire system_rstn = lbus_rstn && pll_locked;
    (* ASYNC_REG = "TRUE" *) logic [1:0] reset_release = 2'b00;
    always_ff @(posedge clk or negedge system_rstn) begin
        if (!system_rstn) reset_release <= 2'b00;
        else reset_release <= {reset_release[0], 1'b1};
    end

    // D19 is low throughout Ascon execution and high while idle/reset.
    assign trig = ~ascon_busy;
    VexRiscvAscon u_soc (
        .io_rstn(reset_release[1]),
        .io_clk(clk),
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
        .io_hclk(hclk),
        .io_trig(ascon_busy)
    );
endmodule
