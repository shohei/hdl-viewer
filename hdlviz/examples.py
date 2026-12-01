"""Built-in example designs."""

VERILOG = {
    "Full adder (gates)": """// 1-bit full adder built from gate primitives and continuous assignments
module full_adder (
    input  wire a,
    input  wire b,
    input  wire cin,
    output wire sum,
    output wire cout
);
    wire t1, t2, t3;

    xor g1 (t1, a, b);
    and g2 (t2, a, b);
    and g3 (t3, t1, cin);

    assign sum  = t1 ^ cin;
    assign cout = t2 | t3;
endmodule
""",
    "4-bit counter (async reset, enable)": """module counter #(parameter WIDTH = 4) (
    input  wire             clk,
    input  wire             rst_n,
    input  wire             en,
    output reg [WIDTH-1:0]  count,
    output wire             overflow
);
    assign overflow = &count & en;

    always @(posedge clk or negedge rst_n) begin
        if (!rst_n)
            count <= 0;
        else if (en)
            count <= count + 1'b1;
    end
endmodule
""",
    "4:1 multiplexer (case)": """module mux4 (
    input  wire [7:0] d0, d1, d2, d3,
    input  wire [1:0] sel,
    output reg  [7:0] y
);
    always @(*) begin
        case (sel)
            2'b00:   y = d0;
            2'b01:   y = d1;
            2'b10:   y = d2;
            default: y = d3;
        endcase
    end
endmodule
""",
    "Tiny ALU": """module alu (
    input  wire [3:0] a,
    input  wire [3:0] b,
    input  wire [1:0] op,
    output wire [3:0] y,
    output wire       zero
);
    assign y = (op == 2'd0) ? a + b :
               (op == 2'd1) ? a - b :
               (op == 2'd2) ? a & b :
                              a | b;
    assign zero = (y == 4'd0);
endmodule
""",
    "Ripple-carry adder (hierarchy)": """module full_adder (input a, input b, input cin, output sum, output cout);
    assign sum  = a ^ b ^ cin;
    assign cout = (a & b) | (cin & (a ^ b));
endmodule

module adder4 (
    input  [3:0] x,
    input  [3:0] y,
    input        ci,
    output [3:0] s,
    output       co
);
    wire c1, c2, c3;
    full_adder fa0 (.a(x[0]), .b(y[0]), .cin(ci), .sum(s[0]), .cout(c1));
    full_adder fa1 (.a(x[1]), .b(y[1]), .cin(c1), .sum(s[1]), .cout(c2));
    full_adder fa2 (.a(x[2]), .b(y[2]), .cin(c2), .sum(s[2]), .cout(c3));
    full_adder fa3 (.a(x[3]), .b(y[3]), .cin(c3), .sum(s[3]), .cout(co));
endmodule
""",
    "Shift register": """module shift_reg (
    input  wire       clk,
    input  wire       rst,
    input  wire       din,
    output reg  [3:0] q
);
    always @(posedge clk) begin
        if (rst) q <= 4'b0000;
        else     q <= {q[2:0], din};
    end
endmodule
""",
}

VHDL = {
    "Full adder": """library ieee;
use ieee.std_logic_1164.all;

entity full_adder is
    port (
        a, b, cin : in  std_logic;
        sum, cout : out std_logic
    );
end entity full_adder;

architecture rtl of full_adder is
    signal t : std_logic;
begin
    t    <= a xor b;
    sum  <= t xor cin;
    cout <= (a and b) or (t and cin);
end architecture rtl;
""",
    "4-bit counter (async reset, enable)": """library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

entity counter is
    generic (WIDTH : integer := 4);
    port (
        clk   : in  std_logic;
        rst   : in  std_logic;
        en    : in  std_logic;
        count : out std_logic_vector(WIDTH-1 downto 0)
    );
end entity counter;

architecture rtl of counter is
    signal cnt : unsigned(WIDTH-1 downto 0);
begin
    process (clk, rst)
    begin
        if rst = '1' then
            cnt <= (others => '0');
        elsif rising_edge(clk) then
            if en = '1' then
                cnt <= cnt + 1;
            end if;
        end if;
    end process;

    count <= std_logic_vector(cnt);
end architecture rtl;
""",
    "4:1 multiplexer (with/select)": """library ieee;
use ieee.std_logic_1164.all;

entity mux4 is
    port (
        d0, d1, d2, d3 : in  std_logic_vector(7 downto 0);
        sel            : in  std_logic_vector(1 downto 0);
        y              : out std_logic_vector(7 downto 0)
    );
end entity mux4;

architecture rtl of mux4 is
begin
    with sel select
        y <= d0 when "00",
             d1 when "01",
             d2 when "10",
             d3 when others;
end architecture rtl;
""",
    "Tiny ALU (process/case)": """library ieee;
use ieee.std_logic_1164.all;
use ieee.numeric_std.all;

entity alu is
    port (
        a, b : in  std_logic_vector(3 downto 0);
        op   : in  std_logic_vector(1 downto 0);
        y    : out std_logic_vector(3 downto 0)
    );
end entity alu;

architecture rtl of alu is
begin
    process (a, b, op)
    begin
        case op is
            when "00"   => y <= std_logic_vector(unsigned(a) + unsigned(b));
            when "01"   => y <= std_logic_vector(unsigned(a) - unsigned(b));
            when "10"   => y <= a and b;
            when others => y <= a or b;
        end case;
    end process;
end architecture rtl;
""",
    "Edge detector (2 entities)": """library ieee;
use ieee.std_logic_1164.all;

entity dff is
    port (clk, d : in std_logic; q : out std_logic);
end entity dff;

architecture rtl of dff is
begin
    process (clk)
    begin
        if rising_edge(clk) then
            q <= d;
        end if;
    end process;
end architecture rtl;

library ieee;
use ieee.std_logic_1164.all;

entity edge_detect is
    port (
        clk   : in  std_logic;
        sig   : in  std_logic;
        pulse : out std_logic
    );
end entity edge_detect;

architecture rtl of edge_detect is
    signal prev : std_logic;
begin
    u_dff : entity work.dff port map (clk => clk, d => sig, q => prev);
    pulse <= sig and not prev;
end architecture rtl;
""",
}
