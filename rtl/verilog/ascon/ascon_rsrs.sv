`timescale 1ns/1ps
// NIST SP 800-232 Ascon-AEAD128 encryption with streamed AD and plaintext.
// Start with nonce on idata when en && !busy. AD then PT use ivalid && iready.
// A last beat carries 0..15 bytes, with the count in idata[3:0]. An exact
// 16-byte multiple ends with an extra zero-byte last beat. ovalid marks each
// ciphertext block and the final tag; done marks only the tag.
// Rounds use randomized two-column S-box groups and randomized linear slots.
// hclk is retained for interface compatibility; this variant uses only clk.
module ascon #(
  parameter logic [127:0] RANDOM_SEED = 128'h6a09e667f3bcc909bb67ae854a6e35c9
)(
  input wire clk, hclk, rst, en, last, ivalid,
  input wire [127:0] key, idata,
  output logic busy, done, iready, ovalid,
  output logic [127:0] odata
);
  wire core_clk = clk;
  wire core_rst = rst;
  logic [127:0] response_data_q;
  wire core_ready, input_fire;
  assign odata = response_data_q;

  localparam logic [63:0] IV = 64'h00001000808c0001;
  function automatic logic [63:0] byte_swap(input logic [63:0] value);
    for (integer b = 0; b < 8; b = b + 1)
      byte_swap[8*b +: 8] = value[8*(7-b) +: 8];
  endfunction
  wire [63:0] k0, k1, n0, n1;
  assign k0 = byte_swap(key[127:64]);
  assign k1 = byte_swap(key[63:0]);
  assign n0 = byte_swap(idata[127:64]);
  assign n1 = byte_swap(idata[63:0]);
  typedef enum logic [2:0] {INITIALIZE, WAIT_AD, AD_PERMUTE, WAIT_PT, PT_PERMUTE, WAIT_FINAL, FINALIZE} aead_phase_t;
  aead_phase_t aead_phase_q;
  logic busy_q;
  logic ad_seen_q, ad_last_q;
  logic [3:0] round_q;
  logic [319:0] state_q;
  logic split_round_q = 'b0;
  logic linear_only_q = '0;
  logic [3:0] linear_mask_q = '0;

  assign busy = busy_q;
  wire start_fire = en && !busy_q && !rst;
  wire ad_fire = input_fire && aead_phase_q == WAIT_AD;
  wire pt_fire = input_fire && aead_phase_q == WAIT_PT;
  wire [3:0] tail_bytes = idata[3:0];
  wire ad_skip = ad_fire && last && tail_bytes == 0 && !ad_seen_q;
  wire ad_launch = ad_fire && !ad_skip;
  wire pt_launch = pt_fire && !last;
  wire final_launch = busy_q && aead_phase_q == WAIT_FINAL;
  assign core_ready = busy_q && (aead_phase_q == WAIT_AD || aead_phase_q == WAIT_PT);
  assign iready = !rst && core_ready;
  assign input_fire = ivalid && iready;
  wire long_phase = aead_phase_q == INITIALIZE || aead_phase_q == FINALIZE;
  wire last_round = round_q == (long_phase ? 4'd11 : 4'd7);
  wire init_end = last_round && aead_phase_q == INITIALIZE;
  wire ad_end = last_round && aead_phase_q == AD_PERMUTE;
  wire final_round = aead_phase_q == FINALIZE && last_round;
  wire beat_valid = busy_q && (aead_phase_q == INITIALIZE || aead_phase_q == AD_PERMUTE || aead_phase_q == PT_PERMUTE || aead_phase_q == FINALIZE);
  wire random_linear = beat_valid && split_round_q;
  wire sbox_last_beat = beat_valid && !linear_only_q && schedule_done;
  wire linear_active = random_linear && linear_only_q;
  wire split_next_round = start_fire ||
      (aead_phase_q == AD_PERMUTE && ad_last_q && round_q == 4'd6) ||
      (aead_phase_q == FINALIZE && round_q == 4'd10);

  localparam RNG_WIDTH = 32;
  localparam logic [31:0] RNG_POLY = 32'h80200003;
  localparam logic [31:0] RNG_SEED = RANDOM_SEED[31:0] == 0 ? 32'd1 : RANDOM_SEED[31:0];
  logic [31:0] lfsr = RNG_SEED;
  wire [RNG_WIDTH-2:0] lfsr_shift = lfsr[RNG_WIDTH-2:0];
  wire lfsr_feedback = ^(lfsr & RNG_POLY) ^ (busy_q && last_round && state_q[0]);
  wire [63:0] dummy_bits, exec_cols;
  wire schedule_done;
  wire [3:0] linear_mask = linear_active ? lfsr[15:12] & ~linear_mask_q : 4'd0;
  wire [3:0] linear_mask_next = linear_mask_q | linear_mask;
  wire finish_beat = random_linear ? linear_active && (&linear_mask_next) : sbox_last_beat;
  wire schedule_enable = start_fire || ad_launch || pt_launch || final_launch || (finish_beat && !last_round);
  function automatic logic [7:0] schedule_budget(input logic [2:0] length_minus_one);
    case (length_minus_one)
      3'd1: schedule_budget = {5'd16, 3'd0};
      3'd2: schedule_budget = {5'd10, 3'd2};
      3'd3: schedule_budget = {5'd8,  3'd0};
      3'd4: schedule_budget = {5'd6,  3'd2};
      3'd5: schedule_budget = {5'd5,  3'd2};
      3'd6: schedule_budget = {5'd4,  3'd4};
      3'd7: schedule_budget = {5'd4,  3'd0};
      default: schedule_budget = 8'd0;
    endcase
  endfunction
  logic [2:0] schedule_phase_q = 3'd0, schedule_target_q = 3'd0;
  logic [4:0] schedule_nominal_q = 5'd0, schedule_origin_q = 5'd0, schedule_cursor_q = 5'd0;
  logic schedule_random_valid_q = 1'b0, schedule_single_q = 1'b0;
  wire schedule_random_done = schedule_random_valid_q && schedule_phase_q == schedule_target_q;
  assign schedule_done = schedule_random_done || schedule_single_q;
  wire [2:0] schedule_length = split_next_round ? lfsr[2:0] : {2'b00, lfsr[3]};
  wire schedule_single = schedule_length == 3'd0;
  wire schedule_random_launch = schedule_enable && !schedule_single;
  wire [2:0] schedule_budget_target = schedule_random_launch ? schedule_length : schedule_target_q;
  wire [7:0] schedule_budget_word = schedule_budget(schedule_target_q);
  wire [4:0] schedule_stride = schedule_budget_word[7:3];
  wire [2:0] schedule_remainder = schedule_budget_word[2:0];
  wire [4:0] schedule_nominal_next = schedule_nominal_q + schedule_stride + {4'd0, schedule_phase_q < schedule_remainder};
  wire [4:0] schedule_random_base = lfsr[4:0];
  wire [4:0] schedule_jitter = {
      1'b0,
      (schedule_budget_target < 3'd2) && lfsr[8],
      (schedule_budget_target < 3'd4) && lfsr[7],
      lfsr[6:5]
  };
  wire [4:0] schedule_nominal_cut = schedule_random_launch ? schedule_random_base : schedule_nominal_next;
  wire [4:0] schedule_cut = schedule_nominal_cut + schedule_jitter;
  wire [4:0] schedule_hi = schedule_random_done ? schedule_origin_q : schedule_cut;
  wire schedule_wrap = schedule_hi < schedule_cursor_q;
  wire schedule_single_active = schedule_single_q && beat_valid && !linear_only_q;
  wire schedule_random_active = schedule_random_valid_q && beat_valid && !linear_only_q;
  for (genvar group = 0; group < 32; group++) begin : g_schedule_group
    localparam logic [4:0] GROUP_INDEX = 5'(group);
    wire in_interval = schedule_wrap ^ (GROUP_INDEX < schedule_cursor_q) ^ (GROUP_INDEX < schedule_hi);
    wire selected = schedule_single_active || (schedule_random_active && in_interval);
    assign exec_cols[2*group +: 2] = {2{selected}};
  end
  always_ff @(posedge core_clk) begin
    if (core_rst) begin
      lfsr <= RNG_SEED; schedule_single_q <= 0; schedule_random_valid_q <= 0; schedule_target_q <= 0; schedule_origin_q <= 0; schedule_phase_q <= 0; schedule_nominal_q <= 0; schedule_cursor_q <= 0;
    end else begin
      // Keep the shared LFSR running even if state feedback cancels its last bit.
      lfsr <= {lfsr_shift, lfsr_feedback || lfsr_shift == '0};
      schedule_single_q <= schedule_enable && schedule_single;
      if (schedule_enable || schedule_random_done) schedule_random_valid_q <= schedule_random_launch;
      if (schedule_random_launch) begin
        schedule_target_q <= schedule_length;
        schedule_origin_q <= schedule_cut;
      end
      if (schedule_random_launch || (schedule_random_valid_q && !schedule_random_done)) begin
        schedule_phase_q <= schedule_random_launch ? 3'd0 : schedule_phase_q + 1'b1;
        schedule_nominal_q <= schedule_nominal_cut;
        schedule_cursor_q <= schedule_cut;
      end
    end
  end

  always_ff @(posedge core_clk or posedge core_rst) begin
    if (core_rst) begin
      {split_round_q, linear_only_q, linear_mask_q} <= '0;
    end else begin
      if (schedule_enable) split_round_q <= split_next_round;
      if (schedule_enable || (linear_active && finish_beat)) linear_only_q <= 0;
      else if (random_linear && sbox_last_beat) linear_only_q <= 1;
      if (random_linear && sbox_last_beat) linear_mask_q <= '0;
      else if (linear_active) linear_mask_q <= linear_mask_next;
    end
  end
  for (genvar i = 0; i < 32; i++) assign {dummy_bits[i+32], dummy_bits[i]} = {lfsr[(17*i+6)%32], lfsr[i]};

  wire [63:0] constant_word;
  wire [3:0] constant_index = round_q + (long_phase ? 4'd0 : 4'd4);
  AsconRC64 u_rc (.round_i(constant_index), .constant_o(constant_word));
  wire [319:0] sbox_state, ld_input, ld_output;
  wire [4:0] sbox_output [0:63];
  for (genvar i = 0; i < 64; i++) begin : g_sbox
    wire [4:0] column = {state_q[256+i], state_q[192+i], state_q[128+i], state_q[64+i], state_q[i]};
    wire [4:0] real_input = column ^ {2'b00, constant_word[i], 2'b00};
    wire [4:0] dummy_input = {dummy_bits[(i+4)%64], dummy_bits[(i+3)%64], dummy_bits[(i+2)%64], dummy_bits[(i+1)%64], dummy_bits[i]};
    wire [4:0] sbox_input = exec_cols[i] ? real_input : dummy_input;
`ifdef ASCON_ASIC
    AsconSboxGate u_sbox (.data(sbox_input), .out(sbox_output[i]));
`else
    AsconSboxLUT u_sbox (.data(sbox_input), .out(sbox_output[i]));
`endif
    assign {sbox_state[256+i], sbox_state[192+i], sbox_state[128+i], sbox_state[64+i], sbox_state[i]} = exec_cols[i] ? sbox_output[i] : column;
  end
  // x4 is diffused on the last S-box beat; only x0..x3 need random word slots.
  assign ld_input[63:0] = sbox_state[63:0];
  for (genvar word = 1; word < 5; word++) begin : g_linear_word
    wire real_word = !random_linear || linear_mask[word-1];
    // assign ld_input[64*word +: 64] = real_word ? sbox_state[64*word +: 64] : dummy_bits;
    for (genvar b = 0; b < 64; b++)
      assign ld_input[64*word+b] = (((b*13 + word*7) % 64) < 14) ? (real_word ? sbox_state[64*word+b] : dummy_bits[(b + 13*word + 1) % 64]) : sbox_state[64*word+b];
  end
  AsconLinear u_linear (.data(ld_input), .out(ld_output));

  wire [319:0] round_xor = {
    64'd0, 64'd0, 64'd0,
    k0 & {64{init_end}},
    (k1 & {64{init_end}}) | {ad_end && ad_last_q, 63'd0}
  };
  wire [319:0] round_writeback = ld_output ^ round_xor;
  wire [4:0] linear_commit = {linear_mask, sbox_last_beat && random_linear} | {5{finish_beat && !random_linear}};
  wire [127:0] byte_mask, padding;
  for (genvar b = 0; b < 16; b++) begin : g_input_byte
    localparam logic [3:0] BYTE_INDEX = 4'(b);
    assign byte_mask[127-8*b -: 8] = {8{!last || BYTE_INDEX < tail_bytes}};
    assign padding[127-8*b -: 8] = {7'd0, last && BYTE_INDEX == tail_bytes};
  end
  wire [127:0] absorb_data = (idata & byte_mask) ^ padding;
  wire [127:0] rate_data = {byte_swap(state_q[319:256]), byte_swap(state_q[255:192])};
  wire [127:0] absorbed_rate = rate_data ^ absorb_data;
  // Padding is in an invalid byte and is removed by the ciphertext mask.
  wire [127:0] ciphertext = absorbed_rate & byte_mask;
  wire message_output = pt_fire && (!last || tail_bytes != 0);
  wire [4:0] input_commit = {{2{input_fire && !ad_skip}}, {2{pt_fire && last}}, ad_skip};
  wire [319:0] input_state = {byte_swap(absorbed_rate[127:64]), byte_swap(absorbed_rate[63:0]),
                              state_q[191:128] ^ k0, state_q[127:64] ^ k1,
                              state_q[63:0] ^ 64'h8000000000000000};

`ifdef ASCON_ASIC
  wire [319:0] asic_start_state = {IV, k0, k1, n0, n1};
  for (genvar word = 0; word < 5; word++) begin : g_asic_state
    wire load_sel = start_fire;
    wire input_sel = !load_sel && input_commit[word];
    wire linear_sel = !load_sel && !input_sel && linear_commit[word];
    wire sbox_sel = !(load_sel || input_sel || linear_sel);
    always_ff @(posedge core_clk) begin
      state_q[64*word +: 64] <=
          ({64{load_sel}} & asic_start_state[64*word +: 64]) |
          ({64{input_sel}} & input_state[64*word +: 64]) |
          ({64{linear_sel}} & round_writeback[64*word +: 64]) |
          ({64{sbox_sel}} & sbox_state[64*word +: 64]);
    end
  end
`else
  always_ff @(posedge core_clk) begin
    if (start_fire) state_q <= {IV, k0, k1, n0, n1};
    else for (int word = 0; word < 5; word++) begin
      if (input_commit[word]) state_q[64*word +: 64] <= input_state[64*word +: 64];
      else if (linear_commit[word]) state_q[64*word +: 64] <= round_writeback[64*word +: 64];
      // sbox_state already preserves columns that were not selected this cycle.
      else state_q[64*word +: 64] <= sbox_state[64*word +: 64];
    end
  end
`endif
  always_ff @(posedge core_clk or posedge core_rst) begin
    if (core_rst) begin
      {ovalid, done, response_data_q} <= '0;
    end else begin
      ovalid <= message_output || (finish_beat && final_round);
      done <= finish_beat && final_round;
      if (message_output) begin
        response_data_q <= ciphertext;
      end
      if (final_round && linear_mask[0]) response_data_q[127:64] <= byte_swap(ld_output[127:64] ^ k0);
      if (final_round && sbox_last_beat) response_data_q[63:0] <= byte_swap(ld_output[63:0] ^ k1);
    end
  end
  always_ff @(posedge core_clk or posedge core_rst) begin
    if (core_rst) begin
      {busy_q, ad_seen_q, ad_last_q, round_q} <= '0; aead_phase_q <= INITIALIZE;
    end else begin
      if (start_fire) begin
        busy_q <= 1'b1; round_q <= '0; ad_seen_q <= 0; ad_last_q <= 0; aead_phase_q <= INITIALIZE;
      end else if (input_fire) begin
        if (ad_fire) begin
          if (ad_skip) aead_phase_q <= WAIT_PT;
          else begin
            ad_seen_q <= 1; round_q <= 0; ad_last_q <= last; aead_phase_q <= AD_PERMUTE;
          end
        end else if (pt_fire) begin
          round_q <= 0; aead_phase_q <= last ? WAIT_FINAL : PT_PERMUTE;
        end
      end else if (final_launch) begin
        round_q <= 0; aead_phase_q <= FINALIZE;
      end else if (finish_beat) begin
        round_q <= last_round ? 4'd0 : round_q + 1'b1;
        if (last_round) begin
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
