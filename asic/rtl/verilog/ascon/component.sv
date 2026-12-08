`timescale 1ns/1ps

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
