---
name: workflow-test
description: Plan verification around operator-approved suites and actual execution receipts.
---
Identify which operator-approved test covers each acceptance criterion. Do not change
a trusted test to make it pass. The harness runs the exact approved test selectors,
records their exit codes and logs and binds the evidence to the tested commit.
