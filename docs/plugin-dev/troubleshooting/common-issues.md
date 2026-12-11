# Common Issues and Troubleshooting

## Plugin Won't Start

### Plugin Not Appearing in Indigo

**Symptoms**: Plugin doesn't show up in Plugins menu

**Causes & Solutions**:

1. **Wrong Location**
   ```bash
   # Plugins should be in one of these locations (substitute your Indigo version):
   /Library/Application Support/Perceptive Automation/Indigo 2026.1/Plugins/
   /Library/Application Support/Perceptive Automation/Indigo 2026.1/Plugins (Disabled)/
   ```

2. **Bundle Extension Wrong**
   - Must be `.indigoPlugin` (not `.plugin` or `.indigoplugin`)

3. **Info.plist Invalid**
   - Check XML syntax is valid
   - Ensure required keys present: `CFBundleIdentifier`, `ServerApiVersion`, `PluginVersion`

4. **Restart Indigo**
   - Quit and restart Indigo server completely

### Plugin Won't Enable

**Symptoms**: Plugin appears but can't be enabled or immediately disables

**Check Event Log** for errors:

1. **Python Syntax Errors**
   ```
   Error: File "plugin.py", line 42
       print "hello"
                   ^
   SyntaxError: Missing parentheses in call to 'print'
   ```
   - Fix Python 3 syntax (see [Python 3 Migration](../../reference/Python3-Migration-Guide.md))

2. **Import Errors**
   ```
   ModuleNotFoundError: No module named 'requests'
   ```
   - Add a `requirements.txt` in `Contents/Server Plugin/` — Indigo auto-installs on load (needs `ServerApiVersion` ≥ 3.4)
   - Preferred over relying on system Python packages (which vanish on Python upgrades). Manual bundling into `Contents/Packages/` via `pip3 install -t` is supported for limited cases — see [Bundling packages by hand](#bundling-packages-by-hand-when-it-is-right-and-when-it-breaks)
   - See [Python Dependencies](#python-dependency-issues) below

3. **API Version Mismatch**
   ```
   Error: Plugin requires API version 3.0 but server is running 2.5
   ```
   - Update Indigo or change `ServerApiVersion` in Info.plist

4. **Duplicate Bundle Identifier**
   ```
   Error: Plugin with bundle ID com.example.plugin already loaded
   ```
   - Change `CFBundleIdentifier` to unique value

### Plugin Crashes on Startup

**Check for**:

1. **Accessing Indigo Database in `__init__`**
   ```python
   # WRONG
   def __init__(self, ...):
       super().__init__(...)
       self.dev = indigo.devices["MyDevice"]  # Too early!

   # RIGHT
   def __init__(self, ...):
       super().__init__(...)

   def startup(self):
       self.dev = indigo.devices["MyDevice"]  # Safe here
   ```

2. **Not Calling `super().__init__()`**
   ```python
   def __init__(self, ...):
       super().__init__(...)  # MUST be here
   ```

3. **Exception in startup()**
   ```python
   def startup(self):
       try:
           # Your code
       except Exception as e:
           self.logger.exception(e)  # Log it!
   ```

4. **AttributeError: 'super' object has no attribute 'startup' (or 'shutdown')**
   ```
   Error in plugin execution startup:
   File "plugin.py", line 43, in startup
   type: 'super' object has no attribute 'startup'
   ```

   **Cause**: Calling `super().startup()` or `super().shutdown()` when these methods don't exist in `indigo.PluginBase`

   **Solution**: Remove the super() calls - these are pure callbacks:
   ```python
   # WRONG
   def startup(self):
       super().startup()  # Error!
       self.logger.info("Starting")

   def shutdown(self):
       self.logger.info("Stopping")
       super().shutdown()  # Error!

   # RIGHT
   def startup(self):
       # No super() call needed
       self.logger.info("Starting")

   def shutdown(self):
       # No super() call needed
       self.logger.info("Stopping")
   ```

   **Note**: Only these methods need `super()` calls:
   - ✅ `__init__()` - **REQUIRED**: `super().__init__(...)`
   - ✅ `deviceStartComm()` - Recommended: `super().deviceStartComm(dev)`
   - ✅ `deviceStopComm()` - Recommended: `super().deviceStopComm(dev)`
   - ✅ `deviceUpdated()` - Recommended: `super().deviceUpdated(origDev, newDev)`
   - ✅ `variableUpdated()` - Recommended: `super().variableUpdated(origVar, newVar)`
   - ❌ `startup()` - **DO NOT** call super()
   - ❌ `shutdown()` - **DO NOT** call super()

## Device Issues

### `LowLevelBadParameterError -- illegal XML tag name character`

This is Indigo's catch-all rejection from the XML serialiser when something
in your `getDeviceStateList()` output, `replacePluginPropsOnServer()` payload,
or `stateListOrDisplayStateIdChanged()` refresh contains a character it
considers invalid for an XML element name. The error message does **not**
identify which key is bad. Three undocumented rules cause it; see
[concepts/devices.md → State ID naming rules](../concepts/devices.md#state-id-naming-rules-undocumented-but-strict)
for the full diagnosis. Quick checklist:

- State IDs must be camelCase ASCII, no underscores (`colorTempStartup`, NOT `color_temp_startup`)
- `dev.pluginProps` keys via `replacePluginPropsOnServer` cannot start with `_`
- Don't append to the LIVE list returned by `indigo.PluginBase.getDeviceStateList()` — make a `list(...)` copy first

### Device Won't Create

**Check**:

1. **Device type ID matches Devices.xml**
   ```python
   # In code:
   dev = indigo.device.create(..., deviceTypeId="myDeviceType")

   # In Devices.xml:
   <Device type="custom" id="myDeviceType">
   ```

2. **Required configuration fields**
   - Implement `validateDeviceConfigUi()` to catch config errors

### Device States Not Updating

**Common causes**:

1. **State ID doesn't match Devices.xml**
   ```python
   # In code:
   dev.updateStateOnServer('temperature', value=72)

   # Must match Devices.xml:
   <State id="temperature">
   ```

2. **Device not enabled**
   ```python
   if dev.enabled:
       dev.updateStateOnServer(...)
   ```

3. **State type mismatch**
   ```python
   # State defined as Integer in XML
   dev.updateStateOnServer('temp', value="72")  # WRONG - should be int
   dev.updateStateOnServer('temp', value=72)    # RIGHT
   ```

### Device State List Changes Not Appearing

**Solution**: Call after changing Devices.xml:
```python
def deviceStartComm(self, dev):
    try:
        dev.stateListOrDisplayStateIdChanged()  # Refresh states, before the first write
    except Exception:
        self.logger.exception(f"Could not refresh the state list for {dev.name}")
```

## Threading Issues

### Plugin Won't Shut Down Cleanly

**Cause**: `runConcurrentThread()` not using `self.sleep()`

```python
# WRONG
def runConcurrentThread(self):
    while True:
        self.poll_devices()
        time.sleep(60)  # Blocks shutdown!

# RIGHT
def runConcurrentThread(self):
    try:
        while True:
            self.poll_devices()
            self.sleep(60)  # Allows interruption
    except self.StopThread:
        pass  # Clean shutdown
```

### Thread Exits Prematurely

**Cause**: `runConcurrentThread()` returning instead of looping

```python
# WRONG
def runConcurrentThread(self):
    self.poll_devices()  # Runs once and exits!

# RIGHT
def runConcurrentThread(self):
    try:
        while True:
            self.poll_devices()
            self.sleep(60)
    except self.StopThread:
        pass
```

## Configuration UI Issues

### Dynamic List Not Updating

**Solution**: Add `dynamicReload="true"` to field:
```xml
<Field id="deviceList" type="menu">
    <List class="self" method="get_devices" dynamicReload="true"/>
</Field>
```

### Validation Not Working

**Check**:

1. **Return tuple format**
   ```python
   def validateDeviceConfigUi(self, values_dict, type_id, dev_id):
       errors_dict = indigo.Dict()

       if error_condition:
           errors_dict['fieldId'] = "Error message"
           return (False, values_dict, errors_dict)  # Note the tuple

       return (True, values_dict)  # Success tuple
   ```

2. **Field IDs match**
   ```python
   # Error dict key must match field ID in XML
   errors_dict['address'] = "Invalid address"
   ```

### Changes Not Saving

**Cause**: Returning `False` instead of tuple from validation:
```python
# WRONG
def validateDeviceConfigUi(self, values_dict, type_id, dev_id):
    return True  # Wrong return type

# RIGHT
def validateDeviceConfigUi(self, values_dict, type_id, dev_id):
    return (True, values_dict)  # Correct tuple
```

## Python Dependency Issues

### Using requirements.txt (Recommended)

Indigo 2023.2+ auto-installs Python packages from `Contents/Server Plugin/requirements.txt`:

```
# Contents/Server Plugin/requirements.txt
requests==2.32.5
paho-mqtt==2.1.0
zeroconf==0.148.0
```

**How Indigo handles it:**
1. On plugin load, Indigo checks for `requirements.txt`
2. Runs `pip install` into `Contents/Packages/` using Indigo's Python
3. Creates a success marker in `Contents/Packages/` (filename varies — see below)
4. On subsequent restarts, skips installation if the marker exists

The marker filename is version-keyed:

| Indigo         | Success file (in `Contents/Packages/`)        |
|----------------|-----------------------------------------------|
| 2025.2, 2026.1 | `3.13-pip-install-log-success.txt`            |
| 2025.1 / older | `pip-install-log-success.txt`                 |

Never `pip install` into the system Python — those packages disappear on any Python upgrade. `requirements.txt` is the **preferred** path (auto-install requires `ServerApiVersion` ≥ 3.4); manual bundling into `Contents/Packages/` with `pip3 install -t` is the fallback for older API levels and a few other cases, described in [Bundling packages by hand](#bundling-packages-by-hand-when-it-is-right-and-when-it-breaks). See also canonical `reference/canonical/scripting/guides/python-packages.md`.

### Force Reinstall

If you change `requirements.txt` or packages are corrupted:
1. Delete the success marker (see filename table above)
2. Restart the plugin
3. Indigo will re-run `pip install`

### Architecture Mismatch Errors

**Symptoms**: `dlopen` error mentioning "incompatible architecture" or wrong cpython version
```
dlopen(.../zeroconf/_cache.cpython-311-darwin.so):
  mach-o file, but is an incompatible architecture (have 'arm64', need 'x86_64')
```

**Cause**: Packages were manually bundled (`pip install -t`) on a different machine than the Indigo server. Compiled `.so` files are architecture-specific (arm64 vs x86_64) and Python-version-specific (cpython-311 vs cpython-310).

**Solution**:
1. Remove the manually bundled packages from `Contents/Packages/`
2. Delete the success marker (see the filename table above)
3. Use `requirements.txt` instead — Indigo will install with the correct architecture and Python version
4. Add `Contents/Packages/` to `.gitignore` to prevent committing compiled files

If the install does not run at all (no `Processing requirements for plugin` line in the event
log), see the `requirements.txt` entry in [`../gotchas.md`](../gotchas.md#requirementstxt-is-processed-once-and-can-be-skipped-without-a-message).

### Bundling packages by hand: when it is right, and when it breaks

`requirements.txt` is the default. Bundling a package into `Contents/Packages/` yourself
(`pip3 install -t`, documented in `reference/canonical/scripting/guides/python-packages.md`) is a
deliberate exception, and it depends on what the package contains.

| Package | Bundle by hand? |
|---|---|
| Pure Python, no compiled parts, in all of its dependencies | Workable. No architecture problem; see the note on Python versions below. |
| Has compiled parts (`.so` files), itself or in a dependency | Only if built on the Indigo server itself, with that server's Indigo Python. A build from another Mac fails with `dlopen` errors. |

Reasons to bundle a pure-Python package: the plugin targets `ServerApiVersion` below 3.4, where
`requirements.txt` is not processed; the pip install would pull in a dependency that has to be
compiled on the user's machine and may fail there; or the plugin must work with no network at
install time. Say why in the repo, and pin the bundled version.

"Pure Python" has to hold for the whole dependency tree as installed. pip decides which
dependencies to fetch using the Python that runs it, so install with the oldest Python the plugin
supports, or a package needed only on older versions will be missing there.

A hand-bundled package is the one thing under `Contents/Packages/` that belongs in git. Keep the
folder ignored and add a narrow exception for that package (`!Contents/Packages/<package>/`).
Never commit a pip marker file or anything pip installed from `requirements.txt`.

Rules either way:

- Do not use `sys.path.insert()` to reach `Contents/Packages/`. Indigo puts it on the path; just
  `import`.
- Do not mix the two for the same package. If a hand-bundled copy is present, Indigo may load it
  in preference to the one `requirements.txt` installs.
- Do not build paths with `__file__`. It is not defined in Indigo's plugin environment; use
  `self.pluginFolderPath`.

## Upgrading to Indigo 2025.2 / Python 3.13

*Applies when moving from 2025.1 or older to 2025.2 or later (2026.1 also ships Python 3.13) — earlier Indigo versions ship Python 3.10 or 3.11.*

Indigo 2025.2 ships Python 3.13.9. Several stdlib and popular-library changes between 3.11 and 3.13 break plugins that worked on 2025.1.

### `telnetlib` removed from the Python 3.13 stdlib

```
ModuleNotFoundError: No module named 'telnetlib'
```

**Fix**: add `telnetlib-313-and-up` to your `requirements.txt`. The shim restores the same import path so existing code keeps working.

### `websockets` v14+ — `extra_headers` renamed

```
TypeError: connect() got unexpected keyword argument 'extra_headers'
```

**Fix**: rename `extra_headers=` to `additional_headers=` in `websockets.connect()`. This is a `websockets` library change (v14+), not Python 3.13 itself — pinning `websockets<14` in `requirements.txt` is the alternative.

### `matplotlib` — `legendHandles` removed

```
AttributeError: 'Legend' object has no attribute 'legendHandles'
```

**Fix**: use `legend_handles` (snake_case) instead — e.g. `ax.legend().legend_handles`.

### `matplotlib` — `plot_date` deprecated

```
MatplotlibDeprecationWarning: plot_date was deprecated in 3.9 and will be removed in 3.11. Use plot() instead.
```

**Fix**: replace `ax.plot_date(...)` with `ax.plot(...)`. Matplotlib auto-formats date axes on `plot()` — no extra setup needed.

## Python 3 Issues

### Common Migration Errors

See [Python 3 Migration Guide](../../reference/Python3-Migration-Guide.md) for complete list.

**Most Common**:

1. **Print statements**
   ```python
   # Python 2
   print "hello"

   # Python 3
   print("hello")
   ```

2. **Exception syntax**
   ```python
   # Python 2
   except Exception, e:

   # Python 3
   except Exception as e:
   ```

3. **Unicode/String**
   ```python
   # Python 2
   isinstance(s, unicode)

   # Python 3
   # All strings are unicode, just use str
   isinstance(s, str)
   ```

4. **Dictionary iteration**
   ```python
   # Python 2
   for k, v in d.iteritems():

   # Python 3
   for k, v in d.items():
   ```

5. **State image constant**
   ```python
   # Python 2
   indigo.kStateImageSel.None

   # Python 3
   indigo.kStateImageSel.NoImage
   ```

### `UnicodeDecodeError: 'ascii' codec can't decode byte 0xe2`

**Symptom:**
```text
UnicodeDecodeError: 'ascii' codec can't decode byte 0xe2 in position N: ordinal not in range(128)
```
Triggered by code like:
```python
exec(open(SOME_PATH).read())
# or
text = open(some_path).read()
```

**Cause:** `IndigoPluginHost3` runs Python with a locale that makes the built-in `open()` default to **ASCII** encoding rather than UTF-8. Any source file or text file containing common non-ASCII characters fails to decode:

| Byte sequence | Character | Where it appears |
|---------------|-----------|------------------|
| `0xe2 0x80 0x94` | `—` (em-dash) | comments, docstrings, log messages |
| `0xe2 0x86 0x92` | `→` (arrow) | log messages (`Hall Lamp → blue`) |
| `0xc2 0xb0` | `°` | temperature strings |
| `0xc2 0xa3` | `£` | currency in error messages |

This bites:
- Scripts that `exec()` another script to reuse its functions (the "core-only" / shared-module pattern used by many automation setups)
- Plugins reading bundled `.json`, `.txt`, or `.py` resource files with bare `open()`
- Any code that loads UTF-8 user content (MQTT payloads written to disk, scraped web data, etc.)

**Fix:** always pass `encoding="utf-8"` explicitly to `open()` when reading text:
```python
# WRONG — relies on Indigo's locale default (ASCII)
with open(path) as f:
    contents = f.read()

# RIGHT — explicit UTF-8
with open(path, encoding="utf-8") as f:
    contents = f.read()
```

For the `exec()` pattern (e.g. when one script reuses functions from another), pass `globals()` explicitly as well — see the next section.

Indigo's own logs, plugin sources, MQTT payloads, and JSON configs are all UTF-8 in practice. Defaulting to `encoding="utf-8"` everywhere is the safe rule.

**Note:** `Path.read_text()` has the same default-encoding issue — pass `encoding="utf-8"` there too if you're using `pathlib`.

### `NameError: name 'log' is not defined` after `exec()`-ing a shared library

**Symptom:** A trigger or action script `exec()`s another script to reuse its functions (the "core-only" / shared-library pattern), but every call to a function from that library raises:
```text
NameError: name '<function>' is not defined
```
The exec call itself succeeds with no error.

**Cause:** Indigo runs embedded trigger/action scripts **inside a function wrapper**, not at true module level. At the point of your `exec()` call, `globals()` and `locals()` are *different* dicts. Python's `exec()` semantics in that case put any new definitions into `locals()` only — i.e. the wrapper function's local scope. The library's functions are defined, but they never reach the global namespace where the subsequent code looks them up.

**Fix:** pass `globals()` to `exec()` explicitly so definitions land in the module global namespace:
```python
LIBRARY_PATH = "/Library/Application Support/Perceptive Automation/Python Scripts/Some_Library.py"

with open(LIBRARY_PATH, encoding="utf-8") as _f:
    exec(_f.read(), globals())   # ← globals() makes the functions visible below

# Now functions defined in Some_Library.py resolve correctly:
log("Library loaded")
do_something()
```

Without `globals()`, `exec()` runs as if inside a class body (per Python's documented behaviour when globals and locals are different) and `def` statements bind names locally.

**Why this is Indigo-specific:** a normal Python script run from the command line has `globals() is locals()` at module level, so bare `exec(code)` works as expected. Indigo's plugin host wraps embedded scripts, breaking that assumption. The pairing of this with the UTF-8 default (above) means the "exec a shared library" pattern needs *both* `encoding="utf-8"` AND `globals()` to work reliably under Indigo.

## HTTP Responder Issues

### 404 Errors

**Check URL format**:
```
http://localhost:8176/message/{bundle_id}/{method_name}/...
```

**Example**:
```
http://localhost:8176/message/com.example.plugin/api/device.json
```

### Method Not Called

**Verify**:

1. **Method signature correct**
   ```python
   def my_handler(self, action, dev=None, caller_waiting_for_result=None):
       reply = indigo.Dict()
       reply["content"] = "response"
       reply["status"] = 200
       return reply
   ```

2. **Return dict with required keys**
   - `status` - HTTP status code
   - `content` - Response body
   - `headers` (optional) - Dict of HTTP headers

## Performance Issues

### Slow Plugin

**Check**:

1. **Polling too frequently**
   ```python
   # Too fast
   self.sleep(1)  # Every second

   # Better
   self.sleep(30)  # Every 30 seconds
   ```

2. **Too many state updates**
   ```python
   # SLOW - 5 separate database writes
   dev.updateStateOnServer('state1', value=1)
   dev.updateStateOnServer('state2', value=2)
   dev.updateStateOnServer('state3', value=3)
   dev.updateStateOnServer('state4', value=4)
   dev.updateStateOnServer('state5', value=5)

   # FAST - 1 database write
   dev.updateStatesOnServer([
       {'key': 'state1', 'value': 1},
       {'key': 'state2', 'value': 2},
       {'key': 'state3', 'value': 3},
       {'key': 'state4', 'value': 4},
       {'key': 'state5', 'value': 5},
   ])
   ```

3. **Unnecessary device iteration**
   ```python
   # Iterates ALL devices in Indigo
   for dev in indigo.devices:

   # Only your plugin's devices
   for dev in indigo.devices.iter("self"):
   ```

### High CPU Usage

**Causes**:

1. **Tight loop without sleep**
   ```python
   # WRONG
   while True:
       do_work()  # No delay!

   # RIGHT
   while True:
       do_work()
       self.sleep(0.1)  # Give CPU a break
   ```

2. **Inefficient polling**
   - Poll less frequently
   - Use event subscriptions instead of polling when possible

## API Integration Issues

### 400 Bad Request: Malformed URL

**Symptoms**: API calls fail with 400 Bad Request, URL has double question marks (`??`)

**Example Error**:
```
400 Client Error: Bad Request for url:
http://api.example.com/endpoint?param1=value1?key=abc123
                                              ↑ Double ?
```

**Cause**: Adding `?key=...` to endpoint that already has query parameters

**Solution**: Check if endpoint already has `?` before adding parameters
```python
# WRONG - Always uses ?
url = f"{base_url}/{endpoint}"
if api_key:
    url += f"?key={api_key}"  # Breaks if endpoint has ?param=value

# RIGHT - Check for existing query params
url = f"{base_url}/{endpoint}"
if api_key:
    separator = "&" if "?" in endpoint else "?"
    url += f"{separator}key={api_key}"
```

**Example**:
```python
# Good: handles both cases
def make_api_call(self, endpoint, api_key=None):
    url = f"{self.base_url}/{endpoint}"

    if api_key:
        # Use & if endpoint already has ?, otherwise use ?
        separator = "&" if "?" in endpoint else "?"
        url += f"{separator}key={api_key}"

    return requests.get(url)

# Works with both:
make_api_call("info.json", api_key="abc123")
# → http://api.example.com/info.json?key=abc123

make_api_call("schedules.json?start_date=2024-01-01", api_key="abc123")
# → http://api.example.com/schedules.json?start_date=2024-01-01&key=abc123
```

### API Rate Limiting

**Best Practices**:
- Respect documented rate limits
- Implement exponential backoff on errors
- Cache responses when possible
- Use reasonable polling intervals (5+ minutes for status checks)
- Monitor remaining quota if API provides it

```python
def _make_api_call(self, endpoint):
    try:
        response = requests.get(url, timeout=10)

        if response.status_code == 429:
            self.logger.warning("Rate limit exceeded")
            # Consider backing off or caching more aggressively
            return None

        response.raise_for_status()
        result = response.json()

        # Log remaining quota if available
        if "quota_remaining" in result:
            remaining = result["quota_remaining"]
            if remaining < 100:
                self.logger.warning(f"Low API quota: {remaining} calls remaining")

        return result
    except requests.exceptions.Timeout:
        self.logger.error("API timeout")
        return None
```

## Debugging Tips

### Enable Debug Logging

```python
def __init__(self, ...):
    super().__init__(...)
    self.debug = True  # Enable debug logging

def some_method(self):
    self.logger.debug("Debug message")
    self.logger.info("Info message")
    self.logger.warning("Warning message")
    self.logger.error("Error message")
```

### Log Exceptions

```python
try:
    risky_operation()
except Exception as e:
    self.logger.exception(e)  # Logs full traceback
```

### Inspect Objects

```python
# Log device properties
self.logger.debug(f"Device: {dev.name}, ID: {dev.id}")
self.logger.debug(f"States: {dev.states}")
self.logger.debug(f"Props: {dev.pluginProps}")

# Convert to dict for JSON logging
import json
dev_dict = dict(dev)
self.logger.debug(json.dumps(dev_dict, indent=2, cls=indigo.utils.JSONDateEncoder))
```

### Check Indigo Event Log

All plugin output goes to Indigo Event Log window:
- **View** → **Event Log Window**
- Filter by your plugin name
- Look for ERROR and WARNING messages

### Use Indigo Debugger

Add breakpoint in code:
```python
indigo.debugger()  # Execution pauses here
```

Then use Indigo's Script Debugger to step through code.

## Getting Help

1. **Search Developer Forum**: https://forums.indigodomo.com/viewforum.php?f=18
2. **Post in Forum** with:
   - Indigo version
   - macOS version
   - Python version
   - Full error message from Event Log
   - Relevant code snippet
3. **Check Example Plugins** in SDK
4. **Review Official Docs**: https://www.indigodomo.com/docs/documents#technical_documents

## Official Resources

- [Plugin Developer's Guide](https://www.indigodomo.com/docs/plugin_guide)
- [Object Model Reference](https://www.indigodomo.com/docs/object_model_reference)
- [Developer Forum](https://forums.indigodomo.com/viewforum.php?f=18)
