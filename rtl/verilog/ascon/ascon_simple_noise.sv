`timescale 1ns/1ps
// NIST SP 800-232 Ascon-AEAD128 with streamed AD and plaintext.
// The cipher follows the baseline schedule. A separate 160-bit LFSR runs on
// clk to add switching activity without changing the cryptographic result.
// hclk remains in the common interface but has no effect.
module ascon #(
  parameter logic [127:0] RANDOM_SEED = 128'h6a09e667f3bcc909bb67ae854a6e35c9
)(
  input wire clk, hclk, rst, en, last, ivalid,
  input wire [127:0] key, idata,
  output logic busy, done, iready, ovalid,
  output logic [127:0] odata
);
  localparam logic [159:0] NOISE_SEED = {RANDOM_SEED, 32'hc0decafe};
  // The noise generator has no functional output. Preserve its state flops so
  // synthesis cannot silently turn this variant back into the baseline.
  (* keep = "true", DONT_TOUCH = "TRUE" *) logic [159:0] noise_q;
  always_ff @(posedge clk or posedge rst) begin
    if (rst) noise_q <= NOISE_SEED;
    else noise_q <= {noise_q[158:0], noise_q[159] ^ noise_q[154] ^ noise_q[134] ^ noise_q[93]};
  end

  localparam logic [63:0] IV = 64'h00001000808c0001;
  typedef enum logic [2:0] {
    INITIALIZE, WAIT_AD, AD_PERMUTE, WAIT_PT, PT_PERMUTE, WAIT_FINAL, FINALIZE
  } aead_phase_t;

  function automatic logic [63:0] byte_swap(input logic [63:0] value);
    for (integer b = 0; b < 8; b = b + 1)
      byte_swap[8*b +: 8] = value[8*(7-b) +: 8];
  endfunction

  aead_phase_t aead_phase_q;
  logic busy_q, ad_seen_q, ad_last_q;
  logic [3:0] round_q;
  logic [319:0] state_q;
  wire [63:0] k0 = byte_swap(key[127:64]);
  wire [63:0] k1 = byte_swap(key[63:0]);
  wire [63:0] n0 = byte_swap(idata[127:64]);
  wire [63:0] n1 = byte_swap(idata[63:0]);

  wire start_fire = en && !busy_q && !rst;
  wire input_fire = ivalid && iready;
  wire ad_fire = input_fire && aead_phase_q == WAIT_AD;
  wire pt_fire = input_fire && aead_phase_q == WAIT_PT;
  wire [3:0] tail_bytes = idata[3:0];
  wire ad_skip = ad_fire && last && tail_bytes == 0 && !ad_seen_q;
  wire final_launch = busy_q && aead_phase_q == WAIT_FINAL && !ovalid;
  wire beat_valid = busy_q && !rst &&
      (aead_phase_q == INITIALIZE || aead_phase_q == AD_PERMUTE ||
       aead_phase_q == PT_PERMUTE || aead_phase_q == FINALIZE);
  wire long_phase = aead_phase_q == INITIALIZE || aead_phase_q == FINALIZE;
  wire last_round = round_q == (long_phase ? 4'd11 : 4'd7);
  wire init_end = last_round && aead_phase_q == INITIALIZE;
  wire ad_end = last_round && aead_phase_q == AD_PERMUTE;
  wire final_round = last_round && aead_phase_q == FINALIZE;

  assign busy = busy_q;
  assign iready = busy_q && !rst && !ovalid && (aead_phase_q == WAIT_AD || aead_phase_q == WAIT_PT);

  wire [3:0] constant_index = round_q + (long_phase ? 4'd0 : 4'd4);
  wire [63:0] constant_word;
  AsconRC64 u_rc (.round_i(constant_index), .constant_o(constant_word));
  wire [319:0] sbox_state, ld_output;
  for (genvar i = 0; i < 64; i++) begin : g_sbox
    wire [4:0] column = {state_q[256+i], state_q[192+i], state_q[128+i], state_q[64+i], state_q[i]};
    wire [4:0] sbox_input = column ^ {2'b00, constant_word[i], 2'b00};
`ifdef ASCON_ASIC
    AsconSboxGate u_sbox (
      .data(sbox_input),
      .out({sbox_state[256+i], sbox_state[192+i], sbox_state[128+i], sbox_state[64+i], sbox_state[i]})
    );
`else
    (* keep = "true" *) wire [4:0] a = {sbox_input[4] ^ sbox_input[0], sbox_input[3], sbox_input[2] ^ sbox_input[3], sbox_input[1], sbox_input[0] ^ sbox_input[1]};
    (* keep = "true" *) wire [4:0] b = (~{a[3:0], a[4]}) & {a[2:0], a[4:3]};
    wire [4:0] c = a ^ b;
    assign {sbox_state[256+i], sbox_state[192+i], sbox_state[128+i], sbox_state[64+i], sbox_state[i]} = {c[4] ^ c[0], c[3] ^ c[4], ~c[2], c[1] ^ c[2], c[0]};
`endif
  end
  wire [319:0] linear;
  for (genvar w = 0; w < 5; w++) begin : g_linear_word
    localparam integer R1 = w == 4 ? 19 : w == 3 ? 61 : w == 2 ? 1 : w == 1 ? 10 : 7;
    localparam integer R2 = w == 4 ? 28 : w == 3 ? 39 : w == 2 ? 6 : w == 1 ? 17 : 41;
    for (genvar b = 0; b < 64; b++) begin : g_linear_bit
      assign linear[64*w+b] = sbox_state[64*w+b] ^ sbox_state[64*w+((b+R1)%64)];
      assign ld_output[64*w+b] = linear[64*w+b] ^ sbox_state[64*w+((b+R2)%64)];
    end
  end

  // Add the key after initialization and the domain separator after final AD.
  wire [319:0] round_xor = {
    64'd0, 64'd0, 64'd0,
    k0 & {64{init_end}},
    (k1 & {64{init_end}}) | {ad_end && ad_last_q, 63'd0}
  };
  wire [319:0] round_writeback = ld_output ^ round_xor;

  wire [127:0] byte_mask, padding;
  for (genvar b = 0; b < 16; b++) begin : g_input_byte
    localparam logic [3:0] BYTE_INDEX = 4'(b);
    assign byte_mask[127-8*b -: 8] = {8{!last || BYTE_INDEX < tail_bytes}};
    assign padding[127-8*b -: 8] = {7'd0, last && BYTE_INDEX == tail_bytes};
  end
  wire [127:0] absorb_data = (idata & byte_mask) ^ padding;
  wire [127:0] rate_data = {
    byte_swap(state_q[319:256]), byte_swap(state_q[255:192])
  };
  wire [127:0] absorbed_rate = rate_data ^ absorb_data;
  wire [127:0] ciphertext = absorbed_rate & byte_mask;
  wire message_output = pt_fire && (!last || tail_bytes != 0);

`ifdef ASCON_ASIC
  wire [4:0] asic_input_commit = {{2{input_fire && !ad_skip}}, {2{pt_fire && last}}, ad_skip};
  wire [319:0] asic_input_state = {
    byte_swap(absorbed_rate[127:64]), byte_swap(absorbed_rate[63:0]),
    state_q[191:128] ^ k0, state_q[127:64] ^ k1,
    state_q[63:0] ^ 64'h8000000000000000
  };
  wire [319:0] asic_start_state = {IV, k0, k1, n0, n1};
  for (genvar word = 0; word < 5; word++) begin : g_asic_state
    wire load_sel = start_fire;
    wire input_sel = asic_input_commit[word];
    wire round_sel = beat_valid;
    wire hold_sel = !(load_sel || input_sel || round_sel);
    always_ff @(posedge clk) begin
      state_q[64*word +: 64] <=
          ({64{load_sel}} & asic_start_state[64*word +: 64]) |
          ({64{input_sel}} & asic_input_state[64*word +: 64]) |
          ({64{round_sel}} & round_writeback[64*word +: 64]) |
          ({64{hold_sel}} & state_q[64*word +: 64]);
    end
  end
`else
  always_ff @(posedge clk) begin
    if (start_fire) begin
      state_q <= {IV, k0, k1, n0, n1};
    end else if (input_fire) begin
      if (!ad_skip) begin
        state_q[319:256] <= byte_swap(absorbed_rate[127:64]);
        state_q[255:192] <= byte_swap(absorbed_rate[63:0]);
      end
      if (pt_fire && last) begin
        state_q[191:128] <= state_q[191:128] ^ k0;
        state_q[127:64] <= state_q[127:64] ^ k1;
      end
      if (ad_skip) state_q[63:0] <= state_q[63:0] ^ 64'h8000000000000000;
    end else if (beat_valid) begin
      state_q <= round_writeback;
    end
  end
`endif

  always_ff @(posedge clk or posedge rst) begin
    if (rst) begin
      odata <= '0; ovalid <= 0; done <= 0;
    end else begin
      ovalid <= 0; done <= 0;
      if (message_output) begin
        odata <= ciphertext; ovalid <= 1;
      end else if (beat_valid && final_round) begin
        odata <= {
          byte_swap(ld_output[127:64] ^ k0),
          byte_swap(ld_output[63:0] ^ k1)
        };
        ovalid <= 1; done <= 1;
      end
    end
  end

  always_ff @(posedge clk or posedge rst) begin
    if (rst) begin
      busy_q <= 0; ad_seen_q <= 0; ad_last_q <= 0; round_q <= 0; aead_phase_q <= INITIALIZE;
    end else begin
      if (start_fire) begin
        busy_q <= 1; ad_seen_q <= 0; ad_last_q <= 0; round_q <= 0; aead_phase_q <= INITIALIZE;
      end else if (input_fire) begin
        if (ad_fire) begin
          if (ad_skip) aead_phase_q <= WAIT_PT;
          else begin
            ad_seen_q <= 1; ad_last_q <= last; round_q <= 0; aead_phase_q <= AD_PERMUTE;
          end
        end else if (pt_fire) begin
          round_q <= 0; aead_phase_q <= last ? WAIT_FINAL : PT_PERMUTE;
        end
      end else if (final_launch) begin
        round_q <= 0; aead_phase_q <= FINALIZE;
      end else if (beat_valid) begin
        if (!last_round) round_q <= round_q + 1'b1;
        else begin
          round_q <= 0;
          case (aead_phase_q)
            INITIALIZE: aead_phase_q <= WAIT_AD;
            AD_PERMUTE: aead_phase_q <= ad_last_q ? WAIT_PT : WAIT_AD;
            PT_PERMUTE: aead_phase_q <= WAIT_PT;
            FINALIZE: busy_q <= 0;
            default: busy_q <= 0;
          endcase
        end
      end
    end
  end
endmodule
