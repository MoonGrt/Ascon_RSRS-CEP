`timescale 1ns/1ps

// Half-duplex LBUS transport. The host transfers high then low halfwords;
// the CPU uses whole 32-bit words. Both directions share a four-word FIFO.
module SaseboWordLink (
    input  wire        clk_i,
    input  wire        rst_ni,
    input  wire        req_i,
    input  wire        we_i,
    input  wire [11:0] addr_i,
    input  wire [31:0] wdata_i,
    input  wire [3:0]  be_i,
    output wire        ready_o,
    output wire [31:0] rdata_o,
    output wire        error_o,
    input  wire [15:0] lbus_di_a,
    output wire [15:0] lbus_do,
    input  wire        lbus_wrn,
    input  wire        lbus_rdn,
    output reg         soft_reset_o
);
    (* ram_style = "distributed" *) reg [15:0] fifo_hi [0:3];
    (* ram_style = "distributed" *) reg [15:0] fifo_lo [0:3];
    reg [1:0] write_index_q, read_index_q, cpu_read_index_q;
    reg [2:0] count_q;
    reg rx_mode_q, half_q;
    reg wrn_q, rdn_q;
    reg addr_status_q, addr_data_q, addr_reset_q;
    reg write_accepted_q, host_tx_read_q, cpu_rx_read_q;
    reg [12:0] host_status_q, cpu_status_q;

    wire empty = count_q == 3'd0 && !half_q;
    wire not_full = count_q != 3'd4;
    wire rx_ready = rx_mode_q && not_full;
    wire tx_valid = !rx_mode_q && count_q != 3'd0;
    wire rx_valid = rx_mode_q && count_q != 3'd0;
    wire tx_ready = !rx_mode_q && not_full;
    wire [3:0] rx_free = rx_mode_q ? 4'd4 - {1'b0, count_q} - {3'd0, half_q} : 4'd0;
    wire [3:0] tx_count = rx_mode_q ? 4'd0 : {1'b0, count_q};
    wire [12:0] status = {empty, tx_count, rx_free, tx_ready, rx_valid, tx_valid, rx_ready};
    wire host_write_start = wrn_q && !lbus_wrn;
    wire host_write_end = !wrn_q && lbus_wrn;
    wire host_read_start = rdn_q && !lbus_rdn;
    wire host_read_end = !rdn_q && lbus_rdn;
    wire host_accept_rx = host_write_start && addr_data_q && rx_ready;
    wire host_reset = host_write_end && addr_reset_q;

    wire cpu_is_status = addr_i == 12'h000;
    wire cpu_is_data = addr_i == 12'h004;
    wire cpu_is_direction = addr_i == 12'h008;
    wire cpu_read_rx = req_i && !we_i && cpu_is_data && rx_valid;
    wire cpu_write_tx = req_i && we_i && cpu_is_data && (&be_i) && tx_ready;
    wire cpu_change_direction = req_i && we_i && cpu_is_direction && be_i[0] &&
                                empty && !write_accepted_q && !host_accept_rx;
    wire host_rx_half = host_write_end && write_accepted_q;
    wire host_tx_half = host_read_end && host_tx_read_q;
    wire fifo_push = cpu_write_tx || (host_rx_half && half_q);
    wire fifo_pop = cpu_read_rx || (host_tx_half && half_q);
    wire host_capture = !lbus_wrn && (host_accept_rx || write_accepted_q);
    wire [1:0] fifo_read_index = rx_mode_q ? cpu_read_index_q : read_index_q;
    wire [15:0] read_hi = fifo_hi[fifo_read_index];
    wire [15:0] read_lo = fifo_lo[fifo_read_index];

    assign ready_o = 1'b1;
    assign error_o = req_i && !(cpu_is_data || (we_i ? cpu_is_direction : cpu_is_status));
    assign rdata_o = cpu_rx_read_q ? {read_hi, read_lo} : {19'd0, cpu_status_q};
    assign lbus_do = host_tx_read_q ? (half_q ? read_lo : read_hi) : {3'd0, host_status_q};

    // Host writes fill one lane at a time while WRn is low. Only the end of
    // the low-half write makes the word visible to the CPU.
    always @(posedge clk_i) begin
        if (rst_ni && !host_reset) begin
            if (cpu_write_tx || (host_capture && !half_q))
                fifo_hi[write_index_q] <= cpu_write_tx ? wdata_i[31:16] : lbus_di_a;
            if (cpu_write_tx || (host_capture && half_q))
                fifo_lo[write_index_q] <= cpu_write_tx ? wdata_i[15:0] : lbus_di_a;
            if (cpu_read_rx) cpu_read_index_q <= read_index_q;
        end
    end

    always @(posedge clk_i or negedge rst_ni) begin
        if (!rst_ni) begin
            wrn_q <= 1'b1;
            rdn_q <= 1'b1;
            addr_status_q <= 1'b0;
            addr_data_q <= 1'b0;
            addr_reset_q <= 1'b0;
        end else begin
            wrn_q <= lbus_wrn;
            rdn_q <= lbus_rdn;
            if (lbus_wrn && lbus_rdn) begin
                addr_status_q <= lbus_di_a == 16'h0000;
                addr_data_q <= lbus_di_a == 16'h0002;
                addr_reset_q <= lbus_di_a == 16'h0004;
            end
        end
    end

    always @(posedge clk_i or negedge rst_ni) begin
        if (!rst_ni) begin
            soft_reset_o <= 1'b0;
            rx_mode_q <= 1'b0;
            half_q <= 1'b0;
            count_q <= 3'd0;
            write_index_q <= 2'd0;
            read_index_q <= 2'd0;
            write_accepted_q <= 1'b0;
            host_tx_read_q <= 1'b0;
            cpu_rx_read_q <= 1'b0;
            host_status_q <= 13'd0;
            cpu_status_q <= 13'd0;
        end else begin
            soft_reset_o <= host_reset;
            if (host_reset) begin
                rx_mode_q <= 1'b0;
                half_q <= 1'b0;
                count_q <= 3'd0;
                write_index_q <= 2'd0;
                read_index_q <= 2'd0;
                write_accepted_q <= 1'b0;
                host_tx_read_q <= 1'b0;
                cpu_rx_read_q <= 1'b0;
                host_status_q <= 13'd0;
                cpu_status_q <= 13'd0;
            end else begin
                if (cpu_change_direction) rx_mode_q <= wdata_i[0];
                if (host_write_start) write_accepted_q <= host_accept_rx;
                if (host_write_end) write_accepted_q <= 1'b0;
                if (host_rx_half || host_tx_half) half_q <= !half_q;
                if (fifo_push) write_index_q <= write_index_q + 2'd1;
                if (fifo_pop) read_index_q <= read_index_q + 2'd1;
                if (fifo_push && !fifo_pop) count_q <= count_q + 3'd1;
                if (fifo_pop && !fifo_push) count_q <= count_q - 3'd1;

                if (host_read_start) begin
                    host_tx_read_q <= addr_data_q && tx_valid;
                    host_status_q <= addr_status_q ? status : 13'd0;
                end
                if (host_read_end) host_tx_read_q <= 1'b0;
                cpu_rx_read_q <= cpu_read_rx;
                if (req_i && !we_i) cpu_status_q <= cpu_is_status ? status : 13'd0;
            end
        end
    end
endmodule


module AsconLbusFsm #(
    parameter logic [127:0] RANDOM_SEED = 128'h6a09e667f3bcc909bb67ae854a6e35c9
) (
    input  logic        clk_i,
    input  logic        hclk_i,
    input  logic        rst_ni,
    input  logic [15:0] lbus_di_a,
    output logic [15:0] lbus_do,
    input  logic        lbus_wrn,
    input  logic        lbus_rdn,
    output wire         trig
);
    typedef enum logic [1:0] {IDLE, WAIT_BUSY, RUNNING} phase_t;
    phase_t phase_q;
    logic [15:0] address_q, data_q;
    logic wrn_q, soft_reset_q, result_valid_q, en_q;
    logic stream_q;
    logic [2:0] stream_beat_q;
    logic [127:0] key_q, nonce_q, ad_q, pt_q;
    logic [31:0] input_valid_q;
    wire [127:0] core_key, core_nonce, core_ad, core_pt;
    logic [31:0] running_cycles_q, result_cycles_q;
    wire core_busy, core_done, core_iready, core_ovalid;
    wire [127:0] core_odata;
    logic [127:0] core_ct;
    wire [127:0] core_tag = core_odata;
    wire raw_core_rst_ni = rst_ni && !soft_reset_q;
    (* ASYNC_REG = "TRUE" *) logic [1:0] hclk_reset_release;
    always_ff @(posedge hclk_i or negedge raw_core_rst_ni) begin
        if (!raw_core_rst_ni) hclk_reset_release <= 2'b00;
        else hclk_reset_release <= {hclk_reset_release[0], 1'b1};
    end
    wire core_rst_ni = hclk_reset_release[1];
    wire host_write = !wrn_q && lbus_wrn;
    wire host_reset = host_write && address_q == 16'h0002 && data_q[2];
    wire busy = phase_q != IDLE || core_busy;
    wire host_start = host_write && address_q == 16'h0002 && data_q[0] &&
                      !data_q[2] && !busy && !soft_reset_q;
    wire [3:0] input_bank = {address_q[15:4] == 12'h014, address_q[15:4] == 12'h012,
                             address_q[15:4] == 12'h011, address_q[15:4] == 12'h010};
    wire input_write = host_write && !address_q[0] && (|input_bank) && !busy;
    wire store_input = rst_ni && !host_reset && !soft_reset_q && input_write;
    wire output_address = !address_q[0] && address_q[15:5] == 11'h00c;

    // Reset invalidates each word. Unwritten words retain the protocol's
    // logical zero value at the core interface.
    for (genvar word = 0; word < 8; word++) begin : g_input_words
        localparam int HIGH = 127 - 16*word;
        assign core_key[HIGH -: 16]   = input_valid_q[word]    ? key_q[HIGH -: 16]   : 16'b0;
        assign core_nonce[HIGH -: 16] = input_valid_q[8+word]  ? nonce_q[HIGH -: 16] : 16'b0;
        assign core_ad[HIGH -: 16]    = input_valid_q[16+word] ? ad_q[HIGH -: 16]    : 16'b0;
        assign core_pt[HIGH -: 16]    = input_valid_q[24+word] ? pt_q[HIGH -: 16]    : 16'b0;
    end

    wire core_ivalid = stream_q && stream_beat_q < 3'd4;
    wire core_last = stream_beat_q[0];
    wire [127:0] core_idata = en_q ? core_nonce :
        stream_beat_q == 3'd0 ? core_ad :
        stream_beat_q == 3'd2 ? core_pt : 128'd0;

    ascon #(
        .RANDOM_SEED(RANDOM_SEED)
    ) u_ascon (
        .clk(clk_i), .hclk(hclk_i), .rst(!core_rst_ni), .en(en_q),
        .last(core_last), .key(core_key), .idata(core_idata),
        .ivalid(core_ivalid), .iready(core_iready),
        .busy(core_busy), .done(core_done), .ovalid(core_ovalid), .odata(core_odata)
    );
    // The physical probe remains low throughout the actual core busy span.
    assign trig = !busy;

    logic [15:0] read_data;
    always_comb begin
        read_data = 16'd0;
        case (address_q)
            16'h0002: read_data = {15'd0, busy};
            16'h0004: read_data = 16'h8600;
            16'h0006: read_data = {14'd0, busy, result_valid_q};
            16'h0008: read_data = result_cycles_q[15:0];
            16'h000a: read_data = result_cycles_q[31:16];
            16'hfffc: read_data = 16'hac02;
            // No runtime seeding or seed errors exist in the pure interface.
            16'h0212: read_data = {12'd0, 1'b0, busy, 1'b0, !busy};
            default: begin
                if (output_address && result_valid_q) begin
                    if (address_q[4]) read_data = core_tag[127-16*address_q[3:1] -: 16];
                    else read_data = core_ct[127-16*address_q[3:1] -: 16];
                end
            end
        endcase
    end

    // Preserve the controller's multiplexed address/data framing. The WRn
    // rising edge consumes the old address and the data sampled while low.
    always_ff @(posedge clk_i or negedge rst_ni) begin
        if (!rst_ni) begin
            address_q <= 16'd0;
            wrn_q <= 1'b1;
            lbus_do <= 16'd0;
        end else begin
            wrn_q <= lbus_wrn;
            if (lbus_wrn) address_q <= lbus_di_a;
            if (!lbus_rdn) lbus_do <= read_data;
        end
    end

    // Data registers have clock enables but no reset value.
    always_ff @(posedge clk_i) begin
        if (rst_ni && !lbus_wrn) data_q <= lbus_di_a;
        if (store_input) begin
            if (input_bank[0]) key_q[127-16*address_q[3:1] -: 16] <= data_q;
            if (input_bank[1]) nonce_q[127-16*address_q[3:1] -: 16] <= data_q;
            if (input_bank[2]) ad_q[127-16*address_q[3:1] -: 16] <= data_q;
            if (input_bank[3]) pt_q[127-16*address_q[3:1] -: 16] <= data_q;
        end
    end

    always_ff @(posedge clk_i or negedge rst_ni) begin
        if (!rst_ni) begin
            phase_q <= IDLE;
            soft_reset_q <= 0; result_valid_q <= 0; en_q <= 0;
            stream_q <= 0; stream_beat_q <= 0;
            core_ct <= 0;
            input_valid_q <= 0;
            running_cycles_q <= 0; result_cycles_q <= 0;
        end else begin
            soft_reset_q <= host_reset;
            en_q <= 0;
            if (host_reset || soft_reset_q) begin
                phase_q <= IDLE; result_valid_q <= 0;
                stream_q <= 0; stream_beat_q <= 0;
                core_ct <= 0;
                input_valid_q <= 0;
                running_cycles_q <= 0; result_cycles_q <= 0;
            end else begin
                // Busy input writes and repeat STARTs are intercepted here,
                // matching the old public-LBUS behavior. Legacy seed slots
                // (including the old clear-error bit) are harmless no-ops.
                if (input_write) begin
                    result_valid_q <= 0;
                    for (integer bank = 0; bank < 4; bank++)
                        if (input_bank[bank])
                            input_valid_q[{2'(bank), address_q[3:1]}] <= 1'b1;
                end
                if (core_busy) running_cycles_q <= running_cycles_q + 1'b1;
                if (en_q) stream_q <= 1'b1;
                if (core_ivalid && core_iready) stream_beat_q <= stream_beat_q + 1'b1;
                if (core_ovalid && !core_done) core_ct <= core_odata;
                if (host_start) begin
                    en_q <= 1;
                    stream_q <= 0;
                    stream_beat_q <= 0;
                    phase_q <= WAIT_BUSY;
                    result_valid_q <= 0;
                    result_cycles_q <= 0; running_cycles_q <= 0;
                end else if (core_done && core_ovalid && phase_q != IDLE) begin
                    // Publish both captured output beats after the final tag.
                    phase_q <= IDLE;
                    result_valid_q <= 1;
                    result_cycles_q <= running_cycles_q;
                end else if (phase_q == WAIT_BUSY && core_busy) phase_q <= RUNNING;
            end
        end
    end
endmodule
