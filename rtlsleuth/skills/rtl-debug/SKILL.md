---
name: rtl-debug
description: Find and fix the root cause of a failing RTL simulation. Use when a CPU or block disagrees with its reference model and you have the source, a failing test and a waveform.
---

# Debugging a failing RTL test

Work from the wrong value back to its cause. Do not start by reading the source from top to bottom.

1. **Read the failure.** Which instruction, which field, wanted and got. Compare the two values first: a missing sign extension, a shift by the wrong amount, a value from the previous instruction or an X each look different.
2. **Trace it.** Call `why` without arguments: it starts at the wrong value and steps back through registers and multiplexers, following only the branch that was active in that cycle.
3. **Check each step against the specification of the instruction.** The first line where correct inputs give a wrong output, or where a condition selects the wrong branch, is the suspect. If all data on the chain is right, trace the conditions under "selected by": a flag that is wrong or was not cleared is a common cause.
4. **State the cause in one sentence before you edit**: this line does A, it must do B, because the instruction is defined as C. If you cannot, trace one more step.
5. **Make the smallest edit** that fixes that line. Never change code only because it looks unusual.
6. **Test.** If the same failure is still there, the hypothesis was wrong: undo the edit and go back to step 3. If a different failure appears, trace that one.
7. **Finish** with the file, the line and the cause.

Signs worth knowing: X means a signal nobody assigned in that cycle or a case without a matching branch. A wrong instruction word means the fetch or the flush after a branch is at fault, not the instruction that reports the error. A failure that needs two instructions in a row is state left over from the first one.
