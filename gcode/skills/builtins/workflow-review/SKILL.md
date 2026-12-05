---
name: workflow-review
description: Independently review a committed candidate against supplied acceptance evidence.
---
Read the exact diff, requirements, plan and test receipts supplied by the harness.
You may inspect tracked files through read-only tools. Check runtime behavior and edge cases
per acceptance ID. Do not write files or invoke shell commands. Return the requested JSON
with concrete findings and evidence references. A green test does not establish full correctness.
