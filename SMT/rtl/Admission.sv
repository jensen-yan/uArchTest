// SMT2 uncompressed ROB. All counts are pre-insertion, after any releases.
// Tie pointer is external state. Modes 0..4 = orig, rr, local, bucket, tie.
module Admission #(parameter int C = 352, W = $clog2(C+1)) (
    input logic [W-1:0] u0, u1, r0, r1,
    input logic [2:0] n0, n1, a0, a1, mode,
    input logic en0, en1, turn, prefer1, equal_score,
    output logic [1:0] grant,
    output logic retry, next_turn
);
    logic [W:0] used;
    logic ok0, ok1, first1, rotate;
    assign used = {1'b0,u0} + {1'b0,u1};
    assign ok0 = en0 && n0 != 0 && used + (W+1)'(n0) <= (W+1)'(C)
              && {1'b0,u0} + (W+1)'(n0) <= (W+1)'(C) - {1'b0,r1};
    assign ok1 = en1 && n1 != 0 && used + (W+1)'(n1) <= (W+1)'(C)
              && {1'b0,u1} + (W+1)'(n1) <= (W+1)'(C) - {1'b0,r0};
    always_comb begin
        case (mode)
            1: begin rotate = 1; first1 = turn; end
            2: begin rotate = u0 == u1; first1 = rotate ? turn : u1 < u0; end
            3: begin
                rotate = (u0 >> 4) == (u1 >> 4);
                first1 = rotate ? turn : (u1 >> 4) < (u0 >> 4);
            end
            4: begin rotate = equal_score; first1 = rotate ? turn : prefer1; end
            default: begin rotate = 0; first1 = prefer1; end
        endcase
        // A squashed lane counts for initial admission but does not consume space.
        retry = ok0 && ok1 &&
            (used + (W+1)'(first1 ? a1 : a0) + (W+1)'(first1 ? n0 : n1) > (W+1)'(C));
        grant = {ok1 && (!retry || first1), ok0 && (!retry || !first1)};
        next_turn = (retry && rotate) ? !first1 : turn;
    end
endmodule
