# Route by task

Pick the row for what you are doing, read the pages it names, then follow the steps. For a lookup
by topic (a callback signature, an XML element) use the tables in `commands/dev.md` instead.

Every task starts with [`before-you-edit.md`](before-you-edit.md). It is one page.

| Task | Read first |
|---|---|
| [Build a plugin or a feature](#build-a-plugin-or-a-feature) | `before-you-edit.md`, `quick-start.md`, one SDK example |
| [Fix a bug](#fix-a-bug) | `before-you-edit.md`, the matching `gotchas.md` entry, `troubleshooting/common-issues.md` |
| [Add tests](#add-tests) | `patterns/testing.md`, `gotchas.md` → "Why the tests were green" |
| [Review a change](#review-a-change) | `before-you-edit.md`, `gotchas.md` (the **Detect** lines) |
| [Deploy and verify](#deploy-and-verify) | `gotchas.md` → "Running and deploying" |

## Build a plugin or a feature

1. Read `quick-start.md` and `examples/sdk-examples-guide.md`, then the one SDK example closest to
   what you are building. Do not load them all.
2. For each callback or XML element, read its canonical page (routed from `commands/dev.md`). Do
   not write a constant, method name or signature from memory.
3. Check that XML and code agree: callback names, state keys, action and field ids.
4. Write tests as you go, including one test for each way the feature can fail (see
   [Add tests](#add-tests)).
5. [Deploy and verify](#deploy-and-verify).

## Fix a bug

1. **Read the whole error.** Take the exact event-log line or traceback. An error naming an
   internal symbol (`UiGetValues2`, `LowLevelBadParameterError`) usually has an entry in
   [`gotchas.md`](gotchas.md); search for it there and in `troubleshooting/common-issues.md`.
2. **Reproduce it before changing anything.** Write a test that fails for the reported reason.
   - If the test passes while the bug is real, the test double is more forgiving than Indigo. Fix
     the double first (see [`gotchas.md`](gotchas.md#why-the-tests-were-green)).
   - If the bug only shows on a server, reproduce it there and record the log line.
3. **Do not guess what Indigo does.** When the docs and the behaviour might differ, measure:
   read the real signature with `indigo-host`, or run a small experiment. One controlled
   experiment beats reading logs for clues.
4. **Change one thing.** Fix the cause you confirmed. Leave working code around it alone.
5. **Run the test, then the suite.**
6. **Check the same mistake elsewhere.** Use the entry's **Detect** line to grep the rest of the
   plugin.
7. [Deploy and verify](#deploy-and-verify).
8. If the cause was an Indigo behaviour that is not yet in `gotchas.md`, add it.

## Add tests

Read [`patterns/testing.md`](patterns/testing.md). In short:

- Fakes for Indigo objects must fail where Indigo fails and copy the real signatures.
- Write one test for each promise the code makes, and ask of each: when could this return nothing
  and be wrong?
- To show something did not happen, give the code a dependency that raises if touched.
- A test that asserts an empty result when a dependency is unavailable has usually pinned a bug.

## Review a change

For a full review use `/indigo:review`. It runs the lint script first, which checks the mechanical
parts of this list:

```bash
python3 "${CLAUDE_PLUGIN_ROOT}/tools/lint_plugin.py" "<path to the .indigoPlugin bundle>" --base <base ref>
```

`--base` is the ref the change is based on, for example `origin/main`.

Then read the diff against the **Detect** line of each `gotchas.md` entry, and check:

1. **XML and code agree.** Every callback named in XML exists on the `Plugin` class; every state
   key written is declared; new states on an existing device type have a state-list refresh.
2. **Not plain Python.** No `__file__`; no `pop`, `setdefault`, `copy` or in-place nested mutation
   on Indigo dicts; no `time.sleep` in the concurrent thread. `super().__init__()` is called; `startup` and
   `shutdown` do not call `super()`; overridden `deviceCreated`, `deviceDeleted` and
   `deviceUpdated` do call the base.
3. **State writes.** Keyword arguments after `value`; no unconditional writes, in a refresh or health loop, to
   devices tracked as offline; display text cleared explicitly.
4. **Failures stay visible.** No broad `except` that returns an empty or default value; `KeyError`
   handled apart from other lookup failures; skipped work is logged or reported to the caller.
5. **Tests.** Fakes are strict; the failure paths are tested; no test blesses a silent empty
   result.
6. **Accessibility.** Every control has a label or a title in words; no meaning is carried by
   colour alone (including validation errors, which need `showAlertText`); HTML pages have `alt`
   text, named controls, `lang`, zoom allowed and keyboard access. See `accessibility.md`.
7. **Release housekeeping.** Version bumped if the repo requires it; no pip marker file and no
   pip-installed packages committed under `Contents/Packages` (a deliberately hand-bundled
   pure-Python package is the exception).

## Deploy and verify

1. Copy the changed files into the installed bundle. A plugin that has never been installed on
   that server has to be installed through Indigo first (double-click the bundle).
2. Reload the plugin through Indigo. Never kill its process.
3. Read the event log from the reload onwards. Look for errors, and for the absence of lines that
   should be there.
4. Confirm the plugin does its job: a state changes, a message arrives, the dialog shows the new
   field. A clean start is not proof.
5. If the change added states to an existing device type, check a device that existed before the
   update.
