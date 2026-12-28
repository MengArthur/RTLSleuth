# Debug report: fifo_1798455247

**Status:** fixed, all new tests pass

## First failure, shortened

```
The design of an engineer. Top module: fifo. Clock: clk.
Source, as one listing with one set of line numbers:
  fifo.v: lines 1 to 46
Ports of fifo: input clk, input rst_n, input wr_en, input wr_data[7:0], input rd_en, output rd_data[7:0], output full, output empty, output level[3:0]
Testbench files (correct, cannot be changed): fifo_tb.v. Look at them with read or search and the argument file.
There is no written specification. What is right follows from the testbench, the names and the comments. Repair the general behaviour, never write code that only satisfies the values of this test.

The design can have several independent bugs; this failure shows one of them.
48 of 48 tests fail at the moment.
First difference, in clock cycle 7: message of the testbench: wanted no error, got ERROR at 70000: level is 2, expected 1

Testbench fifo_tb in fifo_tb.v, seed 17, simulation time 70. Output around the failure:
  ERROR at 70000: level is 2, expected 1
  ERROR at 80000: level is 3, expected 2
  ERROR at 90000: level is 4, expected 2
  ERROR at 100000: level is 4, expected 2
  FAIL: 4 errors
```

## What the agent changed, in order

- Simultaneous push and pop must leave level unchanged; the original chain incremented on both, which matches the testbench's level 2 vs expected 1 failure.
  - test: 48 of 48 tests still fail (before: 48). Next failure:
- full must assert when all DEPTH slots hold data; DEPTH-1 makes the FIFO refuse the eighth word, which matches the 'full is 1 with 7 words' failure.
  - test: all 48 tests pass

## All changes

```diff
--- a/fifo.v
+++ b/fifo.v
@@ -21,7 +21,7 @@
     wire push = wr_en && !full;
     wire pop  = rd_en && !empty;
 
-    assign full    = (level == DEPTH - 1);
+    assign full    = (level == DEPTH);
     assign empty   = (level == 0);
     assign rd_data = mem[rd_ptr];
 
@@ -37,9 +37,9 @@
             end
             if (pop)
                 rd_ptr <= rd_ptr + 1'b1;
-            if (push)
+            if (push && !pop)
                 level <= level + 1'b1;
-            else if (pop)
+            else if (pop && !push)
                 level <= level - 1'b1;
         end
     end
```

## Verification

144 of 144 random tests that the agent never saw pass.

claude-haiku-5-5, 8 tool calls, 56 s, $0.005. Review the diff before you merge it.
