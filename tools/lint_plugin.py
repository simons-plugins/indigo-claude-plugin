#!/usr/bin/env python3
"""Deterministic lint for Indigo plugin bundles (.indigoPlugin).

Standard library only. The plugin under test is never imported or executed;
Python is parsed with `ast` and XML with `xml.etree`.

Adding a rule:
  1. Write a small function `rule_indNNN_name(...)`.
       - per-Python-file rules take (ctx, module) and are listed in MODULE_RULES
       - per-bundle rules take (ctx) and are listed in BUNDLE_RULES
  2. Report with `ctx.add(RULE_ID, file, line, message)`; severity and the docs
     link come from the RULES table.
  3. Add the rule to RULES and write a "fires" and a "clean" test.
"""
from __future__ import annotations

import argparse
import ast
import fnmatch
import json
import os
import plistlib
import re
import subprocess
import sys
import warnings
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path

GOTCHAS = "docs/plugin-dev/gotchas.md"
BEFORE = "docs/plugin-dev/before-you-edit.md"
LIFECYCLE = "docs/plugin-dev/concepts/plugin-lifecycle.md"
A11Y = "docs/plugin-dev/accessibility.md"

# rule id -> (default severity, docs link, one-line title)
# Anchors are GitHub slugs of the headings in the linked page; a test checks them.
RULES = {
    "IND000": ("error", f"{BEFORE}", "file could not be parsed"),
    "IND001": ("error", f"{GOTCHAS}#__file__-is-not-defined",
               "__file__ used: error in plugin.py, warning in other Server Plugin modules"),
    "IND002": ("error", f"{LIFECYCLE}#runconcurrentthread-optional", "time.sleep in runConcurrentThread"),
    "IND003": ("error", f"{GOTCHAS}#updatestateonserver-pass-everything-after-value-by-keyword",
               "updateStateOnServer with more than 2 positional arguments"),
    "IND004": ("warning", f"{GOTCHAS}#indigodict-is-missing-four-dict-methods",
               "dict-only method on an indigo.Dict"),
    "IND005": ("error", f"{BEFORE}#xml-and-code-must-agree", "XML callback is not a method of Plugin"),
    "IND006": ("warning", f"{BEFORE}#xml-and-code-must-agree", "state key not declared in Devices.xml"),
    "IND007": ("warning", f"{GOTCHAS}#new-states-do-not-reach-devices-that-already-exist",
               "state added to an existing device type, no stateListOrDisplayStateIdChanged call (needs --base)"),
    "IND008": ("error", f"{LIFECYCLE}#lifecycle-methods", "super() misuse in a lifecycle callback"),
    "IND009": ("warning", f"{GOTCHAS}#a-menu-separator-needs-an-id", "MenuItem without an id"),
    "IND010": ("error", f"{BEFORE}#checking-your-work", "files changed but PluginVersion not bumped"),
    "IND011": ("error",
               f"{GOTCHAS}#requirementstxt-is-processed-once-and-can-be-skipped-without-a-message",
               "pip marker file in the bundle"),
    # Accessibility. All are warnings: each is a likely barrier, read in context before reporting.
    "IND012": ("warning", f"{A11Y}#a-control-with-no-label", "ConfigUI control with no label"),
    "IND013": ("warning", f"{A11Y}#a-button-whose-title-is-only-a-symbol",
               "ConfigUI button title has no words"),
    "IND014": ("warning", f"{A11Y}#text-that-points-at-a-colour",
               "text refers to a colour to convey meaning (dialog or HTML)"),
    "IND015": ("warning", f"{A11Y}#validation-errors-shown-only-in-red",
               "ConfigUI validation returns errors without showAlertText"),
    "IND016": ("warning", f"{A11Y}#an-image-with-no-alt-attribute", "HTML image with no alt attribute"),
    "IND017": ("warning", f"{A11Y}#a-control-or-link-with-no-name",
               "HTML form control, button or link with no accessible name"),
    "IND018": ("warning", f"{A11Y}#a-page-with-no-language", "HTML page with no lang attribute"),
    "IND019": ("warning", f"{A11Y}#a-viewport-that-blocks-zoom", "HTML viewport blocks zoom"),
    "IND020": ("warning", f"{A11Y}#a-click-handler-the-keyboard-cannot-reach",
               "HTML onclick on an element the keyboard cannot reach"),
}

XML_FILES = ("Actions.xml", "MenuItems.xml", "Devices.xml", "Events.xml", "PluginConfig.xml")
HTML_SUFFIXES = {".html", ".htm"}

# Built-in state ids of native device types, from
# reference/canonical/scripting/reference/device-subclasses/*.md ("Device States"
# tables) plus the sensor / energy / battery states named in base-class.md and
# gotchas.md. A trailing ".suffix" (speedIndex.ui, status.online) is stripped first.
BUILTIN_STATES = {
    "onOffState", "brightnessLevel", "sensorValue", "batteryLevel",
    "redLevel", "greenLevel", "blueLevel", "whiteLevel", "whiteLevel2", "whiteTemperature",
    "speedIndex", "speedLevel", "activeZone",
    "curEnergyLevel", "accumEnergyTotal", "accumEnergyTimeDelta",
    "hvacCoolerIsOn", "hvacDehumidifierIsOn", "hvacFanIsOn", "hvacFanMode",
    "hvacFanIsAlwaysOn", "hvacFanIsAuto", "hvacHeaterIsOn", "hvacHumidifierIsOn",
    "hvacOperationMode", "hvacOperationModeIsAuto", "hvacOperationModeIsCool",
    "hvacOperationModeIsHeat", "hvacOperationModeIsOff", "hvacOperationModeIsProgramAuto",
    "hvacOperationModeIsProgramCool", "hvacOperationModeIsProgramHeat",
    "setpointCool", "setpointHeat",
    "humidityInputsAll", "temperatureInputsAll", "analogInputsAll",
    "binaryInputsAll", "binaryOutputsAll", "sensorInputsAll",
}
BUILTIN_STATE_PATTERNS = re.compile(
    r"^(humidityInput|temperatureInput|analogInput|binaryInput|binaryOutput|sensorInput|zone)\d+$"
)

SUPPRESS_RE = re.compile(r"indigo-lint:\s*ignore\[([^\]]*)\]")
DICT_ONLY_METHODS = {"pop", "popitem", "setdefault", "copy"}
INDIGO_DICT_NAMES = {"valuesDict", "pluginPrefs", "pluginProps", "ownerProps", "globalProps"}


# --------------------------------------------------------------------------- model

@dataclass
class Finding:
    rule: str
    severity: str
    file: str
    line: int
    message: str
    doc: str

    def as_dict(self) -> dict:
        return {"rule": self.rule, "severity": self.severity, "file": self.file,
                "line": self.line, "message": self.message, "doc": self.doc}

    def as_text(self) -> str:
        return f"{self.file}:{self.line}: {self.rule} {self.severity} {self.message} ({self.doc})"


@dataclass
class Module:
    path: Path
    text: str
    tree: ast.AST | None  # None when the file could not be parsed


@dataclass
class BundleContext:
    bundle: Path
    server_dir: Path
    findings: list = field(default_factory=list)
    skipped: list = field(default_factory=list)
    modules: list = field(default_factory=list)  # list[Module]
    xml: dict = field(default_factory=dict)  # file name -> (Path, root element or None)
    html: list = field(default_factory=list)  # list[(Path, text)] of HTML files outside Contents/Packages
    base_ref: str | None = None

    def add(self, rule: str, path: Path | str, line: int, message: str, severity: str | None = None) -> None:
        sev = severity or RULES[rule][0]
        self.findings.append(Finding(rule, sev, str(path), max(int(line or 1), 1), message, RULES[rule][1]))

    def skip(self, text: str) -> None:
        if text not in self.skipped:
            self.skipped.append(text)

    def parse_failures(self) -> list:
        return [m for m in self.modules if m.tree is None]


# --------------------------------------------------------------------------- helpers

def dotted(node: ast.AST) -> str | None:
    """'a.b.c' for a Name/Attribute chain, else None."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
        return ".".join(reversed(parts))
    return None


def is_super_call(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "super"


def walk_scoped(tree: ast.AST):
    """Yield (node, enclosing_function_stack) for every node, iteratively."""
    stack = [(tree, ())]
    while stack:
        node, funcs = stack.pop()
        yield node, funcs
        inner = funcs + (node,) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)) else funcs
        for child in ast.iter_child_nodes(node):
            stack.append((child, inner))


def blank_xml_comments(text: str) -> str:
    """Replace <!-- ... --> with spaces, keeping newlines, so offsets and line numbers stay valid."""
    return re.sub(r"<!--.*?-->", lambda m: re.sub(r"[^\n]", " ", m.group()), text, flags=re.S)


def find_line(text: str, pattern: str, nth: int = 0) -> int:
    """1-based line of the nth regex match in text (XML comments ignored); 1 when there is none."""
    text = blank_xml_comments(text)
    for i, m in enumerate(re.finditer(pattern, text)):
        if i == nth:
            return text.count("\n", 0, m.start()) + 1
    return 1


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def find_plugin_class(ctx: BundleContext):
    """(Module, ClassDef) for `class Plugin` in plugin.py, or (module or None, None)."""
    for mod in ctx.modules:
        if mod.path.parent == ctx.server_dir and mod.path.name == "plugin.py":
            if mod.tree is None:
                return mod, None
            for node in mod.tree.body:
                if isinstance(node, ast.ClassDef) and node.name == "Plugin":
                    return mod, node
            return mod, None
    return None, None


def require_plugin_class(ctx: BundleContext, rule: str):
    """(Module, ClassDef) or None; records a skip saying why the rule could not run."""
    mod, cls = find_plugin_class(ctx)
    if cls is None:
        if mod is not None and mod.tree is None:
            ctx.skip(f"{rule} (plugin.py could not be parsed)")
        else:
            ctx.skip(f"{rule} (no `class Plugin` found in plugin.py)")
        return None
    return mod, cls


# --------------------------------------------------------------------------- Python rules

def rule_ind001_file_name(ctx: BundleContext, mod: Module) -> None:
    is_plugin_py = mod.path == ctx.server_dir / "plugin.py"
    for node in ast.walk(mod.tree):
        if isinstance(node, ast.Name) and node.id == "__file__":
            if is_plugin_py:
                ctx.add("IND001", mod.path, node.lineno,
                        "`__file__` is not defined under Indigo; build paths from self.pluginFolderPath")
            else:
                ctx.add("IND001", mod.path, node.lineno,
                        "`__file__` is missing under Indigo, but that has been measured for plugin code "
                        "(plugin.py), not for imported modules; check it on a server, or build paths "
                        "from self.pluginFolderPath", severity="warning")


def _time_aliases(tree: ast.AST):
    """Names bound to the time module, and names bound to time.sleep."""
    modules, sleeps = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if a.name == "time":
                    modules.add(a.asname or "time")
        elif isinstance(node, ast.ImportFrom) and node.module == "time" and node.level == 0:
            for a in node.names:
                if a.name == "sleep":
                    sleeps.add(a.asname or "sleep")
    return modules, sleeps


def _local_bindings(func: ast.AST) -> set:
    """Names bound inside func by parameters or assignment-like statements (not by imports)."""
    names = set()
    args = getattr(func, "args", None)
    if args is not None:
        for a in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg]:
            if a is not None:
                names.add(a.arg)
    for node in ast.walk(func):
        if isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            names.add(node.id)
    return names


def rule_ind002_time_sleep(ctx: BundleContext, mod: Module) -> None:
    modules, sleeps = _time_aliases(mod.tree)
    if not modules and not sleeps:
        return
    for node, funcs in walk_scoped(mod.tree):
        if not isinstance(node, ast.Call) or not funcs or \
                getattr(funcs[-1], "name", None) != "runConcurrentThread":
            continue  # only the innermost enclosing function counts (not a nested def or lambda)
        fn = node.func
        shadowed = _local_bindings(funcs[-1])  # a name rebound in this function is not the import
        hit = (isinstance(fn, ast.Attribute) and fn.attr == "sleep"
               and isinstance(fn.value, ast.Name) and fn.value.id in modules
               and fn.value.id not in shadowed)
        hit = hit or (isinstance(fn, ast.Name) and fn.id in sleeps and fn.id not in shadowed)
        if hit:
            ctx.add("IND002", mod.path, node.lineno,
                    "time.sleep() in runConcurrentThread cannot be interrupted; use self.sleep()")


def rule_ind003_positional_args(ctx: BundleContext, mod: Module) -> None:
    for node in ast.walk(mod.tree):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "updateStateOnServer"
                and len(node.args) > 2
                and not any(isinstance(a, ast.Starred) for a in node.args)):
            ctx.add("IND003", mod.path, node.lineno,
                    "updateStateOnServer called with more than 2 positional arguments; the third is "
                    "decimalPlaces, pass everything after value by keyword")


def _value_kind(value: ast.AST | None) -> str:
    """Classify an assigned value: 'indigo' (indigo.Dict), 'plain' (dict) or 'other'."""
    if isinstance(value, ast.Call):
        name = dotted(value.func)
        if name == "indigo.Dict":
            return "indigo"
        if name == "dict":
            return "plain"
    if isinstance(value, (ast.Dict, ast.DictComp)):
        return "plain"
    return "other"


def rule_ind004_dict_methods(ctx: BundleContext, mod: Module) -> None:
    assigns: dict = {}  # scope node (or None for module) -> [(line, name, kind)]
    calls = []
    for node, funcs in walk_scoped(mod.tree):
        scope = funcs[-1] if funcs else None
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if isinstance(t, ast.Name):
                    assigns.setdefault(scope, []).append((node.lineno, t.id, _value_kind(node.value)))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            assigns.setdefault(scope, []).append((node.lineno, node.target.id, _value_kind(node.value)))
        elif (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
              and node.func.attr in DICT_ONLY_METHODS):
            calls.append((node, funcs))

    def latest_kind(name: str, line: int, funcs: tuple):
        for scope in [*reversed(funcs), None]:
            earlier = [(ln, k) for ln, n, k in assigns.get(scope, []) if n == name and ln < line]
            if earlier:
                return max(earlier)[1]
        return None

    for node, funcs in calls:
        recv = node.func.value
        label = None
        if isinstance(recv, ast.Name):
            kind = latest_kind(recv.id, node.lineno, funcs)
            if kind == "indigo" or (recv.id in INDIGO_DICT_NAMES and kind in (None, "other")):
                label = recv.id
        elif isinstance(recv, ast.Attribute):
            if recv.attr == "pluginProps":
                label = dotted(recv) or "pluginProps"
            elif recv.attr == "pluginPrefs" and isinstance(recv.value, ast.Name) and recv.value.id == "self":
                label = "self.pluginPrefs"
        if label:
            ctx.add("IND004", mod.path, node.lineno,
                    f"`{label}.{node.func.attr}()` is very likely on an indigo.Dict, which has no "
                    f"{node.func.attr}(); use `if key in d: del d[key]` or copy with indigo.Dict(d)")


def rule_ind008_super_calls(ctx: BundleContext) -> None:
    found = require_plugin_class(ctx, "IND008")
    if found is None:
        return
    mod, cls = found
    base_methods, bases_complete = ClassResolver(ctx.modules).base_methods(mod, cls)
    if ctx.parse_failures():
        bases_complete = False
    base_names = {dotted(b) for b in cls.bases} - {None}
    methods = {n.name: n for n in cls.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}

    def is_base_expr(expr: ast.AST) -> bool:
        name = dotted(expr)
        return is_super_call(expr) or (name is not None and (
            name in base_names or name.endswith("PluginBase")))

    def calls_in(fn):
        return [c for c in ast.walk(fn) if isinstance(c, ast.Call) and isinstance(c.func, ast.Attribute)]

    for name in ("startup", "shutdown"):
        if name in methods:
            for c in calls_in(methods[name]):
                if c.func.attr in ("startup", "shutdown") and is_base_expr(c.func.value):
                    recv = dotted(c.func.value) or ""
                    explicit_pluginbase = recv.endswith("PluginBase")  # never has startup/shutdown
                    if not explicit_pluginbase and (c.func.attr in base_methods or not bases_complete):
                        continue  # an in-bundle base defines it, or a base is unresolvable
                    ctx.add("IND008", mod.path, c.lineno,
                            f"do not call the base {c.func.attr}() from Plugin.{name}(); "
                            "the base class has no such method")
    init = methods.get("__init__")
    if init is not None and not any(c.func.attr == "__init__" and is_base_expr(c.func.value)
                                    for c in calls_in(init)):
        ctx.add("IND008", mod.path, init.lineno,
                "Plugin.__init__ never calls super().__init__(); it is required", severity="warning")
    # method -> alternative calls the lifecycle doc accepts in place of super()
    alternatives = {"deviceCreated": {"deviceStartComm"}, "deviceDeleted": {"deviceStopComm"},
                    "deviceUpdated": set()}
    for name, alt in alternatives.items():
        if name not in methods:
            continue
        calls = calls_in(methods[name])
        ok = any(c.func.attr == name and is_base_expr(c.func.value) for c in calls)
        ok = ok or any(c.func.attr in alt for c in calls)
        if not ok:
            ctx.add("IND008", mod.path, methods[name].lineno,
                    f"Plugin.{name} never calls the base implementation; "
                    "without it the device's default start/stop handling is lost", severity="warning")


VALIDATE_RE = re.compile(r"^validate\w*ConfigUi$")
ALERT_KEY = "showAlertText"
READ_ONLY_CALLS = {"len", "bool", "str", "repr", "list", "sorted", "any", "indigo.server.log"}
LOGGER_CALL_RE = re.compile(r"(?:^|\.)logger\.(?:debug|info|warning|warn|error|exception|critical|log)$")


def _visible_dict(node: ast.AST) -> bool:
    """A dict whose every key can be read in the source: a literal with constant keys, or an empty call."""
    if isinstance(node, ast.Dict):
        return all(isinstance(k, ast.Constant) for k in node.keys)  # a ** unpack has key None
    return (isinstance(node, ast.Call) and dotted(node.func) in ("indigo.Dict", "dict")
            and not node.args and not node.keywords)


def _is_read_only_call(call: ast.Call) -> bool:
    name = dotted(call.func) or ""
    return name in READ_ONLY_CALLS or bool(LOGGER_CALL_RE.search(name))


def _is_literal(node: ast.AST) -> bool:
    try:
        ast.literal_eval(node)
    except (ValueError, TypeError, SyntaxError):
        return False
    return True


def _literal_loop_names(func: ast.AST, parents: dict) -> set:
    """Names bound only by `for x in <literal>`: their values, like any constant, are visible in func.

    The literal may be in the loop, or in a name that is assigned once and then only looped over.
    """
    stores: dict = {}  # name -> nodes that bind it
    loads: dict = {}  # name -> nodes that read it
    for node in ast.walk(func):
        if isinstance(node, ast.arg):
            stores.setdefault(node.arg, []).append(node)
        elif isinstance(node, ast.Name):
            uses = loads if isinstance(node.ctx, ast.Load) else stores
            uses.setdefault(node.id, []).append(node)

    def literal_name(name: str) -> bool:
        bound = stores.get(name, [])
        parent = parents.get(bound[0]) if len(bound) == 1 else None
        assigned = isinstance(parent, ast.AnnAssign) or (isinstance(parent, ast.Assign) and parent.targets == bound)
        if not assigned or parent.value is None or not _is_literal(parent.value):
            return False
        # Any other use (names.append(x), an alias) might add a value that is not in the literal.
        return all(isinstance(parents[n], ast.For) and parents[n].iter is n for n in loads.get(name, []))

    visible = set()  # ids of the target nodes of loops over a literal
    for node in ast.walk(func):
        if isinstance(node, ast.For) and (_is_literal(node.iter) or (isinstance(node.iter, ast.Name)
                                                                     and literal_name(node.iter.id))):
            visible.update(id(n) for n in ast.walk(node.target))
    return {name for name, bound in stores.items() if all(id(n) in visible for n in bound)}


def _cannot_add_unseen_key(name: ast.Name, parents: dict, loop_names: set) -> bool:
    """True when this use of the dict only reads it, or sets a key that can be read in the source."""
    node, parent = name, parents.get(name)
    while isinstance(parent, ast.BoolOp):
        node, parent = parent, parents.get(parent)
    if isinstance(parent, ast.Subscript):
        key = parent.slice
        return parent.value is node and (isinstance(key, ast.Constant)
                                         or (isinstance(key, ast.Name) and key.id in loop_names))
    if isinstance(parent, ast.Call):
        return node in parent.args and _is_read_only_call(parent)
    if isinstance(parent, (ast.If, ast.While, ast.IfExp)):
        return parent.test is node
    if isinstance(parent, ast.UnaryOp):
        return isinstance(parent.op, ast.Not)
    if isinstance(parent, ast.For):
        return parent.iter is node
    if isinstance(parent, ast.Tuple):
        return isinstance(parents.get(parent), ast.Return)
    return isinstance(parent, (ast.Compare, ast.FormattedValue, ast.Return))


def _built_here(func: ast.AST, value: ast.AST) -> bool:
    """True when every key of the returned errors dict is visible in func. One that comes from a
    helper, or is handed to one, might carry showAlertText, so it is not judged."""
    if not isinstance(value, ast.Name):
        return _visible_dict(value)
    parents = {child: node for node in ast.walk(func) for child in ast.iter_child_nodes(node)}
    loop_names = _literal_loop_names(func, parents)
    sources = []
    for node in ast.walk(func):
        if not (isinstance(node, ast.Name) and node.id == value.id):
            continue
        parent = parents.get(node)
        if isinstance(node.ctx, ast.Load):
            if not _cannot_add_unseen_key(node, parents, loop_names):
                return False
        elif isinstance(parent, ast.AnnAssign) or (isinstance(parent, ast.Assign) and parent.targets == [node]):
            if parent.value is not None:
                sources.append(parent.value)
        else:
            return False  # unpacked, augmented or otherwise rebound: cannot tell
    return bool(sources) and all(_visible_dict(source) for source in sources)


def rule_ind015_validation_alert(ctx: BundleContext, mod: Module) -> None:
    """A validate*ConfigUi method that returns an errors dict and never sets showAlertText.

    Without it the only signals are a red field and a tooltip on hover (validation.md): colour,
    plus text that a keyboard or VoiceOver user may never reach. A method whose errors dict may hold
    keys the lint cannot see is recorded as a skip, unless another return in it is flagged.
    """
    for func in ast.walk(mod.tree):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)) or not VALIDATE_RE.match(func.name):
            continue
        if any(isinstance(n, ast.Constant) and n.value == ALERT_KEY for n in ast.walk(func)):
            continue
        unseen = False
        for ret in ast.walk(func):
            if not (isinstance(ret, ast.Return) and isinstance(ret.value, ast.Tuple) and len(ret.value.elts) == 3):
                continue
            first, third = ret.value.elts[0], ret.value.elts[2]
            if isinstance(first, ast.Constant) and first.value is True:
                continue
            if _built_here(func, third):
                ctx.add("IND015", mod.path, ret.lineno,
                        f"{func.name} returns validation errors without '{ALERT_KEY}'; Indigo then marks the "
                        "field only by turning it red and adding a hover tooltip")
                break
            unseen = unseen or not isinstance(third, ast.Constant)  # None holds no errors
        else:
            if unseen:
                ctx.skip(f"IND015 for {func.name} in {mod.path.name} line {func.lineno} "
                         "(errors dict may get keys the lint cannot see)")


MODULE_RULES = [rule_ind001_file_name, rule_ind002_time_sleep, rule_ind003_positional_args,
                rule_ind004_dict_methods, rule_ind015_validation_alert]


# --------------------------------------------------------------------------- XML + resolution rules

def _xml_callbacks(root: ET.Element):
    """Yield (kind, name) for every place XML names a Python callback.

    - <CallbackMethod>name</CallbackMethod> in Actions.xml, MenuItems.xml (xml/actions.md,
      xml/menuitems.md) and in ConfigUI fields: button, checkbox, popup menu, colorPicker, label
      (xml/configui/button.md, checkbox.md, popup-menu.md, color-picker.md, label.md)
    - <List class="self" method="name"/> dynamic lists (xml/configui/dynamic-lists.md,
      xml/menuitems.md)
    """
    for el in root.iter():
        if el.tag == "CallbackMethod" and (el.text or "").strip():
            yield "CallbackMethod", el.text.strip()
        elif el.tag == "List" and el.get("class") == "self" and (el.get("method") or "").strip():
            yield "List", el.get("method").strip()


def _callback_pattern(kind: str, name: str) -> str:
    n = re.escape(name)
    if kind == "CallbackMethod":
        return rf"<CallbackMethod>\s*{n}\s*</CallbackMethod>"
    return rf"""method\s*=\s*["']{n}["']"""


def _class_body_nodes(cls: ast.ClassDef):
    """Statements directly in the class body, including those nested in if/try/with/for/while."""
    stack = list(cls.body)
    while stack:
        node = stack.pop()
        yield node
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        for fld in ("body", "orelse", "finalbody", "handlers"):
            children = getattr(node, fld, None)
            if isinstance(children, list):
                stack.extend(c for c in children if isinstance(c, (ast.stmt, ast.ExceptHandler)))


def _class_own_names(cls: ast.ClassDef) -> set:
    names = set()
    for node in _class_body_nodes(cls):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    # self.x = ... inside methods: a callback may be bound on the instance
    for node in ast.walk(cls):
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store) \
                and isinstance(node.value, ast.Name) and node.value.id == "self":
            names.add(node.attr)
    return names


class ClassResolver:
    """Collects the method names of a class, following bases defined inside the bundle."""

    def __init__(self, modules: list):
        self.by_stem = {}
        for m in modules:
            stem = m.path.parent.name if m.path.name == "__init__.py" else m.path.stem
            self.by_stem.setdefault(stem, m)

    @staticmethod
    def _imports(mod: Module) -> dict:
        """local name -> (module dotted path, original name or None for `import x`)."""
        out = {}
        for node in ast.walk(mod.tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                for a in node.names:
                    out[a.asname or a.name] = (node.module, a.name)
            elif isinstance(node, ast.Import):
                for a in node.names:
                    out[a.asname or a.name.split(".")[0]] = (a.name, None)
        return out

    @staticmethod
    def _top_classes(mod: Module) -> dict:
        return {n.name: n for n in mod.tree.body if isinstance(n, ast.ClassDef)}

    def methods(self, mod: Module, cls: ast.ClassDef, seen=None):
        """Return (names, complete). complete=False when a base is unresolved or __getattr__ exists."""
        seen = seen if seen is not None else set()
        key = (str(mod.path), cls.name)
        if key in seen:
            return set(), True
        seen.add(key)
        names = _class_own_names(cls)
        complete = "__getattr__" not in names
        for base in cls.bases:
            b_names, b_complete = self._base(mod, base, seen)
            names |= b_names
            complete = complete and b_complete
        return names, complete

    def base_methods(self, mod: Module, cls: ast.ClassDef):
        """(method names, complete) for the bases of cls only, not cls itself."""
        names, complete = set(), True
        seen = {(str(mod.path), cls.name)}
        for base in cls.bases:
            b_names, b_complete = self._base(mod, base, seen)
            names |= b_names
            complete = complete and b_complete
        return names, complete

    def _base(self, mod: Module, base: ast.AST, seen: set):
        name = dotted(base)
        if name is None:
            return set(), False
        if name in ("object", "indigo.PluginBase"):
            return set(), True
        imports = self._imports(mod)
        classes = self._top_classes(mod)
        if "." not in name:
            if name in classes:
                return self.methods(mod, classes[name], seen)
            if name in imports:
                module_path, original = imports[name]
                if module_path == "indigo" and original == "PluginBase":
                    return set(), True
                return self._lookup(module_path.split(".")[-1], original or name, seen)
            return set(), False
        parts = name.split(".")
        if parts[0] == "indigo":
            return set(), False
        stem = parts[-2]
        if parts[0] in imports and len(parts) == 2:
            module_path, original = imports[parts[0]]
            # `import helpers as h` -> helpers;  `from pkg import mod` -> mod
            stem = original or module_path.split(".")[-1]
        return self._lookup(stem, parts[-1], seen)

    def _lookup(self, stem: str, class_name: str, seen: set):
        target = self.by_stem.get(stem)
        if target is None or target.tree is None:
            return set(), False
        cls = self._top_classes(target).get(class_name)
        if cls is None:
            return set(), False
        return self.methods(target, cls, seen)


def rule_ind005_xml_callbacks(ctx: BundleContext) -> None:
    found = require_plugin_class(ctx, "IND005")
    if found is None:
        return
    mod, cls = found
    names, complete = ClassResolver(ctx.modules).methods(mod, cls)
    if ctx.parse_failures():
        complete = False  # a base or mixin may live in a file we could not read
    for file_name, (path, root) in ctx.xml.items():
        if root is None:
            ctx.skip(f"IND005 ({file_name} could not be parsed)")
            continue
        text = read_text(path)
        seen_count: dict = {}
        for kind, cb in _xml_callbacks(root):
            nth = seen_count.get((kind, cb), 0)
            seen_count[(kind, cb)] = nth + 1
            if cb in names:
                continue
            line = find_line(text, _callback_pattern(kind, cb), nth)
            if complete:
                msg = f"callback `{cb}` is not a method of the Plugin class (or its bases in this bundle)"
                ctx.add("IND005", path, line, msg)
            else:
                msg = (f"callback `{cb}` was not found on Plugin, but a base class could not be "
                       "resolved inside the bundle (or Plugin defines __getattr__), so it may exist")
                ctx.add("IND005", path, line, msg, severity="warning")


def _declared_states(root: ET.Element) -> set:
    return {el.get("id") for el in root.iter("State") if el.get("id")}


def _state_writes(mod: Module):
    """Yield (line, key) for string-literal state keys written in this module."""
    for node in ast.walk(mod.tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        attr = node.func.attr
        if attr == "updateStateOnServer":
            key = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "key"), None)
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                yield node.lineno, key.value
        elif attr == "updateStatesOnServer" and node.args and isinstance(node.args[0], ast.List):
            for item in node.args[0].elts:
                if isinstance(item, ast.Dict):
                    for k, v in zip(item.keys, item.values):
                        if (isinstance(k, ast.Constant) and k.value == "key"
                                and isinstance(v, ast.Constant) and isinstance(v.value, str)):
                            yield v.lineno, v.value


def _is_builtin_state(key: str) -> bool:
    base = key.split(".")[0]
    return base in BUILTIN_STATES or bool(BUILTIN_STATE_PATTERNS.match(base))


def rule_ind006_undeclared_states(ctx: BundleContext) -> None:
    parsed = [m for m in ctx.modules if m.tree is not None]
    if ctx.parse_failures():
        ctx.skip("IND006 (a Python file could not be parsed)")
        return
    for m in parsed:
        for node in ast.walk(m.tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == "getDeviceStateList":
                ctx.skip("IND006 (getDeviceStateList defines states dynamically)")
                return
    entry = ctx.xml.get("Devices.xml")
    declared = set()
    if entry is not None:
        if entry[1] is None:
            ctx.skip("IND006 (Devices.xml could not be parsed)")
            return
        declared = _declared_states(entry[1])
    declared_bases = {s.split(".")[0] for s in declared}
    for m in parsed:
        for line, key in _state_writes(m):
            if key.split(".")[0] in declared_bases or _is_builtin_state(key):
                continue
            ctx.add("IND006", m.path, line,
                    f"state key '{key}' is written but is not a <State id> in Devices.xml and not a "
                    "built-in state of a native device type")


def _calls_named(ctx: BundleContext, name: str) -> bool:
    """True when a parsed module really calls `<x>.name(...)` or `name(...)`."""
    for m in ctx.modules:
        for node in ast.walk(m.tree):
            if isinstance(node, ast.Call):
                fn = node.func
                if (isinstance(fn, ast.Attribute) and fn.attr == name) or \
                        (isinstance(fn, ast.Name) and fn.id == name):
                    return True
    return False


def _device_states(root: ET.Element) -> dict:
    """Device id -> set of <State id> declared under it."""
    return {d.get("id"): {st.get("id") for st in d.iter("State") if st.get("id")}
            for d in root.iter("Device") if d.get("id")}


def rule_ind007_state_refresh(ctx: BundleContext) -> None:
    """Needs --base: a state added to a device type that already existed at the ref."""
    if ctx.base_ref is None:
        ctx.skip("IND007 (needs --base)")
        return
    entry = ctx.xml.get("Devices.xml")
    if entry is None:
        return
    path, root = entry
    if root is None:
        ctx.skip("IND007 (Devices.xml could not be parsed)")
        return
    git, reason = git_base_info(ctx)
    if git is None:
        ctx.skip(f"IND007 ({reason})")  # IND010 already warned about the shared git problem
        return
    def skipped(reason: str) -> None:
        ctx.add("IND007", path, 1, f"check skipped: {reason}", severity="warning")
        ctx.skip(f"IND007 ({reason})")

    try:
        shown = git_show_at_base(ctx, git, "Contents/Server Plugin/Devices.xml")
    except GitError as exc:
        return skipped(str(exc))
    if shown is None:
        return  # no Devices.xml at the base: new bundle or first device definition
    try:
        old_root = ET.fromstring(shown)
    except ET.ParseError:
        return skipped(f"Devices.xml at {ctx.base_ref} could not be parsed")
    old, new = _device_states(old_root), _device_states(root)
    candidates = [(d, sorted(st - old[d])) for d, st in new.items() if d in old and st - old[d]]
    if not candidates:
        return  # brand-new device types or no new states: nothing to refresh
    if ctx.parse_failures():
        ctx.skip("IND007 (a Python file could not be parsed)")
        return
    if _calls_named(ctx, "stateListOrDisplayStateIdChanged"):
        return
    text = read_text(path)
    for dev_id, added in candidates:
        if added:
            line = find_line(text, rf"""<Device\b[^>]*\bid\s*=\s*["']{re.escape(dev_id)}["']""")
            ctx.add("IND007", path, line,
                    f"device type '{dev_id}' gained state(s) {', '.join(added)} since {ctx.base_ref} but no "
                    "code calls stateListOrDisplayStateIdChanged(); existing devices will not get them")


def rule_ind009_menuitem_id(ctx: BundleContext) -> None:
    entry = ctx.xml.get("MenuItems.xml")
    if entry is None:
        return
    path, root = entry
    if root is None:
        ctx.skip("IND009 (MenuItems.xml could not be parsed)")
        return
    items = list(root.iter("MenuItem"))
    text = read_text(path)
    for index, el in enumerate(items):
        if not (el.get("id") or "").strip():
            ctx.add("IND009", path, find_line(text, r"<MenuItem\b", index),
                    "<MenuItem> has no id attribute (a separator needs one too); "
                    "Indigo refuses to start the plugin")


def rule_ind011_pip_markers(ctx: BundleContext) -> None:
    for path in sorted(iter_files(ctx.bundle, ctx)):
        if ".git" not in path.parts and any(
                fnmatch.fnmatch(path.name, p) for p in ("*pip-install-log-success.txt",
                                                        "*pip-install-log-error.txt")):
            ctx.add("IND011", path, 1,
                    "pip marker file inside the bundle; a shipped success marker stops the "
                    "requirements install from ever running. Delete it")


# --------------------------------------------------------------------------- accessibility

WORD_RE = re.compile(r"\w")
INPUT_FIELD_TYPES = {"textfield", "menu", "list", "checkbox", "colorpicker"}
# Not Name or Option: those hold names of things, such as the "Red button" of a TV remote.
XML_TEXT_TAGS = {"Label", "Description", "Title"}
_COLOURS = r"(?:red|green|orange|yellow|blue|purple|pink|grey|gray|amber)"
_COLOUR_NOUNS = (r"(?:fields?|items?|entries|rows?|text|dots?|icons?|indicators?|circles?|boxes|buttons?|"
                 r"cells?|lines?|bars?|labels?|squares?|markers?|badges?|backgrounds?|borders?)")
COLOUR_TEXT_RE = re.compile(
    rf"\b(?:(?:shown|marked|highlighted|displayed|coloured|colored|written|appears?|printed|outlined)\s+in\s+{_COLOURS}"
    rf"|{_COLOUR_NOUNS}\s+in\s+{_COLOURS}"
    rf"|(?:turns?|turned|turning|goes|went|glows?|flashes)\s+{_COLOURS}"
    rf"|{_COLOURS}\s+{_COLOUR_NOUNS}"
    rf"|colou?r[- ]coded)\b", re.I)
TEMPLATE_RE = re.compile(r"\{\{|\{%|<%|\$\{")
# Template syntax that can emit elements, not just text.
TEMPLATE_MARKUP_RE = re.compile(r"\{%-?\s*(?:include|block|call)\b|\{\{[^}]*(?:\(|\|\s*safe\b)|<%")


def colour_phrases(text: str):
    """COLOUR_TEXT_RE matches, except title-cased ones, which are usually names ("Green Button Data")."""
    for m in COLOUR_TEXT_RE.finditer(text):
        words = re.findall(r"[^\W\d_]+", m.group())
        if len(words) > 1 and all(w[0].isupper() for w in words):
            continue
        yield m
VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
INTERACTIVE_TAGS = {"a", "button", "input", "select", "textarea", "summary", "details", "label", "option",
                    "area", "iframe", "video", "audio"}
# Elements whose end tag HTML lets an author leave out: tag -> (start tags that end it, container tags).
# Its own end tag, or the end of a container it is in, ends it too. Inside a nested container
# (a list in a list item) none of these reach it.
_LISTS = {"ul", "ol", "menu"}
_ROW_GROUPS = {"tbody", "thead", "tfoot"}
_P_ENDERS = {"address", "article", "aside", "blockquote", "details", "div", "dl", "fieldset", "figure", "footer",
             "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hr", "main", "nav", "ol", "p", "pre",
             "section", "table", "ul"}
IMPLIED_END = {
    "li": ({"li"}, _LISTS),
    "dt": ({"dt", "dd"}, {"dl"}),
    "dd": ({"dt", "dd"}, {"dl"}),
    "tr": ({"tr"} | _ROW_GROUPS, {"table"}),
    "td": ({"td", "th", "tr"} | _ROW_GROUPS, {"table"}),
    "th": ({"td", "th", "tr"} | _ROW_GROUPS, {"table"}),
    "p": (_P_ENDERS, set()),
}
# End tags that also end an element, beyond its own and its container's.
IMPLIED_BY_END = {
    "tr": _ROW_GROUPS,
    "td": {"tr"} | _ROW_GROUPS,
    "th": {"tr"} | _ROW_GROUPS,
    "p": (_P_ENDERS - {"hr", "p"}) | {"li", "dd", "td", "th", "body"},
}
TEMPLATE_LOGIC_RE = re.compile(r"\{%|<%")


def _child_text(el: ET.Element, tag: str) -> str:
    child = el.find(tag)
    return "".join(child.itertext()).strip() if child is not None else ""


def _phrase_line(text: str, phrase: str, counts: dict) -> int:
    """Line of the next unreported occurrence of phrase in text (1 when it cannot be found)."""
    n = counts.get(phrase, 0)
    counts[phrase] = n + 1
    return find_line(text, re.escape(phrase), n)


def rule_ind012_to_ind014_dialogs(ctx: BundleContext) -> None:
    """ConfigUI: controls with no label (IND012), wordless button titles (IND013), colour-only text (IND014)."""
    for name in XML_FILES:
        entry = ctx.xml.get(name)
        if entry is None:
            continue
        path, root = entry
        if root is None:
            ctx.skip(f"IND012-IND014 for {name} (could not be parsed)")
            continue
        text = read_text(path)
        for index, el in enumerate(root.iter("Field")):
            if (el.get("hidden") or "").strip().lower() in ("true", "yes"):
                continue
            ftype = (el.get("type") or "").strip().lower()
            fid = el.get("id") or "?"
            if ftype in INPUT_FIELD_TYPES and not WORD_RE.search(_child_text(el, "Label")):
                if ftype == "checkbox" and WORD_RE.search(_child_text(el, "Description")):
                    continue
                ctx.add("IND012", path, find_line(text, r"<Field\b", index),
                        f'{ftype} field "{fid}" has no Label text; the control has no visible name, and '
                        "VoiceOver has nothing to announce for it")
            elif ftype == "button" and not WORD_RE.search(_child_text(el, "Title")):
                title = _child_text(el, "Title")
                shown = f'"{title}"' if title else "empty"
                ctx.add("IND013", path, find_line(text, r"<Field\b", index),
                        f'button "{fid}" has a {shown} Title with no words; VoiceOver reads the symbol '
                        "name or nothing")
        counts: dict = {}
        for el in root.iter():
            sources = []
            if el.tag in XML_TEXT_TAGS:
                sources.append("".join(el.itertext()))
            if el.get("tooltip"):
                sources.append(el.get("tooltip"))
            for src in sources:
                for m in colour_phrases(src):
                    ctx.add("IND014", path, _phrase_line(text, m.group(), counts),
                            f'"{m.group()}": the meaning is carried by colour; say it in words too '
                            "(colour-blind users cannot tell, VoiceOver does not announce colour)")


class _A11yHtml(HTMLParser):
    """Collects (rule, line, message) for IND014 and IND016-IND020 in one HTML file."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.found: list = []
        self.label_for: set = set()
        self.unlabelled: list = []  # (id, line, description, unsure) of controls named only by <label for>
        self.label_depth = 0
        self.skip_depth = 0  # inside <script> or <style>
        self.open_named: list = []  # buttons and links whose content is their name
        self.seen_html = False
        self.open_clicks: list = []  # elements with onclick that are not focusable themselves
        self.label_unknown = False  # some <label> has a target that only the template knows
        self.unsure: dict = {}  # rule -> lines where template syntax decides the answer

    def _end_click(self, index: int, implied: bool) -> None:
        entry = self.open_clicks.pop(index)
        if implied and entry["logic"]:
            entry["unsure"] = True  # the tags either side of an {% else %} are alternatives
        self._click_finding(entry)

    def _click_finding(self, entry: dict) -> None:
        if not entry["reachable"]:
            tag = entry["tag"]
            self._add("IND020", entry["line"], f"<{tag} onclick> cannot be reached or used from the keyboard; "
                                               "use a <button>, or add role, tabindex=\"0\" and a key handler",
                      entry["unsure"])

    def _add(self, rule: str, line: int, message: str, unsure: bool = False) -> None:
        """Record a finding; or, when template syntax may supply what looks missing, that it is unsure."""
        if unsure:
            self.unsure.setdefault(rule, []).append(line)
        else:
            self.found.append((rule, line, message))

    def handle_startendtag(self, tag, attrs):
        self._start(tag, attrs, closed=True)

    def handle_starttag(self, tag, attrs):
        self._start(tag, attrs, closed=False)

    def _start(self, tag, attrs, closed):
        line = self.getpos()[0]
        a = {k.lower(): (v or "") for k, v in attrs}
        # Template syntax outside an attribute's value (<img {{ attrs }}>) could add any attribute.
        # Inside a value it only matters to the checks that read that value.
        any_attr = any(re.search(r"[{}%]", k) for k in a)

        def templated(*names):
            return any(TEMPLATE_RE.search(a.get(n, "")) for n in names)

        hidden = a.get("aria-hidden", "").strip().lower() == "true" or "hidden" in a
        named_attr = any(a.get(k, "").strip() for k in ("aria-label", "aria-labelledby", "title"))
        role = a.get("role", "").strip().lower()

        if tag in ("script", "style"):
            if not closed:
                self.skip_depth += 1
            return
        for i in range(len(self.open_clicks) - 1, -1, -1):
            entry = self.open_clicks[i]
            if not entry["nested"] and tag in IMPLIED_END.get(entry["tag"], ((), ()))[0]:
                self._end_click(i, implied=True)
        if tag == "html" and not self.seen_html:
            self.seen_html = True
            if not a.get("lang", "").strip() and not a.get("xml:lang", "").strip():
                self._add("IND018", line, "<html> has no lang attribute; screen readers may read the page "
                                          "with the wrong voice and pronunciation", any_attr)
        if tag == "meta" and a.get("name", "").strip().lower() == "viewport":
            content = a.get("content", "").lower().replace(" ", "")
            m = re.search(r"maximum-scale=([\d.]+)", content)
            blocked = re.search(r"user-scalable=(no|0)\b", content) or (m and _as_float(m.group(1)) < 2)
            logic = re.search(r"\{%|<%", content)  # an {% if %} may choose between values
            if templated("content") and (logic or not blocked):
                self._add("IND019", line, "", unsure=True)
            elif blocked:
                self._add("IND019", line, f'viewport "{a.get("content", "")}" stops users zooming the page; '
                                          "remove user-scalable=no and any maximum-scale below 2")
        if tag == "label":
            if any_attr or templated("for"):
                self.label_unknown = True
            if a.get("for", "").strip():
                self.label_for.add(a["for"].strip())
            if not closed:
                self.label_depth += 1

        is_image = tag in ("img", "area") or (tag == "input" and a.get("type", "").strip().lower() == "image")
        if is_image and "alt" not in a and not (hidden or named_attr or role in ("presentation", "none")):
            self._add("IND016", line, f"<{tag}> has no alt attribute; use alt=\"\" if it is decorative, "
                                      "otherwise describe what it shows",
                      any_attr or templated("aria-hidden", "role"))
        if (tag == "img" and a.get("alt", "").strip()) or named_attr:
            for entry in self.open_named:
                entry["named"] = True
        if any_attr:  # this element may name the button it is in, or be focusable
            for entry in self.open_named + self.open_clicks:
                entry["unsure"] = True

        if tag in ("input", "select", "textarea") and not hidden:
            itype = a.get("type", "text").strip().lower() if tag == "input" else ""
            unsure = any_attr or templated("aria-hidden", "type")
            desc = f'<input type="{itype}">' if tag == "input" else f"<{tag}>"
            if itype in ("hidden", "submit", "reset", "image"):
                pass
            elif itype == "button":
                if not (a.get("value", "").strip() or named_attr):
                    self._add("IND017", line, f"{desc} has no value or aria-label, so it has no name", unsure)
            elif not named_attr and self.label_depth == 0:
                self.unlabelled.append((a.get("id", "").strip(), line, desc, unsure))

        is_link = tag == "a" and "href" in a
        if (tag == "button" or is_link) and not closed and not hidden:
            self.open_named.append({"tag": tag, "line": line, "named": named_attr, "text": [],
                                    "unsure": any_attr or templated("aria-hidden")})

        native = tag in INTERACTIVE_TAGS and not (tag == "a" and "href" not in a)
        if native or "tabindex" in a:
            # A focusable child (a link inside a clickable row) gives keyboard users a way in.
            for entry in self.open_clicks:
                entry["reachable"] = True
        opens = not closed and tag not in VOID_TAGS
        if opens:
            for entry in self.open_clicks:
                entry["nested"] += tag in entry["scope"]
        if "onclick" in a and not native and not (role and "tabindex" in a):
            # scope: tags that, opened inside this one, hide its end tag until they close.
            scope = IMPLIED_END[tag][1] if tag in IMPLIED_END else {tag}
            entry = {"tag": tag, "line": line, "reachable": False, "scope": scope, "nested": 0,
                     "logic": False, "unsure": any_attr}
            if opens:
                self.open_clicks.append(entry)
            else:
                self._click_finding(entry)

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip_depth = max(0, self.skip_depth - 1)
            return
        if tag == "label":
            self.label_depth = max(0, self.label_depth - 1)
        for i in range(len(self.open_clicks) - 1, -1, -1):
            entry = self.open_clicks[i]
            if entry["nested"]:
                entry["nested"] -= tag in entry["scope"]
            elif tag == entry["tag"]:
                self._end_click(i, implied=False)
            elif tag in entry["scope"] or tag in IMPLIED_BY_END.get(entry["tag"], ()):
                self._end_click(i, implied=True)
        for i in range(len(self.open_named) - 1, -1, -1):
            if self.open_named[i]["tag"] == tag:
                entry = self.open_named.pop(i)
                if not entry["named"] and not WORD_RE.search("".join(entry["text"])):
                    kind = "button" if tag == "button" else "link"
                    text = " ".join("".join(entry["text"]).split())
                    what = f'only the symbol(s) "{text}"' if text else "no text"
                    self._add("IND017", entry["line"], f"<{tag}> has {what}, and no alt text or aria-label; "
                                                       f"a screen reader cannot say what the {kind} does",
                              entry["unsure"])
                break

    def handle_data(self, data):
        if self.skip_depth:
            return
        for entry in self.open_named:
            entry["text"].append(data)
        if TEMPLATE_LOGIC_RE.search(data):
            for entry in self.open_clicks:
                entry["logic"] = True
        if TEMPLATE_MARKUP_RE.search(data):
            for entry in self.open_clicks:  # the template may put a link or button in here
                entry["unsure"] = True
        line = self.getpos()[0]
        for m in colour_phrases(data):
            self._add("IND014", line + data.count("\n", 0, m.start()),
                      f'"{m.group()}": the meaning is carried by colour; say it in words too')

    def finish(self) -> list:
        self.close()
        for entry in self.open_clicks:  # never closed
            self._click_finding(entry)
        for cid, line, desc, unsure in self.unlabelled:
            if not (cid and cid in self.label_for):
                self._add("IND017", line, f"{desc} has no <label>, aria-label or title; a placeholder is "
                                          "not a label",
                          unsure or bool(cid and (self.label_unknown or TEMPLATE_RE.search(cid))))
        return self.found


def _as_float(text: str) -> float:
    try:
        return float(text)
    except ValueError:
        return 10.0


def rule_ind014_to_ind020_html(ctx: BundleContext) -> None:
    """HTML pages and templates shipped in the bundle (outside Contents/Packages)."""
    for path, text in ctx.html:
        parser = _A11yHtml()
        try:
            parser.feed(text)
            found = parser.finish()
        except Exception as exc:  # html.parser is lenient; anything else is reported, not raised
            ctx.skip(f"IND014, IND016-IND020 for {path.name} ({exc.__class__.__name__})")
            continue
        for rule, line, message in found:
            ctx.add(rule, path, line, message)
        for rule, lines in sorted(parser.unsure.items()):
            shown = ", ".join(str(n) for n in sorted(set(lines)))
            ctx.skip(f"{rule} for {path.relative_to(ctx.bundle).as_posix()} line {shown} (depends on template syntax)")


# --------------------------------------------------------------------------- IND010 (git)

class GitError(Exception):
    """A git call timed out, could not run, or failed unexpectedly."""


def _git(args: list, cwd: Path, text: bool = True, strict: bool = False):
    """Run git. Timeouts and missing git raise GitError; a non-zero exit does too when strict."""
    try:
        result = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=text, timeout=60)
    except subprocess.TimeoutExpired:
        raise GitError(f"git {args[0]} timed out")
    except (OSError, subprocess.SubprocessError) as exc:
        raise GitError(f"git is unavailable ({exc.__class__.__name__})")
    if strict and result.returncode != 0:
        raise GitError(f"git {args[0]} failed with exit code {result.returncode}")
    return result


def _nul_list(result) -> list:
    return [p for p in result.stdout.split("\0") if p]


def git_show_at_base(ctx: BundleContext, git: dict, rel: str):
    """Bytes of bundle-relative file `rel` at the comparison commit, or None if absent there."""
    path = f"{git['prefix']}{rel}"
    listed = _git(["ls-tree", "--full-tree", "-z", "--name-only", git["base"], "--", path], ctx.bundle, strict=True)
    if not listed.stdout.strip("\0"):
        return None
    return _git(["show", f"{git['base']}:{path}"], ctx.bundle, text=False, strict=True).stdout


def git_base_info(ctx: BundleContext):
    """Shared by IND007 and IND010. Returns (info, None) or (None, reason it cannot run).

    info = {"prefix": bundle path relative to the repo root with trailing slash,
            "base": commit compared against: merge-base of the ref and HEAD, else the ref itself,
            "changed": files under the bundle that differ from it (gitignored files excluded)}
    """
    if hasattr(ctx, "_git_info"):
        return ctx._git_info
    ref = ctx.base_ref
    try:
        if _git(["rev-parse", "--show-toplevel"], ctx.bundle).returncode != 0:
            result = (None, "bundle is not inside a git work tree")
        elif _git(["rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], ctx.bundle).returncode != 0:
            result = (None, f"git ref '{ref}' does not exist")
        else:
            mb = _git(["merge-base", ref, "HEAD"], ctx.bundle)
            found_mb = mb.returncode == 0 and bool(mb.stdout.strip())
            base = mb.stdout.strip() if found_mb else ref
            changed = _nul_list(_git(["diff", "--name-only", "-z", "--relative", base, "--", "."],
                                     ctx.bundle, strict=True))
            changed += _nul_list(_git(["ls-files", "-z", "--others", "--exclude-standard", "--", "."],
                                      ctx.bundle, strict=True))
            prefix = _git(["rev-parse", "--show-prefix"], ctx.bundle, strict=True).stdout.strip()
            result = ({"prefix": prefix, "base": base, "changed": changed, "no_merge_base": not found_mb}, None)
    except GitError as exc:
        result = (None, str(exc))
    ctx._git_info = result
    return result


def rule_ind010_version_bump(ctx: BundleContext) -> None:
    ref = ctx.base_ref
    if ref is None:
        ctx.skip("IND010 (needs --base)")
        return
    plist_path = ctx.bundle / "Contents" / "Info.plist"

    def skipped(reason: str) -> None:
        ctx.add("IND010", ctx.bundle, 1, f"check skipped: {reason}", severity="warning")
        ctx.skip(f"IND010 ({reason})")

    git, reason = git_base_info(ctx)
    if git is None:
        return skipped(reason)
    if git["no_merge_base"]:
        note = f"no merge-base of '{ref}' and HEAD was found, so the comparison used the tip of '{ref}'"
        ctx.add("IND010", ctx.bundle, 1, note, severity="warning")
        ctx.skip(f"IND010 ({note})")
    changed = git["changed"]
    if not changed:
        return
    if not plist_path.is_file():
        return skipped("Contents/Info.plist not found")
    try:
        current = plistlib.loads(plist_path.read_bytes()).get("PluginVersion")
    except Exception as exc:  # plistlib raises several unrelated types
        return skipped(f"Info.plist unreadable: {exc.__class__.__name__}")
    try:
        old = git_show_at_base(ctx, git, "Contents/Info.plist")
    except GitError as exc:
        return skipped(str(exc))
    if old is None:
        return  # bundle did not exist at the base: new plugin, nothing to bump
    try:
        previous = plistlib.loads(old).get("PluginVersion")
    except Exception as exc:
        return skipped(f"Info.plist at {ref} unreadable: {exc.__class__.__name__}")
    if current is None or previous is None:
        return skipped("PluginVersion missing from Info.plist")
    if current == previous:
        line = find_line(read_text(plist_path), r"<key>PluginVersion</key>")
        ctx.add("IND010", plist_path, line,
                f"{len(changed)} file(s) changed since {ref} but PluginVersion is still {current}")


BUNDLE_RULES = [rule_ind005_xml_callbacks, rule_ind006_undeclared_states, rule_ind007_state_refresh,
                rule_ind008_super_calls, rule_ind009_menuitem_id, rule_ind010_version_bump,
                rule_ind011_pip_markers, rule_ind012_to_ind014_dialogs, rule_ind014_to_ind020_html]


# --------------------------------------------------------------------------- driver

def is_bundle_name(path: Path) -> bool:
    return path.suffix.lower() == ".indigoplugin"


def walk_dirs(root: Path, unreadable: list):
    """Yield (dirpath, dirnames, filenames) like os.walk, recording unreadable directories."""
    def onerror(exc):
        unreadable.append(str(getattr(exc, "filename", None) or root))
    yield from os.walk(root, onerror=onerror)


def discover(paths: list):
    """Return (bundles, unmatched paths, unreadable directories)."""
    bundles, unmatched, unreadable = [], [], []
    for raw in paths:
        found = []
        p = Path(raw) if raw else None
        if p is not None and p.is_dir() and is_bundle_name(p):
            found.append(p)
        elif p is not None and p.is_dir():
            for dirpath, dirnames, _files in walk_dirs(p, unreadable):
                dirnames.sort()
                for d in list(dirnames):
                    if is_bundle_name(Path(d)):
                        found.append(Path(dirpath) / d)
                        dirnames.remove(d)  # do not search inside a bundle
        if not found:
            unmatched.append(raw)
        for b in found:
            if b not in bundles:
                bundles.append(b)
    return bundles, unmatched, unreadable


def find_bundles(paths: list) -> list:
    return discover(paths)[0]


def iter_files(root: Path, ctx: BundleContext):
    """All files under root; an unreadable directory is recorded as a skip, not an abort."""
    unreadable: list = []
    files = []
    for dirpath, _dirs, names in walk_dirs(root, unreadable):
        files.extend(Path(dirpath) / n for n in names)
    for d in unreadable:
        ctx.skip(f"unreadable directory {d}")
    return files


def load_bundle(bundle: Path, base_ref: str | None) -> BundleContext:
    ctx = BundleContext(bundle, bundle / "Contents" / "Server Plugin", base_ref=base_ref)
    py_rules = "IND001-IND004, IND008, IND015"
    if ctx.server_dir.is_dir():
        for path in sorted(iter_files(ctx.server_dir, ctx)):
            if path.suffix != ".py" or "__pycache__" in path.parts:
                continue
            try:
                text = read_text(path)
            except OSError as exc:
                ctx.add("IND000", path, 1, f"Python file could not be read: {exc.__class__.__name__}")
                ctx.skip(f"{py_rules} for {path.name}")
                ctx.modules.append(Module(path, "", None))
                continue
            try:
                with warnings.catch_warnings():
                    # The plugin's own SyntaxWarnings are not lint findings.
                    warnings.simplefilter("ignore")
                    tree = ast.parse(text, filename=str(path))
            except (SyntaxError, ValueError, RecursionError, MemoryError) as exc:
                line = getattr(exc, "lineno", None) or 1
                ctx.add("IND000", path, line, f"Python could not be parsed: {exc.__class__.__name__}: "
                        f"{getattr(exc, 'msg', exc)}")
                ctx.skip(f"{py_rules} for {path.name}")
                tree = None
            ctx.modules.append(Module(path, text, tree))
        for name in XML_FILES:
            path = ctx.server_dir / name
            if path.is_file():
                try:
                    root = ET.fromstring(path.read_bytes())
                except ET.ParseError as exc:
                    line = exc.position[0] if getattr(exc, "position", None) else 1
                    ctx.add("IND000", path, line, f"XML could not be parsed: {exc}")
                    root = None
                except (OSError, LookupError, ValueError) as exc:  # unreadable file, unknown encoding
                    ctx.add("IND000", path, 1, f"XML could not be read: {exc.__class__.__name__}: {exc}")
                    root = None
                ctx.xml[name] = (path, root)
    contents = bundle / "Contents"
    if contents.is_dir():
        for path in sorted(iter_files(contents, ctx)):
            rel = path.relative_to(contents).parts
            if path.suffix.lower() not in HTML_SUFFIXES or rel[0] == "Packages" or ".git" in rel:
                continue
            try:
                ctx.html.append((path, read_text(path)))
            except OSError as exc:
                ctx.skip(f"IND014, IND016-IND020 for {path.name} (could not be read: {exc.__class__.__name__})")
    plist = bundle / "Contents" / "Info.plist"
    if plist.is_file():
        try:
            plistlib.loads(plist.read_bytes())
        except Exception as exc:
            ctx.add("IND000", plist, 1, f"Info.plist could not be read: {exc.__class__.__name__}")
            ctx.skip("IND010 (Info.plist unreadable)")
    return ctx


def lint_bundle(bundle: Path, base_ref: str | None = None) -> BundleContext:
    ctx = load_bundle(bundle, base_ref)
    for mod in ctx.modules:
        if mod.tree is not None:
            for rule in MODULE_RULES:
                rule(ctx, mod)
    for rule in BUNDLE_RULES:
        rule(ctx)
    ctx.findings = apply_suppressions(ctx.findings)
    return ctx


def apply_suppressions(findings: list) -> list:
    """Drop findings whose own line carries `indigo-lint: ignore[RULE,...]`."""
    cache: dict = {}
    kept = []
    for f in findings:
        lines = cache.get(f.file)
        if lines is None:
            try:
                lines = read_text(Path(f.file)).splitlines()
            except OSError:
                lines = []
            cache[f.file] = lines
        text = lines[f.line - 1] if 0 < f.line <= len(lines) else ""
        m = SUPPRESS_RE.search(text)
        if m and f.rule in {r.strip() for r in m.group(1).split(",")}:
            continue
        kept.append(f)
    return kept


EPILOG = """\
Rules (ids are stable):
""" + "\n".join(f"  {rid}  [{sev}]  {title}" for rid, (sev, _doc, title) in RULES.items()) + """

Suppress a finding on its own line with a trailing comment naming the rule(s):
    dev.updateStateOnServer("k", 1, 2)  # indigo-lint: ignore[IND003]
    <MenuItem>  <!-- indigo-lint: ignore[IND009] -->
Several rules: ignore[IND003,IND004]. Only the named rules are suppressed.

Exit codes: 0 no errors, 1 any error (or any warning with --strict), 2 usage or
internal problem, including any path argument that yields no bundle (the other
paths are still linted and reported first).

IND001 is an error in plugin.py and a warning in other Server Plugin modules: the
missing __file__ has been measured for plugin code, not for imported modules.
IND007 and IND010 compare against the merge-base of --base and HEAD. If no merge-base
exists they compare with the tip of --base and IND010 warns about it.
Without --base both are reported as skipped ("needs --base").
"""


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="lint_plugin.py", formatter_class=argparse.RawDescriptionHelpFormatter,
        description="Lint Indigo plugin bundles without importing or running them.", epilog=EPILOG)
    p.add_argument("paths", nargs="+", metavar="path",
                   help=".indigoPlugin bundle, or a directory searched recursively for bundles")
    p.add_argument("--json", action="store_true",
                   help='print one JSON object: {"findings": [{rule, severity, file, line, message, doc}], '
                        '"skipped": [...], "summary": {"errors", "warnings", "bundles"}}')
    p.add_argument("--strict", action="store_true", help="exit 1 on warnings too")
    p.add_argument("--base", metavar="git-ref",
                   help="git ref to compare with; IND007 and IND010 need --base and do not run without it")
    return p


def main(argv: list | None = None) -> int:
    args = build_parser().parse_args(argv)
    bundles, unmatched, unreadable = discover(args.paths)
    if not bundles:
        shown = ", ".join(repr(p) for p in unmatched)
        print(f"error: no .indigoPlugin bundle found for: {shown}", file=sys.stderr)
        return 2
    findings = []
    skipped = [f"unreadable directory {d} (not searched for bundles)" for d in unreadable]
    for bundle in bundles:
        ctx = lint_bundle(bundle, args.base)
        findings.extend(ctx.findings)
        skipped.extend(f"{bundle.name}: {s}" for s in ctx.skipped)
    findings.sort(key=lambda f: (f.file, f.line, f.rule))
    errors = sum(f.severity == "error" for f in findings)
    warns = sum(f.severity == "warning" for f in findings)
    summary = f"{errors} error(s), {warns} warning(s) in {len(bundles)} bundle(s)"
    if skipped:
        groups: dict = {}
        for item in skipped:
            head, sep, rest = item.partition(": ")
            key = rest if sep and head.lower().endswith(".indigoplugin") else item
            groups.setdefault(key, []).append(item)
        summary += "; checks skipped: " + "; ".join(
            items[0] if len(items) == 1 else f"{k} in {len(items)} bundles" for k, items in groups.items())
    if args.json:
        print(json.dumps({"findings": [f.as_dict() for f in findings], "skipped": skipped,
                          "summary": {"errors": errors, "warnings": warns, "bundles": len(bundles)}},
                         indent=2))
    else:
        for f in findings:
            print(f.as_text())
        print(summary)
    if unmatched:
        shown = ", ".join(repr(p) for p in unmatched)
        print(f"error: no .indigoPlugin bundle found for: {shown}", file=sys.stderr)
        return 2
    return 1 if errors or (args.strict and warns) else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as exc:  # never a silent or traceback-only failure
        print(f"internal error: {exc.__class__.__name__}: {exc}", file=sys.stderr)
        sys.exit(2)
