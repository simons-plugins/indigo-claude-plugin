# Gotchas: traps that passed tests and review

Each entry here shipped, or nearly shipped, in a real plugin. Most were measured on a live Indigo
server (2025.2 or 2026.1, noted per entry) after the docs or a guess turned out to be wrong.

Every entry has the same four parts, so it can be used while writing code and while reviewing it:

- **Symptom**: what you see when it bites.
- **Cause**: what Indigo actually does.
- **Fix**: what to write instead.
- **Detect**: how to find it in a diff or a codebase.

The short version of this page is [`before-you-edit.md`](before-you-edit.md). Related field notes
that live with their topic are indexed [at the end](#field-notes-kept-with-their-topic).

## Contents

- [Not plain Python](#not-plain-python)
- [State writes](#state-writes)
- [Lookups and cross-plugin calls](#lookups-and-cross-plugin-calls)
- [XML and dialogs](#xml-and-dialogs)
- [HTTP handlers](#http-handlers)
- [Running and deploying](#running-and-deploying)
- [Why the tests were green](#why-the-tests-were-green)

---

## Not plain Python

### `__file__` is not defined

- **Symptom**: `NameError: name '__file__' is not defined`, often on a path nobody exercised until
  it ran on the server (an error handler, a recovery log line).
- **Cause**: Indigo's plugin host does not set `__file__` for plugin code.
- **Fix**: build paths from `self.pluginFolderPath` (the bundle root), for example
  `f"{self.pluginFolderPath}/Contents/Resources/..."`.
- **Detect**: grep the bundle for `__file__`. Tests will not catch it, because pytest defines it.

### `indigo.Dict` is missing four `dict` methods

Applies to `pluginPrefs`, `valuesDict`, `pluginProps` and anything else Indigo hands you as a dict.
Measured on 2026.1.

- **Symptom**: `AttributeError: 'Dict' object has no attribute 'pop'`. Inside a broad `except` it
  is silent: the flag is never cleared and nothing is logged.
- **Cause**: `indigo.Dict` has no `pop`, `popitem`, `setdefault` or `copy`. It does have `get`,
  `keys`, `values`, `items`, `update`, `clear`, `to_dict`, `in` and `del d[key]`.
- **Fix**: remove with `if key in d: del d[key]`. Copy with `indigo.Dict(d)` or `d.to_dict()`.
- **Detect**: grep for `.pop(`, `.popitem(`, `.setdefault(` and `.copy()` on Indigo objects.

### Nested reads from an `indigo.Dict` are copies

- **Symptom**: `prefs["items"].append(x)` runs without error and the item is not there afterwards.
- **Cause**: reading a nested list or dict returns a copy, so the mutation is made on the copy.
- **Fix**: read, modify, assign back: `items = prefs["items"]; items.append(x); prefs["items"] = items`.
  To overwrite one nested value, `setitem_in_item` avoids the copy (documented in
  `reference/canonical/scripting/iom-concepts.md`).
- **Detect**: any in-place mutation chained off a subscript of prefs, props or a values dict.

---

## State writes

### `updateStateOnServer`: pass everything after `value` by keyword

Signature read from a live 2026.1 server:

```
updateStateOnServer(key, value [, decimalPlaces=-1 [, triggerEvents=True [, clearErrorState=True [, uiValue=None]]]])
```

- **Symptom**: `dev.updateStateOnServer(k, v, False)` was meant to keep the device's error flag. It
  clears the flag and sets `decimalPlaces=0`.
- **Cause**: the third positional argument is `decimalPlaces`. The docs table reads as if it were
  `clearErrorState`.
- **Fix**: `dev.updateStateOnServer(k, value=v, clearErrorState=False)`. Keywords only.
- **Detect**: any call with more than two positional arguments.

To read the real signature of any Indigo call, ask the server instead of the docs:

```sh
/usr/local/indigo/indigo-host -e "return indigo.Device.updateStateOnServer.__doc__"
```

### Every state write moves `lastSuccessfulComm`, and most clear the error flag

Measured on 2026.1, on a device in an error state, writing a state back unchanged:

| Call | Error flag | `lastSuccessfulComm` / `lastChanged` |
|---|---|---|
| `setErrorStateOnServer("same text")` | kept | not moved |
| `setErrorStateOnServer(None)` | cleared | not moved |
| `updateStateOnServer(key, value=v)` | cleared | moved |
| `updateStateOnServer(key, value=v, clearErrorState=False)` | kept | moved |
| `updateStatesOnServer([{key, value}])` | cleared | moved |
| `updateStatesOnServer([{key, value, "clearErrorState": False}])` | cleared (key ignored) | moved |

- **Symptom**: an offline device looks recently heard from, or its error flag vanishes on the next
  refresh pass.
- **Cause**: a write counts as communication even when the value is unchanged. The batch call has
  no way to preserve the error flag.
- **Fix**: skip the write when the value is unchanged. To write and keep the flag, use the
  single-key call with `clearErrorState=False`.
- **Detect**: a refresh or health loop that writes states unconditionally to devices it also marks
  unreachable.

These calls are refused from an external `indigo-host` script ("state error updating of devices is
private"). Experiments like this one have to run inside the owning plugin.

### Display text (`uiValue`) does not clear itself

Measured on 2026.1. Whether a later write without `uiValue` removes earlier display text depends
on the state type:

- `sensorValue`: any write without `uiValue` removes the text.
- `curEnergyLevel`, `accumEnergyTotal` and plugin-defined Number states: a same-value write keeps
  the text; a changed value removes it.
- Bool `onOffState`: keeps the text even when the value changes.
- String states: kept on a same-value write (a changed value was not measured).
- A same-value write that only sets `uiValue` changes the text and fires no trigger. The text is
  held by the server and survives a plugin or server restart.

Not measured: thermostat temperature inputs, lock devices.

- **Symptom**: stale text such as "offline" stays on a device that is reporting again.
- **Fix**: pass `uiValue=""` explicitly to remove text. It was the only rule that held for every
  type tested.
- **Detect**: code that assumes the next plain write resets the text, and code that reads blank
  display text as "this state holds no reading".

### New states do not reach devices that already exist

- **Symptom**: after an update that adds a `<State>`, every write to it logs
  `device "…" state key newState not defined (ignoring update request)`. Devices created after the
  update work; older ones do not.
- **Cause**: Indigo re-reads a device's state list only when its dialog is dismissed, or when the
  plugin asks.
- **Fix**: call `dev.stateListOrDisplayStateIdChanged()` in `deviceStartComm`, before the first
  state write. Catch and log a failure there so one device cannot stop the rest from starting.
- **Detect**: a diff that adds a `<State>` to an existing device type with no refresh call. A test
  device that accepts any key will not catch it.

---

## Lookups and cross-plugin calls

### `indigo.devices[id]` fails in two different ways

- **Symptom**: a busy or disconnected server is treated as "the user deleted the device", and
  whatever the lookup guarded is skipped without a word.
- **Cause**: the collection raises `KeyError` for "no such object" and other exceptions for "the
  lookup itself failed". One `except Exception` merges them. The same holds for `indigo.variables`
  and the other collections.
- **Fix**: catch `KeyError` first and handle it as "gone". Catch everything else separately, log a
  warning that names what was skipped, and do not report it as an empty result.
- **Detect**: `except Exception` (or a bare `except`) around a collection lookup that returns
  `None`, `[]` or a default.

### `getPlugin` never raises

Measured on 2025.2.

- **Symptom**: a mistyped plugin id is reported as "installed but disabled".
- **Cause**: `indigo.server.getPlugin(id)` always returns a plugin object. For an unknown id,
  `isInstalled()`, `isEnabled()` and `isRunning()` are all `False` and `pluginFolderPath` is `""`.
- **Fix**: check `isInstalled()` first, then `isEnabled()` (both documented in
  `reference/canonical/scripting/reference/plugin-info.md`). `pluginFolderPath` gives the bundle
  path for enabled and disabled plugins alike.
- **Detect**: `try/except` around `getPlugin` (dead code), or `isEnabled()` used as the existence
  check.

### `executeAction` only reports a bad action id when it waits

Measured on 2025.2.

```
executeAction("bogusId", waitUntilDone=True)   -> raises InvalidAction
executeAction("bogusId", waitUntilDone=False)  -> returns None, no exception
executeAction(anything) on a disabled plugin   -> raises PluginDisabled
```

- **Symptom**: a fire-and-forget call to an action that does not exist looks like success.
- **Fix**: use `waitUntilDone=True` (the default) wherever the caller needs to know the action
  exists and ran. The reference (`reference/canonical/scripting/reference/plugin-info.md`) documents
  the `None` return; the two exceptions are not documented.
- **Detect**: `waitUntilDone=False` on a call whose failure would matter.

An action declared with an empty `<ConfigUI/>` still receives the props sent to it, so hidden
actions with no declared fields are callable with props. Where an action does declare fields, match
their ids exactly (see [`concepts/actions.md`](concepts/actions.md)).

### Action return values: dict keys must be valid XML names

Measured on 2025.2.

- **Symptom**: the action logs `LowLevelBadParameterError -- illegal XML tag name character` and
  returns nothing. A caller using `waitUntilDone=True` hangs for minutes, and while it hangs the
  Indigo Web Server can stop answering.
- **Cause**: Indigo serialises an action's return value as XML, so each dict key becomes a tag
  name. A key that starts with a digit, such as a device id, is illegal.
- **Fix**: return only `None`, bools, numbers, strings, lists, and dicts whose keys use only a
  letter or `_` first, then letters, digits, `-`, `_` and `.` (so no spaces), and do not start with
  `xml`.
  Put ids in values, never in keys. The allowed types are listed in
  `reference/canonical/plugin-dev/reference/xml/actions.md`; the rule for keys is not. Check the shape at every return if the data is
  built dynamically.
- **Detect**: an action callback that returns a dict keyed by ids, or by any runtime string.

The first time you call a new action that returns a value, call it from an `indigo-host` script
with `waitUntilDone=True`, not through a web or MCP client that a hang would take down.

### Device groups are ordered by age, and the oldest member is the root

Measured on 2025.2 with a controlled experiment.

- **Symptom**: a "parent" device created after its children never becomes the group root. Deleting
  what you believe is a child raises, because it is the root.
- **Cause**: `indigo.device.groupWithDevice(a, b)` gives the same result in either argument order.
  Members are ordered by creation, and the oldest is the root.
- **Fix**: create the intended root first. A partial group is repaired by adding the missing
  members. Ungroup every member before deleting a family, because deleting the root of a non-empty
  group raises.
- **Detect**: code that depends on argument order, or that creates children before the parent.

---

## XML and dialogs

### ConfigUI value callbacks must return `indigo.Dict`

Applies to `getDeviceConfigUiValues`, `getPrefsConfigUiValues`, `getMenuActionConfigUiValues`,
`getActionConfigUiValues` and `getEventConfigUiValues`, for both members of the
`(values, errors)` tuple. Measured on 2025.2.

- **Symptom**: the dialog opens with only its XML defaults. Fields gated by `visibleBindingId`
  stay hidden, so the dialog looks as if the feature was never written. No plugin code appears in
  any traceback. The only trace is one event-log line:

  ```
  Error in plugin execution UiGetValues2:
  type: No registered converter was able to extract a C++ reference to type CXmlDict from this Python object of type dict
  ```

- **Cause**: a plain `dict` fails inside Indigo's bridge, after your callback has returned.
- **Fix**: build both members as `indigo.Dict` and return `(values, errors)`. Callbacks that
  receive `plugin_props` (device, action, event) start from `indigo.Dict(plugin_props)`. The prefs
  and menu callbacks have no such parameter and start from `indigo.Dict()`. Signatures are in
  [`concepts/plugin-lifecycle.md`](concepts/plugin-lifecycle.md).
- **Detect**: any of the five callbacks returning `{}`, `dict(...)` or a dict literal.

### `visibleBindingValue` is a contains match

- **Symptom**: a field shows for a value it should not match.
- **Cause**: the binding matches if the bound field's value contains the string. It is not an
  equality test. The reference says so, in `reference/canonical/plugin-dev/reference/xml/configui/label.md`,
  but it is easy to miss.
- **Fix**: use marker values that are not substrings of one another (`"yes"` and `"no"` are safe;
  `"on"` and `"none"` are not).
- **Detect**: binding values where one is contained in another.

### A menu separator needs an `id`

Measured on 2025.2.

- **Symptom**: the plugin fails in `__init__` with
  `ValueError: required XML attribute 'id' is missing or empty in <MenuItem> of file MenuItems.xml`.
- **Cause**: an empty element renders as a separator, but the `id` attribute is still required.
  The reference documents this for `<Action>` (`reference/canonical/plugin-dev/reference/xml/actions.md`)
  and not for `<MenuItem>`.
- **Fix**: `<MenuItem id="sep1"/>` in `MenuItems.xml`; `<Action id="sep1" uiPath="…"/>` in
  `Actions.xml`. Some plugins also add `type="separator"`.
- **Detect**: a self-closing `<MenuItem/>` or `<Action/>` with no `id`.

More generally, the reference tells you what is supported, and it leaves things out. When a UI
feature seems to be missing, look at how the plugins that ship with Indigo do it before concluding
it cannot be done.

---

## HTTP handlers

### POST requests lose trailing path components

Measured on 2025.2.

- **Symptom**: `GET …/message/<bundleId>/<handler>/42` works. The same URL with POST reaches the
  handler with no id.
- **Cause**: `action.props["file_path"]` is filled in for GET only. Query arguments
  (`url_query_args`) arrive on both.
- **Fix**: a handler that changes something, and so should be POST, takes its ids from the query
  string: `POST …/<handler>?id=42`.
- **Detect**: a handler that reads `file_path` and is documented or called as POST.

---

## Running and deploying

### Reload a plugin; do not kill its process

- **Symptom**: after `kill <pid>` the plugin comes back with a new pid and logs activity, but
  something it registered at startup no longer works (subscriptions to another plugin, for
  example).
- **Cause**: Indigo restarts a killed plugin after five seconds, but `shutdown()` and
  `deviceStopComm` never ran, so the teardown and the matching setup on the other side are skipped.
  The event log shows `unexpectedly stopped -- restarting in 5 seconds` where a reload shows
  `Stopping plugin` and `Stopped`.
- **Fix**: use Plugins → Reload, or the restart call of the API you are driving Indigo with.
- **Detect**: after any restart, check that the plugin does its job (a state changes, a message
  arrives). A new pid proves nothing.

### External edits to a plugin's prefs file are overwritten

- **Symptom**: you edit `com.<id>.indiPref`, restart the plugin, and the old value is back.
- **Cause**: on a clean shutdown Indigo writes the in-memory `pluginPrefs` back to disk, over your
  edit.
- **Fix**: change prefs through the Configure dialog. If the file has to be edited, disable the
  plugin first so nothing is held in memory. Reading the file is always safe.

### `requirements.txt` is processed once, and can be skipped without a message

- **Symptom**: `No module named X` on startup, and the event log has no
  `Processing requirements for plugin` line, or it says `previously processed, continuing startup`.
- **Cause**: Indigo skips the install when the success marker exists in `Contents/Packages/`. The
  filename carries the Python version: `3.13-pip-install-log-success.txt` on 2025.2 and 2026.1,
  and plain `pip-install-log-success.txt` on 2025.1 and older. (The release notes in
  `reference/canonical/user/release-notes.md` are right about this; the packages guide still shows
  the old name.) A failed run leaves the matching
  `-error.txt` file beside it, which holds pip's output. A marker shipped in the bundle by accident
  means the install never runs for anyone. Some plugins have also been seen to skip the step with
  no log line at all, cause unknown.
- **Fix**: delete the marker file and reload. (A failed install is retried on each reload, per
  `reference/canonical/scripting/guides/python-packages.md`.) If the step still does not run, run pip by hand
  **on the Indigo server**, with that server's Indigo Python, targeting `Contents/Packages`.
  Wheels built on a Mac with a different CPU architecture will not load.
- **Detect**: a marker file, or pip-installed packages, committed under `Contents/Packages`. Keep
  that folder in `.gitignore`; the only exception is a deliberately hand-bundled pure-Python package.

---

## Why the tests were green

Several entries above shipped with a passing suite. In each case the test double was more
forgiving than Indigo:

| What shipped | Why the suite passed |
|---|---|
| `pluginPrefs.pop(...)` | the stand-in for `indigo.Dict` subclassed `dict` |
| `updateStateOnServer(k, v, False)` | the fake was written from the docs, with the same wrong order |
| writes to an undeclared state | the fake device accepted any key |
| `__file__` | pytest defines it |

Rules for a fake of anything Indigo provides:

1. Copy the real signature, read from the server, not from the docs.
2. Make it fail where Indigo fails: missing `Dict` methods raise, unknown state keys raise.
3. Use the fake everywhere in the harness. Prefs set up as `{}` bypass the guard.

Testing patterns are in [`patterns/testing.md`](patterns/testing.md).

---

## Field notes kept with their topic

These are covered in full elsewhere. One line each, so this page works as a complete index.

| Trap | Where |
|---|---|
| State ids: strict naming, `LowLevelBadParameterError` | [`concepts/devices.md`](concepts/devices.md) |
| Reserved state names such as `batteryLevel` shadow native properties | [`concepts/devices.md`](concepts/devices.md) |
| `getDeviceStateList` returns a live list; copy before changing it | [`concepts/devices.md`](concepts/devices.md) |
| `pluginProps` keys cannot start with `_` (prefs keys can) | [`concepts/devices.md`](concepts/devices.md), [`concepts/plugin-preferences.md`](concepts/plugin-preferences.md) |
| `deviceUpdated` needs a self-loop guard | [`concepts/devices.md`](concepts/devices.md) |
| `getDependencies`: never-empty dict, group siblings | [`concepts/devices.md`](concepts/devices.md) |
| `uiPath` must be PascalCase with no spaces, or the client crashes | [`concepts/actions.md`](concepts/actions.md) |
| Cross-plugin `executeAction`: action id and prop names must match exactly | [`concepts/actions.md`](concepts/actions.md) |
| Custom events: methods that do not exist | [`concepts/events.md`](concepts/events.md) |
| The longest `Label` sets the label column width | [`concepts/configui.md`](concepts/configui.md) |
| A checkbox `Description` is one line and a hard return cuts it off; on a text field it is not shown | [`concepts/configui.md`](concepts/configui.md) |
| ConfigUI value callbacks run on every dialog open and override `defaultValue` | [`concepts/plugin-lifecycle.md`](concepts/plugin-lifecycle.md) |
| `super()` rules for lifecycle and device callbacks | [`concepts/plugin-lifecycle.md`](concepts/plugin-lifecycle.md) |
| `time.sleep` in the concurrent thread blocks shutdown | [`concepts/plugin-lifecycle.md`](concepts/plugin-lifecycle.md) |
| Validation errors without `showAlertText` show only as a red field and a hover tooltip | [`accessibility.md`](accessibility.md) |
| Controls with no label, colour-only meaning, and HTML pages a screen reader cannot use | [`accessibility.md`](accessibility.md) |

## Adding an entry

Add an entry when a behaviour cost real time and is missing from the canonical reference, or is in
it but easy to miss (cite the page). Keep the four
parts, say which Indigo version it was measured on, and say what was not measured. If the lesson
belongs to one topic and needs long examples, put it in the matching `concepts/` page and add a
row to the table above.

If the Detect line can be checked by a machine without false alarms, add a rule for it to
`tools/lint_plugin.py`, with a test. `/indigo:review` runs that script and then reads this page.
