---
name: review
description: >-
  This skill should be used when the user asks to "review my Indigo plugin",
  "review this Indigo plugin change", "review this Indigo plugin PR", "audit an Indigo
  plugin", "check my Indigo plugin before release", "lint my Indigo plugin", "is this
  Indigo plugin safe to ship", "check my Indigo plugin for accessibility", or asks for
  a code review of files inside an .indigoPlugin bundle. Runs a
  deterministic lint of the bundle, then checks the change against the known
  Indigo-specific traps that general code review and passing tests miss.
---

# Indigo Plugin Review

Reviews an Indigo plugin, or a change to one, for mistakes that are specific to Indigo. It runs
alongside a general code review, not instead of one.

The full procedure is in `commands/review.md`. Read it before reviewing. All paths here are
relative to `${CLAUDE_PLUGIN_ROOT}`.

## The two layers

1. **Lint.** Run the script and report what it finds:

   ```bash
   python3 "${CLAUDE_PLUGIN_ROOT}/tools/lint_plugin.py" "<path to the .indigoPlugin bundle>" --base <base ref>
   ```

   `--base` is the ref the change is based on, for example `origin/main`. Leave it out for an
   audit of a whole plugin.

   Errors are near-certain defects; confirm each against the code before reporting it. Warnings
   come from a heuristic, so read the code at each one. Report the checks the lint lists as
   skipped. A clean lint means only that its checks passed.

2. **Judgement.** Read `docs/plugin-dev/gotchas.md` in full and apply each entry's **Detect** line
   to the code under review. Then work through the questions in `commands/review.md` step 3:
   failures that look like real answers, state writes, XML and code agreement, accessibility,
   the strictness of the test fakes, and release housekeeping. For changes to anything a user
   sees, also apply the Detect lines in `docs/plugin-dev/accessibility.md`.

## Rules for findings

- Every finding has a file and line, the failure it causes, and its source: a lint rule, a gotcha entry, another
  `docs/plugin-dev/` page, or a `reference/canonical/` page.
- A claim about Indigo behaviour that none of those sources settles is
  reported as "Needs measuring", not as a defect.
- Always list what was not checked.

## Where things are

| Need | File |
|------|------|
| Full review procedure and report format | `commands/review.md` |
| The traps, each with a Detect line | `docs/plugin-dev/gotchas.md` |
| Accessibility barriers (labels, colour-only meaning, HTML) | `docs/plugin-dev/accessibility.md` |
| Short checklist version | `docs/plugin-dev/tasks.md` → "Review a change" |
| Strict fakes and failure-path tests | `docs/plugin-dev/patterns/testing.md` |
| Lint script | `tools/lint_plugin.py` (`--help` lists the rules) |
