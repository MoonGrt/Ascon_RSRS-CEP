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
