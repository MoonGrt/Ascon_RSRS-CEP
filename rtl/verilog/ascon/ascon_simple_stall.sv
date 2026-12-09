`timescale 1ns/1ps
// NIST SP 800-232 Ascon-AEAD128 with streamed AD and plaintext.
// RSRS-style randomized round duration with one real S-box/diffusion
// commit on the final cycle. Earlier cycles run full S-box/Linear dummy
// computations whose results are discarded. The LFSR does not use ASCON state.
// hclk is unused.
module ascon #(
  parameter logic [127:0] RANDOM_SEED = 128'h6a09e667f3bcc909bb67ae854a6e35c9
)(
  input wire clk, hclk, rst, en, last, ivalid,
  input wire [127:0] key, idata,
  output logic busy, done, iready, ovalid,
  output logic [127:0] odata
);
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
  wire final_launch = busy_q && aead_phase_q == WAIT_FINAL;
  wire beat_valid = busy_q && !rst &&
      (aead_phase_q == INITIALIZE || aead_phase_q == AD_PERMUTE ||
       aead_phase_q == PT_PERMUTE || aead_phase_q == FINALIZE);
  wire long_phase = aead_phase_q == INITIALIZE || aead_phase_q == FINALIZE;
  wire last_round = round_q == (long_phase ? 4'd11 : 4'd7);
  wire init_end = last_round && aead_phase_q == INITIALIZE;
  wire ad_end = last_round && aead_phase_q == AD_PERMUTE;
  wire final_round = last_round && aead_phase_q == FINALIZE;

  localparam logic [31:0] RNG_SEED = RANDOM_SEED[31:0] == 0 ? 32'd1 : RANDOM_SEED[31:0];
  logic [31:0] lfsr_q;
  logic [2:0] stall_left_q;
  logic split_round_q, linear_only_q;
  logic [3:0] linear_mask_q;
  wire sbox_last_beat = beat_valid && !linear_only_q && stall_left_q == 0;
  wire linear_active = beat_valid && split_round_q && linear_only_q;
  wire [3:0] linear_mask = linear_active ? lfsr_q[15:12] & ~linear_mask_q : 4'd0;
  wire linear_complete = linear_active && (&(linear_mask_q | linear_mask));
  wire real_round = split_round_q ? linear_complete : sbox_last_beat;
  wire stall_active = beat_valid && !real_round;
  wire split_next_round = start_fire ||
      (aead_phase_q == AD_PERMUTE && ad_last_q && round_q == 4'd6) ||
      (aead_phase_q == FINALIZE && round_q == 4'd10);
  wire schedule_enable = start_fire || (ad_fire && !ad_skip) || (pt_fire && !last) || final_launch || (real_round && !last_round);
  wire [2:0] new_stalls = split_next_round ? lfsr_q[2:0] : {2'b00, lfsr_q[3]};
  wire lfsr_feedback = ^(lfsr_q & 32'h80200003);
  always_ff @(posedge clk or posedge rst) begin
    if (rst) begin
      lfsr_q <= RNG_SEED; stall_left_q <= '0; split_round_q <= 0; linear_only_q <= 0; linear_mask_q <= '0;
    end else begin
      // Preserve both RSRS length sources: random S-box beats and the
      // random number of linear slots needed to cover all four mask bits.
      lfsr_q <= {lfsr_q[30:0], lfsr_feedback || lfsr_q[30:0] == '0};
      if (schedule_enable) begin
        stall_left_q <= new_stalls;
        split_round_q <= split_next_round;
      end else if (beat_valid && !linear_only_q && stall_left_q != 0) begin
        stall_left_q <= stall_left_q - 1'b1;
      end
      if (schedule_enable || linear_complete) linear_only_q <= 0;
      else if (split_round_q && sbox_last_beat) linear_only_q <= 1;
      if (split_round_q && sbox_last_beat) linear_mask_q <= '0;
      else if (linear_active) linear_mask_q <= linear_mask_q | linear_mask;
    end
  end

  assign busy = busy_q;
  assign iready = busy_q && !rst && (aead_phase_q == WAIT_AD || aead_phase_q == WAIT_PT);

  wire [3:0] constant_index = round_q + (long_phase ? 4'd0 : 4'd4);
  wire [63:0] constant_word;
  AsconRC64 u_rc (.round_i(constant_index), .constant_o(constant_word));
  wire [319:0] sbox_state;
  (* keep = "true", DONT_TOUCH = "TRUE" *) wire [319:0] ld_output;
  // Every S-box receives LFSR-only dummy data during a stall. The outputs
  // still exercise Linear, while the cryptographic state remains unchanged.
  wire [63:0] dummy_bits;
  for (genvar i = 0; i < 32; i++) begin : g_dummy_bits
    assign dummy_bits[i] = lfsr_q[i];
    assign dummy_bits[i+32] = lfsr_q[(17*i+6)%32];
  end
  for (genvar i = 0; i < 64; i++) begin : g_sbox
    wire [4:0] column = {state_q[256+i], state_q[192+i], state_q[128+i], state_q[64+i], state_q[i]};
    wire [4:0] real_input = column ^ {2'b00, constant_word[i], 2'b00};
    wire [4:0] dummy_input = {dummy_bits[(i+4)%64], dummy_bits[(i+3)%64], dummy_bits[(i+2)%64], dummy_bits[(i+1)%64], dummy_bits[i]};
    wire [4:0] sbox_input = stall_active ? dummy_input : real_input;
    AsconSboxLUT u_sbox (
      .data(sbox_input),
      .out({sbox_state[256+i], sbox_state[192+i], sbox_state[128+i], sbox_state[64+i], sbox_state[i]})
    );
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
    wire round_sel = real_round;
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
    end else if (real_round) begin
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
      end else if (real_round && final_round) begin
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
      end else if (real_round) begin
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
