---
name: python-debugging
description: Causality. Use for an uncertain defect: failing or flaky test, wrong or missing finding, nondeterminism, or a slow scan.
---

# Debugging by causality

- Locate the earliest divergence and design a falsifying observation before changing code.
- For a missing finding run `python-modernize why <rule-id> <file>:<line>` — it names the gate (version, dependency, root-kind, detector rejection, keep/noqa, conflict).
- For a wrong finding shrink the snippet until the negative twin is obvious, then add it to the rule's fixture unmarked.
- Check the run summary: `panics caught`, `parsed with errors`, `skipped` clauses explain silent gaps.
- Reproduce at the narrowest layer (`scan_python_file` on a temp project) before the CLI.
- Vary one causal input at a time (floor, import style, stub, future import); replace falsified hypotheses instead of stacking retries.
- Remove temporary probes and keep the regression fixture.
