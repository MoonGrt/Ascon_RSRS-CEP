`timescale 1ps/1ps
// One reference-checked 16-byte AD / 16-byte plaintext operation.
module stream_gate_tb;
  parameter integer HCLK_HALF_PS = 2083;
  logic hclk = 0, clk = 0;
  logic [3:0] phase = 0;
  always #(HCLK_HALF_PS) hclk = ~hclk;
  always @(posedge hclk) begin
    if (phase == 0 || phase == 5) clk <= ~clk;
    phase <= phase == 9 ? 0 : phase + 1'b1;
  end

  logic rst = 1, en = 0, last = 0, ivalid = 0;
  logic [127:0] key = 0, idata = 0;
  wire busy, done, iready, ovalid;
  wire [127:0] odata;
  logic [767:0] vector [0:0];
  logic [127:0] nonce, ad, pt, expected_ct, expected_tag;
  string vector_path, vcd_path, sdf_path;
  integer output_count = 0, cycles = 0;
  time start_ps, end_ps;

  ascon dut (.clk(clk), .hclk(hclk), .rst(rst), .en(en), .last(last),
             .ivalid(ivalid), .key(key), .idata(idata), .busy(busy),
             .done(done), .iready(iready), .ovalid(ovalid), .odata(odata));

`ifdef GATE_SEED_RSRS_CEP
`include "seed_rsrs_cep_gate.svh"
`endif

  task automatic send_beat(input logic [127:0] beat, input logic terminal);
    do @(negedge clk); while (iready !== 1'b1);
    idata = beat;
    last = terminal;
    ivalid = 1;
    @(posedge clk);
    @(negedge clk);
    ivalid = 0;
    last = 0;
    idata = 0;
  endtask

  always @(posedge clk) begin
    // Give SDF cell and interconnect delays time to settle before sampling.
    #15000;
    if (rst) begin
      if (done || ovalid) $fatal(1, "Output asserted during reset");
    end else if (ovalid) begin
      if (output_count == 0) begin
        if (done || odata !== expected_ct)
          $fatal(1, "Ciphertext mismatch: got %032h expected %032h", odata, expected_ct);
      end else if (output_count == 1) begin
        if (!done || odata !== expected_tag)
          $fatal(1, "Tag mismatch: got %032h expected %032h", odata, expected_tag);
        end_ps = $time;
        cycles = (end_ps - start_ps) / (20*HCLK_HALF_PS);
        $display("PASS start_ps=%0d end_ps=%0d period_ps=%0d cycles=%0d outputs=2",
                 start_ps, end_ps, 20*HCLK_HALF_PS, cycles);
      end else $fatal(1, "Unexpected extra output");
      output_count = output_count + 1;
    end
  end

  initial begin
    if (!$value$plusargs("VECTOR=%s", vector_path) ||
        !$value$plusargs("VCD=%s", vcd_path))
      $fatal(1, "Pass +VECTOR and +VCD");
    if ($value$plusargs("SDF=%s", sdf_path)) $sdf_annotate(sdf_path, dut);
    $readmemh(vector_path, vector);
    {key, nonce, ad, pt, expected_ct, expected_tag} = vector[0];
    $dumpfile(vcd_path);
    $dumpvars(0, dut);
    repeat (4) @(negedge clk);
    rst = 0;
    // RSRS_CEP waits for its 10x clock phase to lock.
    do @(negedge clk); while (busy !== 1'b0);
    en = 1;
    idata = nonce;
    @(posedge clk);
    start_ps = $time;
    @(negedge clk);
    en = 0;
    idata = 0;
    send_beat(ad, 0);
    send_beat(128'd0, 1);
    send_beat(pt, 0);
    send_beat(128'd0, 1);
    wait (output_count == 2);
    repeat (2) @(negedge clk);
    if (busy || iready || output_count != 2) $fatal(1, "Final protocol state wrong");
    $finish;
  end

  initial begin
    repeat (4000) @(posedge clk);
    $fatal(1, "Timeout clk=%b hclk=%b phase=%0d busy=%b iready=%b ovalid=%b done=%b output_count=%0d",
           clk, hclk, phase, busy, iready, ovalid, done, output_count);
  end
endmodule
