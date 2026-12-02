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
    "Up/down counter (load)": """module updown_counter (
    input  wire       clk,
    input  wire       rst,
    input  wire       load,
    input  wire       up,
    input  wire [3:0] d,
    output reg  [3:0] q
);
    always @(posedge clk) begin
        if (rst)
            q <= 4'd0;
        else if (load)
            q <= d;
        else if (up)
            q <= q + 4'd1;
        else
            q <= q - 4'd1;
    end
endmodule
""",
    "Sequence detector FSM (101)": """// Moore FSM: 'found' is high for one cycle after the input sequence 1, 0, 1
module seq101 (
    input  wire clk,
    input  wire rst,
    input  wire din,
    output wire found
);
    localparam IDLE = 2'd0, GOT1 = 2'd1, GOT10 = 2'd2, FOUND = 2'd3;
    reg [1:0] state, next;

    always @(*) begin
        case (state)
            IDLE:    next = din ? GOT1  : IDLE;
            GOT1:    next = din ? GOT1  : GOT10;
            GOT10:   next = din ? FOUND : IDLE;
            default: next = din ? GOT1  : GOT10;
        endcase
    end

    always @(posedge clk) begin
        if (rst)
            state <= IDLE;
        else
            state <= next;
    end

    assign found = (state == FOUND);
endmodule
""",
    "LFSR (4-bit, async reset)": """// Maximal-length 4-bit LFSR: cycles through all 15 non-zero states
module lfsr4 (
    input  wire       clk,
    input  wire       rst_n,
    output reg  [3:0] q
);
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n)
            q <= 4'b0001;
        else
            q <= {q[2:0], q[3] ^ q[2]};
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
    "Shift register": """library ieee;
use ieee.std_logic_1164.all;

entity shift_reg is
    port (
        clk : in  std_logic;
        rst : in  std_logic;
        din : in  std_logic;
        q   : out std_logic_vector(3 downto 0)
    );
end entity shift_reg;

architecture rtl of shift_reg is
    signal r : std_logic_vector(3 downto 0);
begin
    process (clk)
    begin
        if rising_edge(clk) then
            if rst = '1' then
                r <= (others => '0');
            else
                r <= r(2 downto 0) & din;
            end if;
        end if;
    end process;

    q <= r;
end architecture rtl;
""",
    "Sequence detector FSM (enum)": """-- Moore FSM: found is high for one cycle after the input sequence 1, 0, 1
library ieee;
use ieee.std_logic_1164.all;

entity seq101 is
    port (
        clk   : in  std_logic;
        rst   : in  std_logic;
        din   : in  std_logic;
        found : out std_logic
    );
end entity seq101;

architecture rtl of seq101 is
    type state_t is (IDLE, GOT1, GOT10, FOUND_S);
    signal state : state_t;
begin
    process (clk)
    begin
        if rising_edge(clk) then
            if rst = '1' then
                state <= IDLE;
            else
                case state is
                    when IDLE =>
                        if din = '1' then
                            state <= GOT1;
                        end if;
                    when GOT1 =>
                        if din = '0' then
                            state <= GOT10;
                        end if;
                    when GOT10 =>
                        if din = '1' then
                            state <= FOUND_S;
                        else
                            state <= IDLE;
                        end if;
                    when others =>
                        if din = '1' then
                            state <= GOT1;
                        else
                            state <= GOT10;
                        end if;
                end case;
            end if;
        end if;
    end process;

    found <= '1' when state = FOUND_S else '0';
end architecture rtl;
""",
}

# What each example does and what to look at (Markdown, shown next to the editor).
VERILOG_NOTES = {
    "Full adder (gates)": (
        "Adds three 1-bit inputs `a`, `b`, `cin` and outputs a 1-bit `sum` and the carry `cout`. "
        "Built from **gate primitives** (`xor`, `and`) plus `assign` statements.\n\n"
        "**Look at:** the timing chart in *All combinations* mode is the full-adder truth table — "
        "`sum` is high when an odd number of inputs are 1, `cout` when at least two are."),
    "4-bit counter (async reset, enable)": (
        "A 4-bit up-counter. `rst_n` (active low) clears it **asynchronously**; while `en` is 1 "
        "it adds 1 on every rising edge of `clk`. `overflow` is 1 when the count is 15 and the "
        "next edge will wrap to 0.\n\n"
        "**Look at:** one `DFF` with `EN` and `RST` pins in the schematic; in the timing chart "
        "the count holds while `en` is low and wraps from F to 0."),
    "4:1 multiplexer (case)": (
        "Selects one of four 8-bit inputs `d0`…`d3` according to the 2-bit `sel` and drives it "
        "to `y`. Written as a `case` inside `always @(*)`, i.e. **combinational** logic "
        "(no clock).\n\n"
        "**Look at:** the `case` becomes a chain of comparators and 2:1 MUXes."),
    "Tiny ALU": (
        "A 4-bit arithmetic/logic unit. `op` chooses the operation: 0 = `a + b`, 1 = `a - b`, "
        "2 = `a & b`, 3 = `a | b`. `zero` is 1 when the result is 0. Results wrap around at "
        "4 bits.\n\n"
        "**Look at:** the nested `?:` operator becomes a MUX tree; check results in the timing "
        "chart (hex), e.g. E + 6 = 4 after wrap-around."),
    "Ripple-carry adder (hierarchy)": (
        "A 4-bit adder `adder4` made of four instances of the `full_adder` module; each stage's "
        "carry-out feeds the next stage's carry-in (*ripple carry*). Shows **module "
        "instantiation** and **hierarchy**.\n\n"
        "**Look at:** choose `adder4` or `full_adder` in *Module to display*; the timing chart "
        "simulates through the submodules (`s` = `x + y + ci`, `co` = carry out)."),
    "Shift register": (
        "A 4-bit serial-in, parallel-out shift register. On each rising edge the bits move one "
        "place towards the MSB and `din` enters at bit 0. `rst` clears it **synchronously** "
        "(only on a clock edge).\n\n"
        "**Look at:** in the timing chart a 1 on `din` walks through `q` as 1, 3, 7, F…"),
    "Up/down counter (load)": (
        "A 4-bit counter with priorities: `rst` (clear) > `load` (copy `d` into the counter) > "
        "count up when `up` = 1, down when `up` = 0. Everything is **synchronous** to `clk`.\n\n"
        "**Look at:** the `if / else if` chain becomes a chain of MUXes in front of the "
        "register; in the timing chart the count jumps to `d` in the cycle after `load` is 1."),
    "Sequence detector FSM (101)": (
        "A **Moore finite-state machine** that watches the serial input `din` and raises "
        "`found` for one clock cycle after it has seen the bits 1, 0, 1 (overlapping "
        "sequences count). States: IDLE (0) → GOT1 (1) → GOT10 (2) → FOUND (3), written with "
        "`localparam`.\n\n"
        "**Look at:** the internal `state` register (orange) in the timing chart — `found` is "
        "high exactly while `state` = 3."),
    "LFSR (4-bit, async reset)": (
        "A 4-bit **linear-feedback shift register**: shifts left and feeds `q[3] ^ q[2]` back "
        "into bit 0. Starting from 0001 it runs through all 15 non-zero values before "
        "repeating — a simple pseudo-random generator. `rst_n` (active low, asynchronous) "
        "loads 0001.\n\n"
        "**Look at:** the timing chart shows the 15-step sequence 1, 2, 4, 9, 3, 6, D, A, 5, B, "
        "7, F, E, C, 8 and then 1 again."),
}

VHDL_NOTES = {
    "Full adder": (
        "VHDL version of the 1-bit full adder: `sum` = `a xor b xor cin`, `cout` is the carry. "
        "Shows an **entity** (the interface) and an **architecture** (the behaviour) with "
        "concurrent signal assignments.\n\n"
        "**Look at:** *All combinations* in the timing chart gives the truth table."),
    "4-bit counter (async reset, enable)": (
        "A 4-bit up-counter with a **generic** `WIDTH`. `rst` = '1' clears it immediately "
        "(asynchronous reset in the process sensitivity list); on `rising_edge(clk)` it adds 1 "
        "when `en` = '1'. Uses `numeric_std` (`unsigned`) for the addition.\n\n"
        "**Look at:** the clocked `process` becomes one register with `EN` and `RST`."),
    "4:1 multiplexer (with/select)": (
        "Selects one of four 8-bit inputs by `sel` using a **selected signal assignment** "
        "(`with … select`) — purely combinational.\n\n"
        "**Look at:** compare with the Verilog `case` version: both give the same MUX tree."),
    "Tiny ALU (process/case)": (
        "A 4-bit ALU written as a **combinational process** with `case op is`: \"00\" add, "
        "\"01\" subtract, \"10\" AND, others OR.\n\n"
        "**Look at:** a process without a clock produces only combinational logic; the timing "
        "chart shows the results for random inputs."),
    "Edge detector (2 entities)": (
        "Outputs a one-cycle `pulse` when `sig` changes from 0 to 1. A D flip-flop entity "
        "(`dff`) remembers the previous value of `sig`; `pulse` = `sig and not prev`. Shows "
        "**two entities** and an `entity work.dff` instantiation.\n\n"
        "**Look at:** in the timing chart `pulse` goes high when `sig` rises and drops at the "
        "next rising clock edge, when the flip-flop catches up."),
    "Shift register": (
        "VHDL version of the 4-bit shift register: on each rising edge "
        "`r <= r(2 downto 0) & din` shifts in `din` at the LSB; `rst` = '1' clears it "
        "synchronously.\n\n"
        "**Look at:** the `&` (concatenation) becomes a CONCAT block feeding the register."),
    "Sequence detector FSM (enum)": (
        "The 1-0-1 sequence detector written the VHDL way: the states are an **enumeration "
        "type** `(IDLE, GOT1, GOT10, FOUND_S)` and the transitions are a `case` inside a clocked "
        "process. `found` is '1' while the state is FOUND_S.\n\n"
        "**Look at:** the enumeration is encoded as 0, 1, 2, 3 in the 2-bit `state` register "
        "shown in the timing chart."),
}

# Vivado HLS C++ (high-level synthesis) examples.
HLS = {
    "Adder (combinational, ap_return)": """#include "ap_int.h"

// 8-bit adder with carry. The return value becomes the 'ap_return' port.
// ap_ctrl_none removes the block-level handshake (ap_start/ap_done/...).
ap_uint<9> adder(ap_uint<8> a, ap_uint<8> b) {
#pragma HLS INTERFACE ap_ctrl_none port=return
    return a + b;
}
""",
    "Tiny ALU (switch)": """#include "ap_int.h"

typedef ap_uint<4> data_t;

void alu(data_t a, data_t b, ap_uint<2> op, data_t *y, bool *zero) {
#pragma HLS INTERFACE ap_ctrl_none port=return
#pragma HLS INTERFACE ap_none port=y
#pragma HLS INTERFACE ap_none port=zero
    data_t r;
    switch (op) {
    case 0:  r = a + b; break;
    case 1:  r = a - b; break;
    case 2:  r = a & b; break;
    default: r = a | b; break;
    }
    *y = r;
    *zero = (r == 0);
}
""",
    "Population count (unrolled loop)": """#include "ap_int.h"

// Counts the 1 bits of x. The loop has a constant trip count and is fully unrolled
// into a chain of adders.
ap_uint<4> popcount(ap_uint<8> x) {
#pragma HLS INTERFACE ap_ctrl_none port=return
    ap_uint<4> n = 0;
    for (int i = 0; i < 8; i++) {
#pragma HLS UNROLL
        n += x[i];
    }
    return n;
}
""",
    "Counter (static, ap_ctrl_hs)": """#include "ap_int.h"

// A static variable keeps its value between calls -> a register on ap_clk.
// The default block protocol ap_ctrl_hs adds ap_start / ap_done / ap_idle / ap_ready:
// the counter only advances in cycles where ap_start = 1.
void counter(bool en, ap_uint<4> *count) {
#pragma HLS INTERFACE ap_none port=count
    static ap_uint<4> cnt = 0;
    if (en)
        cnt++;
    *count = cnt;
}
""",
    "FIR filter (shift register, ap_vld)": """#include "ap_int.h"

#define N 4
const ap_uint<4> coef[N] = {1, 3, 3, 1};

// 4-tap FIR filter y = x[n] + 3 x[n-1] + 3 x[n-2] + x[n-3].
// The static array is completely partitioned into registers; the loop is unrolled.
void fir(ap_uint<8> x, ap_uint<12> *y) {
#pragma HLS INTERFACE ap_ctrl_none port=return
#pragma HLS INTERFACE ap_vld port=y
#pragma HLS PIPELINE II=1
    static ap_uint<8> shift_reg[N];
#pragma HLS ARRAY_PARTITION variable=shift_reg complete
    ap_uint<12> acc = x * coef[0];
    for (int i = N - 1; i > 0; i--) {
        shift_reg[i] = shift_reg[i - 1];
        acc += shift_reg[i] * coef[i];
    }
    shift_reg[0] = x;
    *y = acc;
}
""",
    "Sequence detector FSM (enum)": """#include "ap_int.h"

// Moore FSM: 'found' is 1 while the last three inputs were 1, 0, 1.
enum state_t { IDLE, GOT1, GOT10, FOUND };

void seq_detect(bool din, bool *found) {
#pragma HLS INTERFACE ap_ctrl_none port=return
#pragma HLS INTERFACE ap_none port=found
    static state_t state = IDLE;
    *found = (state == FOUND);
    switch (state) {
    case IDLE:  state = din ? GOT1 : IDLE;   break;
    case GOT1:  state = din ? GOT1 : GOT10;  break;
    case GOT10: state = din ? FOUND : IDLE;  break;
    default:    state = din ? GOT1 : GOT10;  break;
    }
}
""",
}

HLS_NOTES = {
    "Adder (combinational, ap_return)": (
        "The simplest **Vivado HLS** function: `a + b` on two `ap_uint<8>` values. The 9-bit "
        "return type keeps the carry and becomes the **`ap_return`** output port. "
        "`#pragma HLS INTERFACE ap_ctrl_none port=return` removes the handshake ports, so the "
        "result is purely combinational.\n\n"
        "**Look at:** the *Translated code* tabs show the generated Verilog / VHDL module "
        "with ports `a`, `b`, `ap_return`."),
    "Tiny ALU (switch)": (
        "A 4-bit ALU in C++: a `switch` on `op` chooses add, subtract, AND or OR. Pointer "
        "arguments `*y`, `*zero` are **outputs**; `ap_none` gives plain wires without an "
        "`_ap_vld` strobe.\n\n"
        "**Look at:** the `switch` becomes comparators and a MUX chain, just like the Verilog "
        "`case` version."),
    "Population count (unrolled loop)": (
        "Counts the 1 bits of an 8-bit value. The `for` loop has a constant trip count, so "
        "HLS **unrolls** it completely: eight additions of `x[i]` (bit select).\n\n"
        "**Look at:** the schematic is a chain of adders; *All combinations* in the timing "
        "chart lists every popcount from 0 to 8."),
    "Counter (static, ap_ctrl_hs)": (
        "A `static` variable keeps its value from one call to the next, so it becomes a "
        "**register** clocked by `ap_clk` and reset by `ap_rst`. With the default block "
        "protocol **`ap_ctrl_hs`** the module gets `ap_start`, `ap_done`, `ap_idle`, "
        "`ap_ready`; one call = one clock cycle in which `ap_start` = 1.\n\n"
        "**Look at:** the register's `EN` pin is driven by `ap_start`; `count` shows the "
        "incremented value in the same cycle (it is computed from the register output)."),
    "FIR filter (shift register, ap_vld)": (
        "A 4-tap FIR filter: the `static` array `shift_reg` is **completely partitioned** into "
        "three 8-bit registers, the `const` array `coef` becomes constants and the loop is "
        "unrolled into multiply-accumulate logic. The output pointer uses the **`ap_vld`** "
        "protocol, adding the strobe `y_ap_vld`.\n\n"
        "**Look at:** the chain of registers in the schematic; a single 1 on `x` gives the "
        "impulse response 1, 3, 3, 1 on `y`."),
    "Sequence detector FSM (enum)": (
        "The 1-0-1 sequence detector written in C++: an `enum` for the states, a `static` "
        "state variable (a 2-bit register) and a `switch` for the transitions. `found` is "
        "computed from the current state before the `switch` updates it, so it is a **Moore** "
        "output.\n\n"
        "**Look at:** compare the generated Verilog with the hand-written Verilog FSM example "
        "— `ap_clk` / `ap_rst` replace `clk` / `rst`."),
}
