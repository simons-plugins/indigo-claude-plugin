---
name: review
description: Indigo plugin reviewer — lint a plugin bundle, then check the change against the known Indigo traps
---

# Indigo Plugin Review

**Plugin**: https://github.com/simons-plugins/indigo-claude-plugin
**Slash command**: `/indigo:review`

## Description

Reviews an Indigo plugin, or a change to one, for the mistakes that are specific to Indigo: the
ones a general code review and a green test suite both miss. That includes accessibility barriers
in what the plugin shows its users: dialogs, device states, and web pages. It runs **alongside** a
general code review, not instead of one. It does not judge style, naming or structure.

It works in two layers:

1. **Lint** — a script that checks what a machine can check, with no false confidence.
2. **Judgement** — a read of the change against each entry in `docs/plugin-dev/gotchas.md`.

All `docs/…`, `reference/…` and `tools/…` paths are relative to `${CLAUDE_PLUGIN_ROOT}` (this
plugin), not the user's project.

## Step 1: Decide what is being reviewed

- **A change** (a pull request, a branch, or uncommitted work): get the diff and the list of
  changed files. Review the changed lines, and read enough of the surrounding file to understand
  them.
- **A whole plugin** (no diff, or the user asks for an audit): review every file under
  `Contents/Server Plugin/`, plus `Contents/Info.plist`, `Contents/Packages/`, and any pages,
  templates or images under `Contents/Resources/`.

Find the `.indigoPlugin` bundle. If the repository has more than one, ask which.

## Step 2: Run the lint

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/tools/lint_plugin.py" "<path to the .indigoPlugin bundle>"
```

When reviewing a change, add `--base <git ref>`, where the ref is the one the change is based on
(for example `--base origin/main`), so the version and new-state checks run. Leave it out for an
audit of a whole plugin. The comparison is with the point where the change branched from that
ref. Add `--json` to get the result as data: an object with `findings`, `skipped` and `summary`.
Read `skipped` as well as `findings`.

Exit code 0 means no errors. 1 means errors were found (or warnings, with `--strict`). 2 means a
usage problem or no bundle found. Only 2 means the lint did not run.

| Rule | Checks |
|------|--------|
| IND000 | A file could not be parsed, so some checks were skipped |
| IND001 | `__file__` is used (error in `plugin.py`, warning in other modules, where it has not been measured) |
| IND002 | `time.sleep` inside `runConcurrentThread` |
| IND003 | `updateStateOnServer` called with more than two positional arguments |
| IND004 | `pop`, `popitem`, `setdefault` or `copy` called on what is likely an Indigo dict |
| IND005 | A callback named in XML is not a method of the `Plugin` class |
| IND006 | A state key is written that `Devices.xml` does not declare |
| IND007 | A state was added to an existing device type, and no code mentions `stateListOrDisplayStateIdChanged` (needs `--base`) |
| IND008 | `super()` called in `startup` or `shutdown` (error), or a base call missing from `__init__`, `deviceCreated`, `deviceDeleted` or `deviceUpdated` (warning) |
| IND009 | A `<MenuItem>` has no `id` |
| IND010 | Files changed but `PluginVersion` did not (needs `--base`) |
| IND011 | A pip marker file is inside the bundle |
| IND012 | A ConfigUI text field, menu, list, checkbox or colour picker has no `<Label>` text |
| IND013 | A ConfigUI button's `<Title>` has no words (only a symbol such as `↻`) |
| IND014 | Dialog or HTML text uses colour to carry meaning ("shown in red", "turns green") |
| IND015 | A `validate…ConfigUi` method returns errors without `showAlertText`, so the error shows only as red |
| IND016 | An HTML `<img>`, `<area>` or `<input type="image">` has no `alt` |
| IND017 | An HTML form field, button or link has no accessible name |
| IND018 | An HTML page's `<html>` has no `lang` |
| IND019 | An HTML viewport blocks zoom (`user-scalable=no`, `maximum-scale` below 2) |
| IND020 | An HTML `onclick` is on an element the keyboard cannot reach |

IND012 to IND020 are accessibility checks (`docs/plugin-dev/accessibility.md`). They are all
warnings. The HTML rules read every `.html` and `.htm` file in the bundle outside
`Contents/Packages`. Where template syntax decides the answer, or IND015 cannot see every key of an
errors dict, the rule and line are listed under "checks skipped": check those by hand.

How to read the result:

- **Errors** are near-certain defects. Open the code at each one and confirm it before reporting
  it, because the lint reads the code without running it and can miss a method that is defined in
  an unusual way. IND010 is not a defect in a repository that does not require a version bump for
  every change.
- **Warnings** are likely defects found by a heuristic. Read the code at each one and say whether
  it is real.
- **A file the lint could not parse** is reported as an error (IND000), and the summary names the
  checks that were skipped. Missing-callback findings (IND005) are then reported as warnings,
  because the class could not be read in full. Do the skipped checks by hand.
- **Suppressed findings do not appear.** Search the code under review for
  `indigo-lint: ignore[` and check that each one is justified.
- **Checks that did not run** are listed as skipped, including the two that need `--base`. Copy
  that list into the "Not checked" part of the report.
- A clean lint means only that these checks passed. Go on to step 3 regardless.

If the script cannot run (no `python3`, or exit code 2), say so in the report and do its checks by
hand from the table.

## Step 3: Read the change against the gotchas

Read `docs/plugin-dev/gotchas.md` in full, including the table of field notes at its end, and
`docs/plugin-dev/before-you-edit.md`. When the change touches anything a user sees (ConfigUI
XML, device states or state images, HTML, CSS, templates, or images the plugin draws), also read
`docs/plugin-dev/accessibility.md`. Most gotcha and accessibility entries end with a **Detect**
line. Apply every
Detect line to the code under review, including the ones the lint already covers, because the lint
only sees the simple forms.

Then answer these questions. They are the ones that need judgement.

**Failures must stay visible**

- For each `except`: what does the caller receive when it fires? An empty list, a zero, `None` or
  a default value that looks like a real answer is a defect when the caller acts on it. A
  best-effort `None` is fine for a display label. Logging alone is not enough: the failure must be
  raised, or carried in the returned value.
- For each lookup in an Indigo collection (`indigo.devices[...]`, `indigo.variables[...]`): is
  `KeyError` (the object is gone) handled apart from every other exception (the lookup itself
  failed)?
- For each cross-plugin call: is `isInstalled()` checked first, then `isEnabled()`, rather than a
  test for `None`, a `try` around `getPlugin`, or `isEnabled()` alone?
- Is any `executeAction` call made with `waitUntilDone=False` where its failure would matter?
- When work is skipped or a result is thinned, does the returned value say so, as well as the log?

**State writes**

- Does any refresh or health loop write a state to a device the plugin tracks as offline? Every
  write moves `lastSuccessfulComm`, and most clear the error flag.
- Is display text that was set with `uiValue` cleared when it no longer applies? Does any code
  read blank display text as "no reading"?
- Is any device state written from more than one thread? If so, is the order of writes safe
  (`docs/plugin-dev/concepts/plugin-lifecycle.md`)?

**XML and code**

- Does each ConfigUI value callback return `indigo.Dict` for both the values and the errors?
- Is anything changed in place through a subscript of prefs, props or a values dict? A nested read
  is a copy, so the change is lost.
- Does an HTTP handler that is called by POST read `file_path`?
- Does code that creates a device group create the intended root device first?
- Does an action that returns a value return only keys that are valid XML names?
- Is `visibleBindingValue` used with values where one is a substring of another?

**Accessibility** (`docs/plugin-dev/accessibility.md`)

- Is any information carried by colour alone? Look at `fontColor` on label fields, state images
  that differ only by colour (`SensorOn`/`SensorTripped`, `Locked`/`Unlocked`), chart series, CSS
  status colours, and validation errors without `showAlertText`. The same information must also
  be in words, a shape or an icon.
- Does every control a user can operate have a name that VoiceOver can read: a ConfigUI `<Label>`,
  a button `<Title>` in words, HTML `alt`, `<label>` or `aria-label`?
- When a plugin sets a state image, does the display state's `uiValue` say the same thing in
  text, rather than being empty or a lone symbol?
- In HTML: can every action be done with the keyboard alone, with a visible focus ring? Is text
  at least 4.5:1 against its background? Does the page still work zoomed to 200%? Are changes
  that matter (alarms, errors) announced, for example with `aria-live`?
- Is help that a user needs placed only in a `tooltip`, `fontSize="mini"` text, or an emoji?
- Contrast, focus order and what VoiceOver actually says cannot be settled by reading code. Report
  them under "Needs measuring", with how to check (for example, VoiceOver with Cmd-F5 on the
  dialog, or a contrast checker on the two colours).

**Tests**

- Are the fakes as strict as Indigo? A fake `updateStateOnServer` must have the real signature,
  a fake Indigo dict must lack the methods that `indigo.Dict` lacks, and a fake device must
  reject state keys that are not declared (`docs/plugin-dev/patterns/testing.md`).
- Is there a test for each failure path the change adds, and does it assert that the dependency
  was **not** called where that matters?
- Does any test assert an empty or zero result when a dependency is unavailable? That test has
  recorded the bug as the intended behaviour.

**Release housekeeping**

- Version bumped, if the repository requires it.
- No pip-installed packages committed under `Contents/Packages`. A pure-Python package bundled by
  hand, on purpose, is the exception.

## Step 4: Check each finding before reporting it

For every finding from step 3:

1. Point to the file and line.
2. State the failure: which input or condition, and what the user or caller then sees.
3. Name its source: a lint rule, a gotcha entry, another `docs/plugin-dev/` page, or a `reference/canonical/` page.

If the claim depends on how Indigo behaves and neither the gotchas nor `reference/canonical/`
settles it, do not report it as a defect. Report it under "Needs measuring", with the command that
would settle it. For example, to read a real signature, run this on the Indigo server:

```bash
/usr/local/indigo/indigo-host -e "return indigo.Device.updateStateOnServer.__doc__"
```

Do not invent API names or constants. Check them in `reference/canonical/`.

## Step 5: Report

Use this order, and leave out a section that has nothing in it:

1. **Defects** — lint errors and confirmed findings, most serious first. Each has file and line,
   the failure, the fix, and its source.
2. **Likely defects** — lint warnings and findings that were read and judged real but not proven.
3. **Needs measuring** — claims that depend on Indigo behaviour nobody has measured.
4. **Not checked** — anything skipped, and why: files the lint could not parse, tests that were
   not run, code outside the diff.

Say plainly when nothing was found, and still list what was not checked.

## Step 6: Feed the lesson back

If the review found a kind of mistake that is specific to Indigo and has no entry in
`docs/plugin-dev/gotchas.md`, say so and offer the entry (symptom, cause, fix, detect). If the
Detect line is mechanical, it is a candidate for a new lint rule in `tools/lint_plugin.py`.

## Related Commands

- `/indigo:dev` — plugin development; start there for building or fixing
