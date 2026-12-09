`timescale 1ns/1ps

module AsconRC(input wire [3:0] round_i, output logic [7:0] constant_o);
  always_comb begin
    case (round_i)
      0: constant_o = 8'hf0; 1: constant_o = 8'he1;
      2: constant_o = 8'hd2; 3: constant_o = 8'hc3;
      4: constant_o = 8'hb4; 5: constant_o = 8'ha5;
      6: constant_o = 8'h96; 7: constant_o = 8'h87;
      8: constant_o = 8'h78; 9: constant_o = 8'h69;
      10: constant_o = 8'h5a; 11: constant_o = 8'h4b;
      default: constant_o = 8'd0;
    endcase
  end
endmodule

module AsconRC64(input wire [3:0] round_i, output logic [63:0] constant_o);
  always_comb begin
    case (round_i)
      0: constant_o = 64'hf0; 1: constant_o = 64'h e1;
      2: constant_o = 64'hd2; 3: constant_o = 64'hc3;
      4: constant_o = 64'hb4; 5: constant_o = 64'ha5;
      6: constant_o = 64'h96; 7: constant_o = 64'h87;
      8: constant_o = 64'h78; 9: constant_o = 64'h69;
      10: constant_o = 64'h5a; 11: constant_o = 64'h4b;
      default: constant_o = 64'd0;
    endcase
  end
endmodule

module AsconSboxLUT(input wire [4:0] data, output logic [4:0] out);
  always_comb begin
    case (data)
      5'h00: out=5'h04; 5'h01: out=5'h0b; 5'h02: out=5'h1f; 5'h03: out=5'h14;
      5'h04: out=5'h1a; 5'h05: out=5'h15; 5'h06: out=5'h09; 5'h07: out=5'h02;
      5'h08: out=5'h1b; 5'h09: out=5'h05; 5'h0a: out=5'h08; 5'h0b: out=5'h12;
      5'h0c: out=5'h1d; 5'h0d: out=5'h03; 5'h0e: out=5'h06; 5'h0f: out=5'h1c;
      5'h10: out=5'h1e; 5'h11: out=5'h13; 5'h12: out=5'h07; 5'h13: out=5'h0e;
      5'h14: out=5'h00; 5'h15: out=5'h0d; 5'h16: out=5'h11; 5'h17: out=5'h18;
      5'h18: out=5'h10; 5'h19: out=5'h0c; 5'h1a: out=5'h01; 5'h1b: out=5'h19;
      5'h1c: out=5'h16; 5'h1d: out=5'h0a; 5'h1e: out=5'h0f; 5'h1f: out=5'h17;
      default: out=5'd0;
    endcase
  end
endmodule

module AsconSboxGate(input wire [4:0] data, output logic [4:0] out);
  wire [4:0] a, b, c;
  // Step 1: Linear transformation
  assign a = {data[4] ^ data[0], data[3], data[2] ^ data[3], data[1], data[0] ^ data[1]};
  // Step 2: Nonlinear transformation
  assign b = (~{a[3:0], a[4]}) & {a[2:0], a[4:3]};
  assign c = a ^ b;
  // Step 3: Final linear transformation
  assign out = {c[4] ^ c[0], c[3] ^ c[4], ~c[2], c[1] ^ c[2], c[0]};
endmodule

module AsconLinear(input wire [319:0] data, output wire [319:0] out);
  wire [63:0] x0=data[319:256], x1=data[255:192], x2=data[191:128], x3=data[127:64], x4=data[63:0];
  assign out[319:256] = x0 ^ {x0[18:0],x0[63:19]} ^ {x0[27:0],x0[63:28]};
  assign out[255:192] = x1 ^ {x1[60:0],x1[63:61]} ^ {x1[38:0],x1[63:39]};
  assign out[191:128] = x2 ^ {x2[0],x2[63:1]} ^ {x2[5:0],x2[63:6]};
  assign out[127:64] = x3 ^ {x3[9:0],x3[63:10]} ^ {x3[16:0],x3[63:17]};
  assign out[63:0] = x4 ^ {x4[6:0],x4[63:7]} ^ {x4[40:0],x4[63:41]};
endmodule
