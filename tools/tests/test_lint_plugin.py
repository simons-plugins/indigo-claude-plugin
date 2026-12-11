"""Tests for tools/lint_plugin.py. Fixture bundles are built in temp dirs."""
import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "tools"))
import lint_plugin as lp  # noqa: E402

PLUGIN_OK = '''import indigo

class Plugin(indigo.PluginBase):
    def __init__(self, pid, name, ver, prefs, **kwargs):
        super().__init__(pid, name, ver, prefs)

    def startup(self):
        pass

    def shutdown(self):
        pass
'''


def make_bundle(root, plugin_py=PLUGIN_OK, files=None, name="Test.indigoPlugin"):
    """Create a bundle; `files` maps path (relative to 'Server Plugin') to text."""
    bundle = Path(root) / name
    server = bundle / "Contents" / "Server Plugin"
    server.mkdir(parents=True)
    if plugin_py is not None:
        (server / "plugin.py").write_text(plugin_py)
    for rel, text in (files or {}).items():
        target = server / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    return bundle


def lint(bundle, base=None):
    return lp.lint_bundle(Path(bundle), base)


def rules(ctx, severity=None):
    return sorted(f.rule for f in ctx.findings if severity in (None, f.severity))


def run_cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = lp.main(list(argv))
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue(), err.getvalue()


def plugin_with(body, imports="import indigo\n"):
    return imports + "\nclass Plugin(indigo.PluginBase):\n" + body


class RuleTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.addCleanup(self._tmp.cleanup)

    def check(self, bad, good, rule, files_bad=None, files_good=None):
        b = lint(make_bundle(self.tmp, bad, files_bad, name="Bad.indigoPlugin"))
        g = lint(make_bundle(self.tmp, good, files_good, name="Good.indigoPlugin"))
        self.assertIn(rule, rules(b), [f.as_text() for f in b.findings])
        self.assertNotIn(rule, rules(g), [f.as_text() for f in g.findings])
        return b, g

    def test_clean_bundle(self):
        self.assertEqual(lint(make_bundle(self.tmp)).findings, [])

    def test_ind001(self):
        self.check(PLUGIN_OK + "\nPATH = __file__\n", PLUGIN_OK + "\nPATH = 'x'\n", "IND001")

    def test_ind001_ignores_packages(self):
        bundle = make_bundle(self.tmp)
        pkg = bundle / "Contents" / "Packages"
        pkg.mkdir()
        (pkg / "dep.py").write_text("X = __file__\n")
        self.assertEqual(rules(lint(bundle)), [])

    def test_ind002(self):
        bad = plugin_with("    def runConcurrentThread(self):\n        time.sleep(1)\n", "import indigo, time\n")
        good = plugin_with("    def runConcurrentThread(self):\n        self.sleep(1)\n", "import indigo, time\n")
        self.check(bad, good, "IND002")

    def test_ind002_from_import_and_alias(self):
        cases = [
            ("import indigo\nfrom time import sleep\n", "sleep(1)"),
            ("import indigo\nimport time as t\n", "t.sleep(1)"),
            ("import indigo\nfrom time import sleep as s\n", "s(1)"),
        ]
        for i, (imports, call) in enumerate(cases):
            bad = plugin_with(f"    def runConcurrentThread(self):\n        {call}\n", imports)
            ctx = lint(make_bundle(self.tmp, bad, name=f"A{i}.indigoPlugin"))
            self.assertIn("IND002", rules(ctx), call)
        other = plugin_with("    def helper(self):\n        time.sleep(1)\n", "import indigo, time\n")
        self.assertNotIn("IND002", rules(lint(make_bundle(self.tmp, other, name="O.indigoPlugin"))))

    def test_ind002_nested_def_and_lambda_not_flagged(self):
        code = plugin_with(
            "    def runConcurrentThread(self):\n"
            "        def target():\n            time.sleep(1)\n"
            "        f = lambda: time.sleep(2)\n"
            "        self.sleep(1)\n", "import indigo, time\n")
        self.assertNotIn("IND002", rules(lint(make_bundle(self.tmp, code))))

    def test_ind002_locally_rebound_sleep_not_flagged(self):
        imports = "import indigo\nfrom time import sleep\n"
        for i, body in enumerate(["        sleep = self.sleep\n        sleep(1)\n"]):
            code = plugin_with(f"    def runConcurrentThread(self):\n{body}", imports)
            self.assertNotIn("IND002", rules(lint(make_bundle(self.tmp, code, name=f"R{i}.indigoPlugin"))))
        param = plugin_with("    def runConcurrentThread(self, sleep=None):\n        sleep(1)\n", imports)
        self.assertNotIn("IND002", rules(lint(make_bundle(self.tmp, param, name="P.indigoPlugin"))))
        plain = plugin_with("    def runConcurrentThread(self):\n        sleep(1)\n", imports)
        self.assertIn("IND002", rules(lint(make_bundle(self.tmp, plain, name="U.indigoPlugin"))))

    def test_ind003(self):
        bad = plugin_with("    def f(self, dev):\n        dev.updateStateOnServer('k', 1, False)\n")
        good = plugin_with("    def f(self, dev):\n        dev.updateStateOnServer('k', 1, clearErrorState=False)\n")
        self.check(bad, good, "IND003")

    def test_ind004(self):
        bad = plugin_with("    def f(self, valuesDict):\n        valuesDict.pop('a')\n"
                          "    def g(self):\n        self.pluginPrefs.setdefault('a', 1)\n"
                          "    def h(self, dev):\n        d = indigo.Dict()\n        d.copy()\n"
                          "        dev.pluginProps.popitem()\n")
        ctx = lint(make_bundle(self.tmp, bad))
        self.assertEqual(rules(ctx).count("IND004"), 4)
        self.assertTrue(all(f.severity == "warning" for f in ctx.findings))
        good = plugin_with("    def f(self, valuesDict):\n        valuesDict = dict(valuesDict)\n"
                           "        valuesDict.pop('a')\n"
                           "    def g(self):\n        plain = {}\n        plain.pop('a', None)\n"
                           "    def h(self, valuesDict):\n        if 'a' in valuesDict:\n            del valuesDict['a']\n")
        self.assertEqual(rules(lint(make_bundle(self.tmp, good, name="G.indigoPlugin"))), [])

    def test_ind004_reassigned_later_still_flags_earlier(self):
        code = plugin_with("    def f(self, valuesDict):\n        valuesDict.pop('a')\n"
                           "        valuesDict = dict(valuesDict)\n")
        self.assertIn("IND004", rules(lint(make_bundle(self.tmp, code))))

    # IND005
    def test_ind005(self):
        xml = '<Actions><Action id="a"><Name>A</Name><CallbackMethod>doIt</CallbackMethod></Action></Actions>'
        bad = plugin_with("    def other(self):\n        pass\n")
        good = plugin_with("    def doIt(self, action):\n        pass\n")
        b, _ = self.check(bad, good, "IND005", {"Actions.xml": xml}, {"Actions.xml": xml})
        f = [x for x in b.findings if x.rule == "IND005"][0]
        self.assertEqual(f.severity, "error")
        self.assertTrue(f.file.endswith("Actions.xml"))
        self.assertEqual(f.line, 1)

    def test_ind005_all_sources(self):
        files = {
            "MenuItems.xml": '<MenuItems>\n<MenuItem id="m"><CallbackMethod>menuCb</CallbackMethod></MenuItem></MenuItems>',
            "PluginConfig.xml": '<PluginConfig><Field id="b" type="button"><CallbackMethod>btnCb</CallbackMethod></Field>'
                                '<Field id="l" type="menu"><List class="self" method="listCb"/></Field></PluginConfig>',
        }
        ctx = lint(make_bundle(self.tmp, PLUGIN_OK, files))
        msgs = " ".join(f.message for f in ctx.findings if f.rule == "IND005")
        for name in ("menuCb", "btnCb", "listCb"):
            self.assertIn(name, msgs)
        menu = [f for f in ctx.findings if f.rule == "IND005" and "menuCb" in f.message][0]
        self.assertEqual(menu.line, 2)
        # non-self list classes are not callbacks
        files = {"PluginConfig.xml": '<PluginConfig><Field id="l" type="menu">'
                                     '<List class="indigo.devices" method="x"/></Field></PluginConfig>'}
        self.assertNotIn("IND005", rules(lint(make_bundle(self.tmp, PLUGIN_OK, files, name="N.indigoPlugin"))))

    def test_ind005_inherited_mixin_in_other_module(self):
        xml = '<MenuItems><MenuItem id="m"><CallbackMethod>fromMixin</CallbackMethod></MenuItem></MenuItems>'
        mixin = "class Helper:\n    def fromMixin(self):\n        pass\n"
        plugin = "import indigo\nfrom helpers import Helper\n\nclass Plugin(Helper, indigo.PluginBase):\n    pass\n"
        ctx = lint(make_bundle(self.tmp, plugin, {"MenuItems.xml": xml, "helpers.py": mixin}))
        self.assertNotIn("IND005", rules(ctx), [f.as_text() for f in ctx.findings])
        plugin2 = "import indigo\nimport helpers\n\nclass Plugin(helpers.Helper, indigo.PluginBase):\n    pass\n"
        ctx = lint(make_bundle(self.tmp, plugin2, {"MenuItems.xml": xml, "helpers.py": mixin}, name="B.indigoPlugin"))
        self.assertNotIn("IND005", rules(ctx))

    def test_ind005_import_aliases(self):
        xml = '<MenuItems><MenuItem id="m"><CallbackMethod>fromMixin</CallbackMethod></MenuItem></MenuItems>'
        mixin = "class Helper:\n    def fromMixin(self):\n        pass\n"
        variants = [
            "import indigo\nimport helpers as h\n\nclass Plugin(h.Helper, indigo.PluginBase):\n    pass\n",
            "import indigo\nfrom helpers import Helper as H\n\nclass Plugin(H, indigo.PluginBase):\n    pass\n",
            "import indigo\nimport helpers\n\nclass Plugin(helpers.Helper, indigo.PluginBase):\n    pass\n",
        ]
        for i, plugin in enumerate(variants):
            ctx = lint(make_bundle(self.tmp, plugin, {"MenuItems.xml": xml, "helpers.py": mixin},
                                   name=f"V{i}.indigoPlugin"))
            self.assertNotIn("IND005", rules(ctx), (i, [f.as_text() for f in ctx.findings]))

    def test_ind005_callback_defined_under_class_level_if_or_try(self):
        xml = ('<MenuItems><MenuItem id="a"><CallbackMethod>underIf</CallbackMethod></MenuItem>'
               '<MenuItem id="b"><CallbackMethod>underTry</CallbackMethod></MenuItem>'
               '<MenuItem id="c"><CallbackMethod>assigned</CallbackMethod></MenuItem></MenuItems>')
        plugin = plugin_with("    if True:\n        def underIf(self):\n            pass\n"
                             "    try:\n        def underTry(self):\n            pass\n"
                             "    except Exception:\n        pass\n"
                             "    with open('x') as f:\n        assigned = underIf\n")
        self.assertNotIn("IND005", rules(lint(make_bundle(self.tmp, plugin, {"MenuItems.xml": xml}))))

    def test_ind005_unresolvable_base_is_warning(self):
        xml = '<MenuItems><MenuItem id="m"><CallbackMethod>missing</CallbackMethod></MenuItem></MenuItems>'
        plugin = "import indigo\nfrom thirdparty import Base\n\nclass Plugin(Base, indigo.PluginBase):\n    pass\n"
        ctx = lint(make_bundle(self.tmp, plugin, {"MenuItems.xml": xml}))
        found = [f for f in ctx.findings if f.rule == "IND005"]
        self.assertEqual([f.severity for f in found], ["warning"])

    def test_ind005_getattr_is_warning(self):
        xml = '<MenuItems><MenuItem id="m"><CallbackMethod>missing</CallbackMethod></MenuItem></MenuItems>'
        plugin = plugin_with("    def __getattr__(self, name):\n        raise AttributeError(name)\n")
        ctx = lint(make_bundle(self.tmp, plugin, {"MenuItems.xml": xml}))
        self.assertEqual([f.severity for f in ctx.findings if f.rule == "IND005"], ["warning"])

    # IND006
    DEVICES = '<Devices><Device type="custom" id="d"><States><State id="temp"><ValueType>Number</ValueType></State></States></Device></Devices>'

    def test_ind006(self):
        refresh = "\n    def deviceStartComm(self, dev):\n        dev.stateListOrDisplayStateIdChanged()\n"
        bad = plugin_with("    def f(self, dev):\n        dev.updateStateOnServer('nope', 1)\n"
                          "        dev.updateStatesOnServer([{'key': 'nope2', 'value': 1}])\n" + refresh)
        good = plugin_with("    def f(self, dev, k):\n        dev.updateStateOnServer('temp', 1)\n"
                           "        dev.updateStateOnServer('onOffState', True)\n"
                           "        dev.updateStateOnServer(k, 1)\n"
                           "        dev.updateStatesOnServer([{'key': 'temp', 'value': 1}])\n" + refresh)
        b, _ = self.check(bad, good, "IND006", {"Devices.xml": self.DEVICES}, {"Devices.xml": self.DEVICES})
        self.assertEqual(rules(b).count("IND006"), 2)

    def test_ind006_skipped_with_dynamic_state_list(self):
        code = plugin_with("    def getDeviceStateList(self, dev):\n        return []\n"
                           "    def f(self, dev):\n        dev.updateStateOnServer('anything', 1)\n")
        ctx = lint(make_bundle(self.tmp, code, {"Devices.xml": self.DEVICES}))
        self.assertNotIn("IND006", rules(ctx))
        self.assertIn("IND006 (getDeviceStateList defines states dynamically)", ctx.skipped)

    def test_ind006_builtin_colour_states(self):
        code = plugin_with("    def f(self, dev):\n" + "".join(
            f"        dev.updateStateOnServer('{k}', 1)\n" for k in
            ("redLevel", "greenLevel", "blueLevel", "whiteLevel", "whiteLevel2", "whiteTemperature")))
        self.assertNotIn("IND006", rules(lint(make_bundle(self.tmp, code))))

    # IND008
    def test_ind008_super_in_startup_shutdown(self):
        bad = plugin_with("    def __init__(self, *a, **k):\n        super().__init__(*a, **k)\n"
                          "    def startup(self):\n        super().startup()\n"
                          "    def shutdown(self):\n        indigo.PluginBase.shutdown(self)\n")
        ctx = lint(make_bundle(self.tmp, bad))
        found = [f for f in ctx.findings if f.rule == "IND008"]
        self.assertEqual(len(found), 2)
        self.assertTrue(all(f.severity == "error" for f in found))
        self.assertNotIn("IND008", rules(lint(make_bundle(self.tmp, PLUGIN_OK, name="G.indigoPlugin"))))

    def test_ind008_init_without_super(self):
        bad = plugin_with("    def __init__(self, pid, name, ver, prefs, **kw):\n        self.x = 1\n")
        ctx = lint(make_bundle(self.tmp, bad))
        found = [f for f in ctx.findings if f.rule == "IND008"]
        self.assertEqual([f.severity for f in found], ["warning"])
        explicit = plugin_with("    def __init__(self, *a, **k):\n        indigo.PluginBase.__init__(self, *a, **k)\n")
        self.assertNotIn("IND008", rules(lint(make_bundle(self.tmp, explicit, name="E.indigoPlugin"))))

    def test_ind008_device_callbacks(self):
        bad = plugin_with("    def deviceCreated(self, dev):\n        pass\n"
                          "    def deviceDeleted(self, dev):\n        pass\n"
                          "    def deviceUpdated(self, a, b):\n        pass\n")
        ctx = lint(make_bundle(self.tmp, bad))
        self.assertEqual(rules(ctx, "warning").count("IND008"), 3)
        good = plugin_with("    def deviceCreated(self, dev):\n        super().deviceCreated(dev)\n"
                           "    def deviceDeleted(self, dev):\n        self.deviceStopComm(dev)\n"
                           "    def deviceUpdated(self, a, b):\n        super().deviceUpdated(a, b)\n")
        self.assertNotIn("IND008", rules(lint(make_bundle(self.tmp, good, name="G.indigoPlugin"))))

    # IND009
    def test_ind009(self):
        bad = '<MenuItems><MenuItem><Name>x</Name></MenuItem></MenuItems>'
        good = '<MenuItems><MenuItem id="sep1"/></MenuItems>'
        self.check(PLUGIN_OK, PLUGIN_OK, "IND009", {"MenuItems.xml": bad}, {"MenuItems.xml": good})

    # IND011
    def test_ind011(self):
        bad = make_bundle(self.tmp, name="Bad.indigoPlugin")
        pkg = bad / "Contents" / "Packages"
        pkg.mkdir()
        (pkg / "3.13-pip-install-log-success.txt").write_text("")
        self.assertIn("IND011", rules(lint(bad)))
        good = make_bundle(self.tmp, name="Good.indigoPlugin")
        (good / "Contents" / "Packages").mkdir()
        self.assertNotIn("IND011", rules(lint(good)))

    # Accessibility: IND012-IND020

    def html_check(self, bad, good, rule, rel="Resources/static/page.html"):
        def build(name, text):
            bundle = make_bundle(self.tmp, name=name)
            target = bundle / "Contents" / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
            return lint(bundle)
        n = self._html_n = getattr(self, "_html_n", 0) + 1
        b, g = build(f"HB{n}.indigoPlugin", bad), build(f"HG{n}.indigoPlugin", good)
        # Exactly one finding per bad fixture, so no branch can hide behind another's finding.
        self.assertEqual(rules(b), [rule], [f.as_text() for f in b.findings])
        self.assertEqual(rules(g), [], [f.as_text() for f in g.findings])
        return b, g

    def html_lint(self, body, rel="Resources/templates/t.html"):
        """Lint a bundle whose one HTML file is `body`; pass whole-page text to include <html>."""
        n = self._html_n = getattr(self, "_html_n", 0) + 1
        bundle = make_bundle(self.tmp, name=f"H{n}.indigoPlugin")
        target = bundle / "Contents" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body)
        return lint(bundle)

    def test_ind012(self):
        bad = '<PluginConfig><Field id="port" type="textfield"><Label/></Field></PluginConfig>'
        good = '<PluginConfig><Field id="port" type="textfield"><Label>Port:</Label></Field></PluginConfig>'
        b, _ = self.check(PLUGIN_OK, PLUGIN_OK, "IND012", {"PluginConfig.xml": bad}, {"PluginConfig.xml": good})
        self.assertTrue(all(f.severity == "warning" for f in b.findings))

    def test_ind012_punctuation_label_hidden_and_checkbox_description(self):
        bad = '<PluginConfig><Field id="m" type="menu"><Label>:</Label></Field></PluginConfig>'
        self.assertIn("IND012", rules(lint(make_bundle(self.tmp, files={"PluginConfig.xml": bad}))))
        good = ('<PluginConfig>\n'
                '<Field id="a" type="textfield" hidden="true"><Label/></Field>\n'
                '<Field id="b" type="textfield" hidden="yes"/>\n'
                '<Field id="c" type="checkbox"><Label/><Description>Enable debug logging</Description></Field>\n'
                '<Field id="d" type="label"><Label>Heading</Label></Field>\n'
                '<Field id="e" type="separator"/>\n'
                '</PluginConfig>')
        self.assertEqual(rules(lint(make_bundle(self.tmp, files={"PluginConfig.xml": good}, name="G.indigoPlugin"))), [])

    def test_ind012_description_counts_only_on_a_checkbox(self):
        for i, field in enumerate(('<Field id="a" type="checkbox"/>',
                                   '<Field id="a" type="textfield"><Description>Port</Description></Field>')):
            xml = f"<PluginConfig>{field}</PluginConfig>"
            ctx = lint(make_bundle(self.tmp, files={"PluginConfig.xml": xml}, name=f"C{i}.indigoPlugin"))
            self.assertEqual(rules(ctx), ["IND012"], field)

    def test_ind012_line_points_at_field(self):
        xml = ('<PluginConfig>\n<!-- <Field id="old" type="textfield"/> -->\n'
               '<Field id="ok" type="textfield"><Label>A:</Label></Field>\n'
               '<Field id="bad" type="list"/>\n</PluginConfig>')
        ctx = lint(make_bundle(self.tmp, files={"PluginConfig.xml": xml}))
        self.assertEqual([(f.rule, f.line) for f in ctx.findings], [("IND012", 4)])

    def test_ind013(self):
        bad = '<PluginConfig><Field id="r" type="button"><Title>↻</Title><CallbackMethod>x</CallbackMethod></Field></PluginConfig>'
        good = '<PluginConfig><Field id="r" type="button"><Title>Refresh</Title><CallbackMethod>x</CallbackMethod></Field></PluginConfig>'
        plugin = plugin_with("    def x(self, valuesDict, typeId):\n        return valuesDict\n")
        self.check(plugin, plugin, "IND013", {"PluginConfig.xml": bad}, {"PluginConfig.xml": good})

    def test_ind014_dialog_text(self):
        bad = ('<PluginConfig>\n<Field id="h" type="label">\n'
               '<Label>Fields shown in red are required.</Label></Field></PluginConfig>')
        good = '<PluginConfig><Field id="h" type="label"><Label>Fields marked Required must be set.</Label></Field></PluginConfig>'
        b, _ = self.check(PLUGIN_OK, PLUGIN_OK, "IND014", {"PluginConfig.xml": bad}, {"PluginConfig.xml": good})
        self.assertEqual([f.line for f in b.findings if f.rule == "IND014"], [3])

    def test_ind014_tooltip_and_phrases(self):
        for i, phrase in enumerate(["The dot turns green when connected", "Colour-coded by zone",
                                    "Offline devices use red icons", "Text in orange is a warning"]):
            xml = f'<PluginConfig><Field id="f" type="textfield" tooltip="{phrase}"><Label>F:</Label></Field></PluginConfig>'
            ctx = lint(make_bundle(self.tmp, files={"PluginConfig.xml": xml}, name=f"T{i}.indigoPlugin"))
            self.assertIn("IND014", rules(ctx), phrase)
        for i, phrase in enumerate(["Red Lamp", "Set the red level (0-255)", "Blue Iris server", "Green Button Data",
                                    "Status Bar"]):
            xml = f'<PluginConfig><Field id="f" type="textfield"><Label>{phrase}</Label></Field></PluginConfig>'
            ctx = lint(make_bundle(self.tmp, files={"PluginConfig.xml": xml}, name=f"N{i}.indigoPlugin"))
            self.assertNotIn("IND014", rules(ctx), phrase)

    def test_ind014_html_text_but_not_script(self):
        self.html_check('<html lang="en"><body><p>Faults are\nshown in red.</p></body></html>',
                        '<html lang="en"><body><script>// shown in red</script><p>Faults: listed below.</p>'
                        '</body></html>', "IND014")

    def test_ind014_names_and_options_not_scanned(self):
        xml = ('<Actions><Action id="a"><Name>Press red button</Name><CallbackMethod>x</CallbackMethod><ConfigUI>'
               '<Field id="k" type="menu"><Label>Key:</Label>'
               '<List><Option value="r">Red button</Option></List></Field></ConfigUI></Action></Actions>')
        plugin = plugin_with("    def x(self, action):\n        pass\n")
        self.assertEqual(rules(lint(make_bundle(self.tmp, plugin, {"Actions.xml": xml}))), [])

    def test_ind015(self):
        bad = plugin_with(
            "    def validatePrefsConfigUi(self, valuesDict):\n"
            "        errors = indigo.Dict()\n"
            "        if not valuesDict['port']:\n"
            "            errors['port'] = 'Required'\n"
            "            return False, valuesDict, errors\n"
            "        return True, valuesDict\n")
        good = bad.replace("            return False", "            errors['showAlertText'] = 'Port is required.'\n"
                                                     "            return False")
        self.check(bad, good, "IND015")

    def test_ind015_dict_literal_and_module_constant(self):
        bad = plugin_with("    def validateDeviceConfigUi(self, valuesDict, typeId, devId):\n"
                          "        return (False, valuesDict, {'port': 'Required'})\n")
        self.assertIn("IND015", rules(lint(make_bundle(self.tmp, bad))))
        good = "ALERT = 'showAlertText'\n" + plugin_with(
            "    def validateDeviceConfigUi(self, valuesDict, typeId, devId):\n"
            "        errors = {'port': 'Required', ALERT: 'Port is required.'}\n"
            "        return (False, valuesDict, errors)\n")
        self.assertNotIn("IND015", rules(lint(make_bundle(self.tmp, good, name="G.indigoPlugin"))))

    def test_ind015_errors_from_helper_not_judged(self):
        code = plugin_with(
            "    def validateActionConfigUi(self, valuesDict, typeId, devId):\n"
            "        ok, errors = self._check(valuesDict)\n"
            "        return ok, valuesDict, errors\n"
            "    def validateEventConfigUi(self, valuesDict, typeId, eventId):\n"
            "        errors = self._errors(valuesDict)\n"
            "        return False, valuesDict, errors\n"
            "    def validatePrefsConfigUi(self, valuesDict):\n"
            "        return False, valuesDict, self._errors(valuesDict)\n")
        ctx = lint(make_bundle(self.tmp, code))
        self.assertNotIn("IND015", rules(ctx))
        self.assertEqual([s.split()[2] for s in ctx.skipped if s.startswith("IND015")],
                         ["validateActionConfigUi", "validateEventConfigUi", "validatePrefsConfigUi"])

    def ind015(self, *body):
        """Rules fired by a validatePrefsConfigUi with these body lines."""
        return rules(self.ind015_ctx(*body))

    def ind015_ctx(self, *body):
        n = self._n15 = getattr(self, "_n15", 0) + 1
        code = plugin_with("    def validatePrefsConfigUi(self, valuesDict):\n"
                           + "".join(f"        {line}\n" for line in body))
        return lint(make_bundle(self.tmp, code, name=f"V{n}.indigoPlugin"))

    def ind015_skips(self, ctx):
        return [s for s in ctx.skipped if s.startswith("IND015")]

    def test_ind015_dict_that_may_hold_a_key_the_lint_cannot_see(self):
        new, ret = "errors = indigo.Dict()", "return False, valuesDict, errors"
        for body in ((new, "self._check(valuesDict, errors)", ret),
                     (new, "self._check(valuesDict, errors=errors)", ret),
                     (new, "self._check((valuesDict, errors))", ret),
                     (new, "errors.update(self._check(valuesDict))", ret),
                     (new, "errors[self.ALERT] = 'x'", ret),
                     (new, "for k, v in self._check(valuesDict):", "    errors[k] = v", ret),
                     (new, "errors |= self._check(valuesDict)", ret),
                     (new, "self.errors = errors", ret),
                     (new, "other = errors or {}", ret),
                     (new, "errors, n = self._check(valuesDict)", ret),
                     ("errors = dict(base)", ret),
                     ("errors = indigo.Dict(base)", ret),
                     ("errors = dict(port='x', **base)", ret),
                     ("errors = {'port': 'x', **base}", ret),
                     ("errors = {ALERTS.key: 'x'}", ret),
                     ("return False, valuesDict, {ALERTS.key: 'x'}",),
                     ("return False, valuesDict, indigo.Dict(base)",),
                     (new, "field, label = FIELDS.get(1)", "errors[field] = label", ret),
                     (new, "self.notlogger.debug(errors)", ret),
                     (new, "indigo.server.savePluginPrefs(errors)", ret),
                     # a loop variable that is also bound some other way
                     (new, "for k in ('port',):", "    errors[k] = 'x'", "k = self.ALERT", "errors[k] = 'x'", ret),
                     (new, "for k in ('port',):", "    errors[k] = 'x'", "for k in self.keys:", "    errors[k] = 'x'",
                      ret),
                     (new, "for valuesDict in ('port',):", "    errors[valuesDict] = 'x'", ret),
                     # a named list that may hold more than its literal
                     (new, "keys = self.keys", "for k in keys:", "    errors[k] = 'x'", ret),
                     (new, "keys = ['a']", "keys = self.keys", "for k in keys:", "    errors[k] = 'x'", ret),
                     (new, "keys: list = ['a']", "keys = self.keys", "for k in keys:", "    errors[k] = 'x'", ret),
                     (new, "keys = ['a']", "keys += self.keys", "for k in keys:", "    errors[k] = 'x'", ret),
                     (new, "keys = ['a']", "keys.append(self.ALERT)", "for k in keys:", "    errors[k] = 'x'", ret),
                     (new, "keys = other = ['a']", "for k in keys:", "    errors[k] = 'x'", ret),
                     (new, "for k in valuesDict:", "    errors[k] = 'x'", ret)):
            ctx = self.ind015_ctx(*body)
            self.assertEqual(rules(ctx), [], body)
            self.assertEqual(self.ind015_skips(ctx), ["IND015 for validatePrefsConfigUi in plugin.py line 4 "
                                                      "(errors dict may get keys the lint cannot see)"], body)

    def test_ind015_skip_only_when_an_error_return_was_left_unjudged(self):
        helper = "errors = self._check(valuesDict)"
        for body in (("errors = indigo.Dict()", "errors['port'] = 'x'", "return False, valuesDict, errors"),
                     (helper, "errors['showAlertText'] = 'x'", "return False, valuesDict, errors"),
                     (helper, "return True, valuesDict, errors"),
                     ("return False, valuesDict, None",),
                     ("return False, valuesDict",),
                     # flagged anyway, whichever return comes first
                     (helper, "if errors:", "    return False, valuesDict, errors",
                      "return False, valuesDict, {'a': 'x'}"),
                     (helper, "if not errors:", "    return False, valuesDict, {'a': 'x'}",
                      "return False, valuesDict, errors")):
            self.assertEqual(self.ind015_skips(self.ind015_ctx(*body)), [], body)

    def test_ind015_reading_the_dict_is_still_judged(self):
        new, ret = "errors = indigo.Dict()", "return False, valuesDict, errors"
        for body in ((new, "errors['port'] = 'x'", "if len(errors) > 0:", "    " + ret),
                     (new, "errors['port'] = 'x'", "if errors:", "    " + ret),
                     (new, "if not errors:", "    return True, valuesDict", ret),
                     (new, "if errors and valuesDict:", "    " + ret),
                     (new, "if 'port' in errors:", "    " + ret),
                     (new, "self.logger.error(f'{errors}')", ret),
                     (new, "self.logger.error(errors['port'])", ret),
                     (new, "for k in errors:", "    pass", ret),
                     (new, "while errors:", "    " + ret),
                     (new, "for k in ('host', 'port'):", "    errors[k] = 'x'", ret),
                     (new, "for k in ('a',):", "    errors[k] = 'x'", "for k in ('b',):", "    errors[k] = 'x'", ret),
                     (new, "keys = ['host', 'port']", "for k in keys:", "    errors[k] = 'x'", ret),
                     (new, "keys: tuple = ('host',)", "for k in keys:", "    errors[k] = 'x'", ret),
                     (new, "rows = [('a', 'A')]", "for k, v in rows:", "    errors[k] = v", ret),
                     (new, "self.logger.debug(errors)", ret),
                     (new, "logger.warning('bad: %s', errors)", ret),
                     (new, "indigo.server.log(errors)", ret),
                     ("errors: dict = {'port': 'x'}", ret),
                     (new, "return (len(errors) == 0, valuesDict, errors)")):
            self.assertEqual(self.ind015(*body), ["IND015"], body)

    def test_ind015_returns_that_are_not_judged(self):
        new = "errors = indigo.Dict()"
        for body in ((new, "return True, valuesDict, errors"),
                     (new, "return errors"),
                     ("return False, valuesDict, ERRORS",),
                     ("errors = other = indigo.Dict()", "other[ALERT] = 'x'", "return False, valuesDict, errors"),
                     ("errors = self._errors()", "return False, valuesDict, errors"),
                     ("return False, valuesDict, self._errors()",)):
            self.assertEqual(self.ind015(*body), [], body)
        self.assertEqual(self.ind015("if valuesDict:", "    return False, valuesDict, {'a': 'x'}",
                                     "return False, valuesDict, {'b': 'x'}"), ["IND015"])  # once per method
        other = plugin_with("    def check(self, valuesDict):\n        return False, valuesDict, {'a': 'x'}\n")
        self.assertEqual(rules(lint(make_bundle(self.tmp, other))), [])

    def test_ind016(self):
        good = ('<html lang="en"><body><img src="a.png" alt=""><img src="b.png" alt="Graph">'
                '<img src="c.png" aria-hidden="true"><img src="d.png" role="presentation">'
                '<img src="e.png" aria-label="Graph"><img src="f.png" hidden></body></html>')
        for tag in ('<img src="a.png">', '<area href="/x">', '<input type="image" src="a.png">'):
            self.html_check(f'<html lang="en"><body>{tag}</body></html>', good, "IND016")

    def test_ind017_buttons_and_links(self):
        self.html_check('<html lang="en"><body><button onclick="f()"><svg></svg></button></body></html>',
                        '<html lang="en"><body><button aria-label="Power"><svg></svg></button>'
                        '<button>Turn off</button><a href="/x"><img src="i.png" alt="Settings"></a>'
                        '<a href="/y">{{ device.name }}</a><a name="top"></a></body></html>', "IND017")
        self.html_check('<html lang="en"><body><a href="/x"><img src="i.png" alt=""></a></body></html>',
                        '<html lang="en"><body><a href="/x" title="Home"><img src="i.png" alt=""></a></body></html>',
                        "IND017", rel="Resources/static/b.html")

    def test_ind017_form_fields(self):
        self.html_check('<html lang="en"><body><input type="text" name="port" placeholder="Port"></body></html>',
                        '<html lang="en"><body><label for="p">Port</label><input id="p" type="text">'
                        '<label>Host <input type="text"></label><input aria-label="Key">'
                        '<input type="hidden" name="x"><input type="submit"><select title="Mode"></select>'
                        '</body></html>', "IND017")
        self.html_check('<html lang="en"><body><input type="button"></body></html>',
                        '<html lang="en"><body><input type="button" value="Save"></body></html>',
                        "IND017", rel="Resources/static/b.html")

    def test_ind018(self):
        self.html_check('<!DOCTYPE html><html><head><title>x</title></head></html>',
                        '<!DOCTYPE html><html lang="en"><head><title>x</title></head></html>', "IND018")

    def test_ind018_fragment_and_templated_lang(self):
        self.html_check('<html class="{{ theme }}"><body>x</body></html>',
                        '{% extends "base.html" %}{% block body %}<p>x</p>{% endblock %}'
                        '<html lang="{{ lang }}"></html>', "IND018", rel="Resources/templates/t.html")

    def test_ind019(self):
        for i, content in enumerate(["width=device-width, user-scalable=no",
                                     "width=device-width, maximum-scale=1.0", "user-scalable=0"]):
            self.html_check(f'<html lang="en"><head><meta name="viewport" content="{content}"></head></html>',
                            '<html lang="en"><head><meta name="viewport" '
                            'content="width=device-width, initial-scale=1, maximum-scale=5"></head></html>',
                            "IND019", rel=f"Resources/static/v{i}.html")

    def test_ind020(self):
        good = ('<html lang="en"><body><button onclick="toggle()">Lamp</button>'
                '<div role="button" tabindex="0" onclick="toggle()">Lamp</div>'
                '<a href="#" onclick="go()">Go</a></body></html>')
        for el in ('<div class="tile" onclick="toggle()">Lamp</div>', '<a onclick="go()">Go</a>',
                   '<img src="x.png" alt="Lamp" onclick="toggle()">',  # void: no end tag
                   '<div role="button" onclick="f()">No tabindex</div>',
                   '<div tabindex="0" onclick="f()">No role</div>',
                   '<div onclick="f()">Never closed'):
            self.html_check(f'<html lang="en"><body>{el}</body></html>', good, "IND020")

    def test_ind020_focusable_child(self):
        self.html_check('<ul><li onclick="go()">Pages</li></ul>',
                        '<ul><li onclick="go()"><a href="/p">Pages</a></li></ul>', "IND020")

    def test_ind020_child_with_the_same_tag(self):
        # The inner </div> does not close the clickable one; the outer </div> does.
        self.html_check('<div onclick="go()">\n<div>Title</div>\n</div>\n<button>Go</button>',
                        '<div onclick="go()">\n<div>Title</div>\n<button>Go</button>\n</div>', "IND020")
        self.html_check('<div onclick="go()"><div onclick="f()"><div>x</div><button>Go</button></div></div>'
                        '<div onclick="g()">y</div>',
                        '<div onclick="go()"><div onclick="f()"><div>x</div><button>Go</button></div></div>',
                        "IND020")

    def test_ind020_other_tags_and_nested_clickables_close(self):
        link = '<a href="/x">Go</a>'
        self.assertEqual(rules(self.html_lint(f'<div onclick="f()"><span>x</span></div>{link}')), ["IND020"])
        self.assertEqual(rules(self.html_lint(f'<div onclick="f()"><div onclick="g()">x</div></div>{link}')),
                         ["IND020", "IND020"])
        # Its own end tag closes it for certain, whatever template logic is inside.
        self.assertEqual(rules(self.html_lint(f'<div onclick="f()">{{% if a %}}x{{% endif %}}</div>{link}')), ["IND020"])

    def test_ind020_implied_end_tags(self):
        link = '<a href="/x">Go</a>'
        for body in (f'<ul><li onclick="f()">A<li>B</li></ul>{link}',
                     f'<ul><li onclick="f()">A<li>{link}</ul>',
                     f'<ul><li onclick="f()">A</ul>{link}',
                     f'<ul><li onclick="f()">A<ul><li>x<li>y</ul></li><li>{link}</li></ul>',
                     f'<dl><dt onclick="f()">A<dd>{link}</dl>',
                     f'<dl><dd onclick="f()">A</dl>{link}',
                     f'<table><tr onclick="f()"><td>A<tr><td>{link}</table>',
                     f'<table><tbody><tr onclick="f()"><td>A</tbody></table>{link}',
                     f'<table><tr><td onclick="f()">A<td>{link}</table>',
                     f'<table><tr><th onclick="f()">A</tr></table>{link}',
                     f'<p onclick="f()">A<p>{link}',
                     f'<div><p onclick="f()">A</div>{link}'):
            self.assertEqual(rules(self.html_lint(body)), ["IND020"], body)
        for body in (f'<ul><li onclick="f()">A {link}<li>B</ul>',
                     f'<ul><li onclick="f()">A<ul><li>x<li>y</ul>{link}</ul>',
                     f'<ul><li onclick="f()">A<ul><li>x</li></ul>{link}</li></ul>',
                     f'<table><tr onclick="f()"><td>A<td>{link}</table>',
                     f'<table><tr><td onclick="f()"><table><tr><td>x</td></tr></table>{link}</td></tr></table>',
                     f'<p onclick="f()">A <b>x</b> {link}'):
            self.assertEqual(rules(self.html_lint(body)), [], body)

    def test_ind020_alternative_tags_in_a_template_are_a_recorded_skip(self):
        ctx = self.html_lint('{% if a %}<li onclick="f()">{% else %}<li onclick="g()">{% endif %}'
                             '<a href="/x">Go</a></li>')
        self.assertEqual(rules(ctx), [])
        self.assertIn("IND020 for Contents/Resources/templates/t.html line 1 (depends on template syntax)",
                      ctx.skipped)

    def test_hidden_attribute(self):
        self.html_check('<input type="file">', '<input type="file" hidden>', "IND017")
        self.html_check('<button>\u21bb</button>', '<button hidden>\u21bb</button>', "IND017")

    def test_html_details(self):
        for body, rule in (('<img src="x"/>', "IND016"),
                           ('<html></html><html></html>', "IND018"),  # reported once
                           ('<label for="q">Host</label><input type="text" id="p">', "IND017"),
                           ('<script>x()</script><p>Faults are shown in red</p>', "IND014"),
                           ('<p>Faults are shown in red', "IND014"),
                           ('<img src="x" alt="Lamp" onclick="f()"><button>Go</button>', "IND020"),
                           ('<div onclick="f()"><div/></div><button>Go</button>', "IND020"),
                           ('<div onclick="f()"><img src="x" alt=""></div><button>Go</button>', "IND020")):
            self.assertEqual(rules(self.html_lint(body)), [rule], body)
        for body in ('<html xml:lang="en"></html>',
                     '<meta name="description" content="user-scalable=no">',
                     '<p name="viewport" content="user-scalable=no"></p>',
                     '<svg><use href="#icon"></use></svg>',
                     '<button><b></b>Save</button>',
                     '<button><svg aria-label="Power"></svg></button>',
                     '<input type="button" aria-label="Save">',
                     '<label>Port <b>number</b> <input type="text"></label>',
                     '<div onclick="f()"><span>x</span><button>Go</button></div>',
                     '<div onclick="f()"><span role="button" tabindex="0">x</span></div>'):
            self.assertEqual(rules(self.html_lint(body)), [], body)

    # Template syntax: judged unless it decides the attribute being checked.

    def test_template_in_another_attribute_is_still_judged(self):
        for body, rule in (('<img src="{{ url }}">', "IND016"),
                           ('<div onclick="toggle({{ id }})">Lamp</div>', "IND020"),
                           ('<input type="text" value="{{ v }}">', "IND017"),
                           ('<input type="button" onclick="go({{ id }})">', "IND017"),
                           ('<a href="{{ url }}"><svg></svg></a>', "IND017"),
                           ('<html class="{{ theme }}"></html>', "IND018"),
                           ('<meta name="viewport" content="width={{ w }}, user-scalable=no">', "IND019")):
            ctx = self.html_lint(body)
            self.assertEqual(rules(ctx), [rule], body)
            self.assertFalse([s for s in ctx.skipped if "template" in s], body)

    def test_template_that_supplies_the_attribute_is_clean(self):
        for body in ('<img src="x" alt="{{ name }}">', '<html lang="{{ lang }}"></html>',
                     '<input type="text" aria-label="{{ name }}">',
                     '<label for="f{{ i }}">Port</label><input type="text" id="f{{ i }}">',
                     '<img src="x" {{ attrs }} alt="Graph">'):
            ctx = self.html_lint(body)
            self.assertEqual(rules(ctx), [], body)
            self.assertFalse([s for s in ctx.skipped if "template" in s], body)

    def test_template_that_decides_the_answer_is_a_recorded_skip(self):
        for body, rule in (('<img src="x" {{ attrs }}>', "IND016"),
                           ('<img src="x" {% if a %}alt="y"{% endif %}>', "IND016"),
                           ('<img src="x" role="{{ r }}">', "IND016"),
                           ('<img src="x" aria-hidden="{{ h }}">', "IND016"),
                           ('<input type="text" {{ attrs }}>', "IND017"),
                           ('<input type="{{ t }}">', "IND017"),
                           ('<input type="button" {{ attrs }}>', "IND017"),
                           ('<input type="text" id="{{ id }}">', "IND017"),
                           ('<label for="{{ id }}">Port</label><input type="text" id="p">', "IND017"),
                           ('<label {{ attrs }}>Port</label><input type="text" id="p">', "IND017"),
                           ('<button {{ attrs }}></button>', "IND017"),
                           ('<button aria-hidden="{{ h }}"></button>', "IND017"),
                           ('<button><svg {{ attrs }}></svg></button>', "IND017"),
                           ('<html {{ attrs }}></html>', "IND018"),
                           ('<meta name="viewport" content="{{ viewport }}">', "IND019"),
                           ('<meta name="viewport" content="{% if k %}user-scalable=no{% endif %}">', "IND019"),
                           ('<div onclick="f()" {{ attrs }}>x</div>', "IND020"),
                           ('<div onclick="f()"><span {{ attrs }}>x</span></div>', "IND020"),
                           ('<div onclick="f()">{% include "row.html" %}</div>', "IND020")):
            ctx = self.html_lint("\n" + body)
            self.assertEqual(rules(ctx), [], body)
            self.assertIn(f"{rule} for Contents/Resources/templates/t.html line 2 (depends on template syntax)",
                          ctx.skipped, body)

    # Accessibility checks that could not run say so

    def test_unparseable_xml_skips_dialog_rules(self):
        ctx = lint(make_bundle(self.tmp, files={"PluginConfig.xml": "<PluginConfig><Field></PluginConfig>"}))
        self.assertIn("IND012-IND014 for PluginConfig.xml (could not be parsed)", ctx.skipped)

    def test_unreadable_html_skips_html_rules(self):
        real = lp.read_text

        def read_text(path):
            if path.name == "t.html":
                raise PermissionError("no")
            return real(path)
        with mock.patch.object(lp, "read_text", read_text):
            ctx = self.html_lint('<img src="x">')
        self.assertEqual(rules(ctx), [])
        self.assertIn("IND014, IND016-IND020 for t.html (could not be read: PermissionError)", ctx.skipped)

    def test_html_parser_exception_skips_html_rules(self):
        with mock.patch.object(lp._A11yHtml, "feed", side_effect=AssertionError("boom")):
            ctx = self.html_lint('<img src="x">')
        self.assertEqual(rules(ctx), [])
        self.assertIn("IND014, IND016-IND020 for t.html (AssertionError)", ctx.skipped)

    def test_unparseable_python_skips_ind015(self):
        ctx = lint(make_bundle(self.tmp, files={"helper.py": "def broken(:\n"}))
        self.assertIn("IND001-IND004, IND008, IND015 for helper.py", ctx.skipped)

    def test_unreadable_python_skips_ind015(self):
        real = lp.read_text

        def read_text(path):
            if path.name == "helper.py":
                raise PermissionError("no")
            return real(path)
        bundle = make_bundle(self.tmp, files={"helper.py": "X = 1\n"})
        with mock.patch.object(lp, "read_text", read_text):
            ctx = lint(bundle)
        self.assertIn("IND001-IND004, IND008, IND015 for helper.py", ctx.skipped)

    def test_ind017_symbol_only_button_names_the_symbol(self):
        b, _ = self.html_check('<html lang="en"><body><button>\u2193</button></body></html>',
                               '<html lang="en"><body><button aria-label="Lower cool setpoint">\u2193</button>'
                               '</body></html>', "IND017")
        self.assertIn('symbol(s) "\u2193"', [f.message for f in b.findings if f.rule == "IND017"][0])

    def test_html_in_packages_is_ignored_and_suppression_works(self):
        bundle = make_bundle(self.tmp)
        pkg = bundle / "Contents" / "Packages" / "lib"
        pkg.mkdir(parents=True)
        (pkg / "index.html").write_text('<html><img src="x"></html>')
        static = bundle / "Contents" / "Resources" / "static"
        static.mkdir(parents=True)
        (static / "p.html").write_text('<html lang="en">\n<img src="x"> <!-- indigo-lint: ignore[IND016] -->\n</html>')
        self.assertEqual(rules(lint(bundle)), [])

    def test_accessibility_rules_are_warnings(self):
        for rid in ("IND012", "IND013", "IND014", "IND015", "IND016", "IND017", "IND018", "IND019", "IND020"):
            self.assertEqual(lp.RULES[rid][0], "warning", rid)

    def test_ind001_severity_by_module(self):
        files = {"helper.py": "X = __file__\n"}
        ctx = lint(make_bundle(self.tmp, PLUGIN_OK, files))
        found = [f for f in ctx.findings if f.rule == "IND001"]
        self.assertEqual([f.severity for f in found], ["warning"])
        self.assertIn("measured", found[0].message)
        self.assertIn("not for imported modules", found[0].message)
        ctx = lint(make_bundle(self.tmp, PLUGIN_OK + "\nX = __file__\n", name="P.indigoPlugin"))
        self.assertEqual([f.severity for f in ctx.findings if f.rule == "IND001"], ["error"])

    def test_ind008_valid_super_when_in_bundle_base_defines_method(self):
        mixin = "class Mixin:\n    def startup(self):\n        pass\n    def shutdown(self):\n        pass\n"
        for i, (st, sh) in enumerate([("super().startup()", "super().shutdown()"),
                                      ("Mixin.startup(self)", "Mixin.shutdown(self)")]):
            plugin = ("import indigo\nfrom helpers import Mixin\n\nclass Plugin(Mixin, indigo.PluginBase):\n"
                      f"    def startup(self):\n        {st}\n    def shutdown(self):\n        {sh}\n")
            ctx = lint(make_bundle(self.tmp, plugin, {"helpers.py": mixin}, name=f"M{i}.indigoPlugin"))
            self.assertNotIn("IND008", rules(ctx), [f.as_text() for f in ctx.findings])
        # mixin without the method: still an error
        ctx = lint(make_bundle(self.tmp, plugin, {"helpers.py": "class Mixin:\n    pass\n"}, name="N.indigoPlugin"))
        self.assertEqual(rules(ctx, "error").count("IND008"), 2)

    def test_ind008_explicit_pluginbase_call_still_error_with_mixin(self):
        mixin = "class Mixin:\n    def startup(self):\n        pass\n"
        plugin = ("import indigo\nfrom helpers import Mixin\n\nclass Plugin(Mixin, indigo.PluginBase):\n"
                  "    def startup(self):\n        indigo.PluginBase.startup(self)\n")
        ctx = lint(make_bundle(self.tmp, plugin, {"helpers.py": mixin}))
        self.assertEqual(rules(ctx, "error").count("IND008"), 1)

    def test_ind008_unresolvable_base_emits_nothing(self):
        plugin = ("import indigo\nfrom thirdparty import Base\n\nclass Plugin(Base, indigo.PluginBase):\n"
                  "    def startup(self):\n        super().startup()\n")
        self.assertNotIn("IND008", rules(lint(make_bundle(self.tmp, plugin))))

    def test_ind008_and_ind005_record_skip_without_plugin_class(self):
        ctx = lint(make_bundle(self.tmp, "x = 1\n"))
        self.assertIn("IND008 (no `class Plugin` found in plugin.py)", ctx.skipped)
        self.assertIn("IND005 (no `class Plugin` found in plugin.py)", ctx.skipped)

    def test_xml_comments_do_not_attract_findings(self):
        actions = ('<Actions>\n<!-- <CallbackMethod>nope</CallbackMethod> -->\n'
                   '<Action id="a"><CallbackMethod>nope</CallbackMethod></Action>\n</Actions>')
        ctx = lint(make_bundle(self.tmp, PLUGIN_OK, {"Actions.xml": actions}))
        self.assertEqual([f.line for f in ctx.findings if f.rule == "IND005"], [3])
        suppressed = actions.replace("</Action>\n", "</Action> <!-- indigo-lint: ignore[IND005] -->\n")
        ctx = lint(make_bundle(self.tmp, PLUGIN_OK, {"Actions.xml": suppressed}, name="S.indigoPlugin"))
        self.assertNotIn("IND005", rules(ctx))
        menu = '<MenuItems>\n<!-- <MenuItem> -->\n<MenuItem><Name>x</Name></MenuItem>\n</MenuItems>'
        ctx = lint(make_bundle(self.tmp, PLUGIN_OK, {"MenuItems.xml": menu}, name="M.indigoPlugin"))
        self.assertEqual([f.line for f in ctx.findings if f.rule == "IND009"], [3])
        menu_ok = menu.replace("</MenuItem>\n</MenuItems>", "</MenuItem> <!-- indigo-lint: ignore[IND009] -->\n</MenuItems>")
        ctx = lint(make_bundle(self.tmp, PLUGIN_OK, {"MenuItems.xml": menu_ok}, name="M2.indigoPlugin"))
        self.assertNotIn("IND009", rules(ctx))

    # suppression
    def test_suppression_only_named_rule(self):
        code = plugin_with("    def f(self, dev, valuesDict):\n"
                           "        dev.updateStateOnServer('onOffState', 1, 2); valuesDict.pop('a')  # indigo-lint: ignore[IND003]\n")
        ctx = lint(make_bundle(self.tmp, code))
        self.assertEqual(rules(ctx), ["IND004"])
        code2 = code.replace("ignore[IND003]", "ignore[IND003, IND004]")
        self.assertEqual(rules(lint(make_bundle(self.tmp, code2, name="B.indigoPlugin"))), [])

    # unparseable inputs
    def test_syntax_error_is_error_finding(self):
        bundle = make_bundle(self.tmp, "def broken(:\n")
        ctx = lint(bundle)
        self.assertIn("IND000", rules(ctx, "error"))
        self.assertTrue(ctx.skipped)
        code, out, _ = run_cli(str(bundle))
        self.assertEqual(code, 1)
        self.assertIn("skipped", out)

    def test_malformed_xml_is_error_finding(self):
        bundle = make_bundle(self.tmp, PLUGIN_OK, {"Actions.xml": "<Actions><Action></Actions>"})
        ctx = lint(bundle)
        self.assertIn("IND000", rules(ctx, "error"))
        self.assertTrue(any("IND005" in s for s in ctx.skipped))
        self.assertEqual(run_cli(str(bundle))[0], 1)

    def test_unknown_xml_encoding_is_error_finding(self):
        xml = '<?xml version="1.0" encoding="bogus-enc"?><Actions/>'
        bundle = make_bundle(self.tmp, PLUGIN_OK, {"Actions.xml": xml})
        ctx = lint(bundle)
        self.assertIn("IND000", rules(ctx, "error"))
        self.assertTrue(any("IND005" in x for x in ctx.skipped))
        self.assertEqual(run_cli(str(bundle))[0], 1)

    def test_unreadable_xml_file_is_error_finding(self):
        if os.geteuid() == 0:
            self.skipTest("root can read everything")
        bundle = make_bundle(self.tmp, PLUGIN_OK, {"Actions.xml": "<Actions/>"})
        xml = bundle / "Contents" / "Server Plugin" / "Actions.xml"
        xml.chmod(0)
        self.addCleanup(xml.chmod, 0o644)
        self.assertIn("IND000", rules(lint(bundle), "error"))
        other = make_bundle(self.tmp, PLUGIN_OK + "\nX = __file__\n", name="Other.indigoPlugin")
        code, out, _ = run_cli(str(bundle), str(other))
        self.assertEqual(code, 1)
        self.assertIn("2 bundle(s)", out)

    def test_ind007_ind010_report_needs_base_skip(self):
        bundle = make_bundle(self.tmp)
        ctx = lint(bundle)
        self.assertIn("IND007 (needs --base)", ctx.skipped)
        self.assertIn("IND010 (needs --base)", ctx.skipped)
        code, out, _ = run_cli(str(bundle))
        self.assertEqual(code, 0)
        self.assertIn("IND010 (needs --base)", out)
        data = json.loads(run_cli(str(bundle), "--json")[1])
        self.assertTrue(any("IND007 (needs --base)" in x for x in data["skipped"]))

    def test_bad_plist_is_error_finding(self):
        bundle = make_bundle(self.tmp)
        (bundle / "Contents" / "Info.plist").write_text("not a plist")
        self.assertIn("IND000", rules(lint(bundle), "error"))


class GitTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.addCleanup(self._tmp.cleanup)

    def git(self, *args, cwd=None):
        subprocess.run(["git", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
                       cwd=cwd or self.tmp, check=True, capture_output=True)

    def init_repo(self):
        self.git("init", "-q")
        self.git("config", "user.name", "t")
        self.git("config", "user.email", "t@example.invalid")

    def plist(self, bundle, version):
        (bundle / "Contents" / "Info.plist").write_text(
            '<?xml version="1.0" encoding="UTF-8"?><plist version="1.0"><dict>'
            f"<key>PluginVersion</key><string>{version}</string></dict></plist>")

    def setup_repo(self):
        bundle = make_bundle(self.tmp)
        self.plist(bundle, "1.0.0")
        self.init_repo()
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "base")
        return bundle

    def test_ind010_fires_and_clears(self):
        bundle = self.setup_repo()
        (bundle / "Contents" / "Server Plugin" / "plugin.py").write_text(PLUGIN_OK + "\n# change\n")
        ctx = lint(bundle, "HEAD")
        self.assertIn("IND010", rules(ctx, "error"))
        self.plist(bundle, "1.0.1")
        self.assertNotIn("IND010", rules(lint(bundle, "HEAD")))

    def test_ind010_no_changes_is_clean(self):
        bundle = self.setup_repo()
        self.assertEqual(rules(lint(bundle, "HEAD")), [])

    def test_ind010_bad_ref_warns(self):
        bundle = self.setup_repo()
        ctx = lint(bundle, "no-such-ref")
        self.assertEqual([f.severity for f in ctx.findings if f.rule == "IND010"], ["warning"])
        self.assertTrue(ctx.skipped)

    def test_ind010_not_in_git_warns(self):
        with tempfile.TemporaryDirectory() as outside:
            bundle = make_bundle(outside)
            ctx = lint(bundle, "HEAD")
            self.assertTrue(any(f.rule == "IND010" and f.severity == "warning" for f in ctx.findings))

    # IND007 (needs --base)
    DEV1 = ('<Devices><Device type="custom" id="d1"><States><State id="a"/></States></Device></Devices>')
    DEV2 = ('<Devices><Device type="custom" id="d1"><States><State id="a"/><State id="b"/></States></Device></Devices>')
    DEV_NEW = (DEV2.replace("</Devices>", '<Device type="custom" id="d2"><States><State id="z"/></States></Device></Devices>')
               .replace("<State id=\"b\"/>", ""))

    def repo_with_devices(self, xml):
        bundle = make_bundle(self.tmp, PLUGIN_OK, {"Devices.xml": xml})
        self.plist(bundle, "1.0.0")
        self.init_repo()
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "base")
        return bundle

    def set_devices(self, bundle, xml):
        (bundle / "Contents" / "Server Plugin" / "Devices.xml").write_text(xml)

    def test_ind007_fires_for_new_state_on_existing_device(self):
        bundle = self.repo_with_devices(self.DEV1)
        self.set_devices(bundle, self.DEV2)
        found = [f for f in lint(bundle, "HEAD").findings if f.rule == "IND007"]
        self.assertEqual(len(found), 1)
        self.assertIn("'d1'", found[0].message)
        self.assertIn("b", found[0].message)
        self.assertEqual(found[0].severity, "warning")

    def test_ind007_clean_after_adding_call(self):
        bundle = self.repo_with_devices(self.DEV1)
        self.set_devices(bundle, self.DEV2)
        (bundle / "Contents" / "Server Plugin" / "plugin.py").write_text(
            plugin_with("    def deviceStartComm(self, dev):\n        dev.stateListOrDisplayStateIdChanged()\n"))
        self.assertNotIn("IND007", rules(lint(bundle, "HEAD")))

    def test_ind007_new_device_type_clean(self):
        bundle = self.repo_with_devices(self.DEV1)
        self.set_devices(bundle, self.DEV1.replace("</Devices>", '<Device type="custom" id="d2">'
                                                   '<States><State id="z"/></States></Device></Devices>'))
        self.assertNotIn("IND007", rules(lint(bundle, "HEAD")))

    def test_ind007_off_without_base(self):
        bundle = self.repo_with_devices(self.DEV1)
        self.set_devices(bundle, self.DEV2)
        self.assertNotIn("IND007", rules(lint(bundle)))

    def test_ind007_new_bundle_clean(self):
        bundle = self.repo_with_devices(self.DEV1)
        self.git("rm", "-q", "-r", "--cached", ".")
        self.git("commit", "-q", "-m", "empty")
        self.assertNotIn("IND007", rules(lint(bundle, "HEAD")))

    def test_ind007_unparseable_base_devices_warns(self):
        bundle = self.repo_with_devices("<Devices><broken></Devices>")
        self.set_devices(bundle, self.DEV2)
        ctx = lint(bundle, "HEAD")
        self.assertEqual([f.severity for f in ctx.findings if f.rule == "IND007"], ["warning"])
        self.assertTrue(any("IND007" in x for x in ctx.skipped))

    # IND010 path handling
    def test_ind010_only_server_plugin_path_with_space_changed(self):
        bundle = self.setup_repo()
        plugin = bundle / "Contents" / "Server Plugin" / "plugin.py"
        plugin.write_text(PLUGIN_OK + "\n# change\n")
        found = [f for f in lint(bundle, "HEAD").findings if f.rule == "IND010"]
        self.assertEqual(len(found), 1)
        self.assertIn("1 file(s)", found[0].message)

    def test_ind010_ignores_gitignored_files(self):
        bundle = self.setup_repo()
        (Path(self.tmp) / ".gitignore").write_text("__pycache__/\n.DS_Store\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "ignore")
        server = bundle / "Contents" / "Server Plugin"
        (server / "__pycache__").mkdir()
        (server / "__pycache__" / "plugin.cpython-313.pyc").write_text("x")
        (bundle / "Contents" / ".DS_Store").write_text("x")
        self.assertNotIn("IND010", rules(lint(bundle, "HEAD")))

    def test_ind010_info_plist_bump_only_is_clean(self):
        bundle = self.setup_repo()
        self.plist(bundle, "1.0.1")
        self.assertEqual(rules(lint(bundle, "HEAD")), [])

    def test_ind010_uses_merge_base(self):
        bundle = self.setup_repo()
        self.git("branch", "-M", "main")
        self.git("checkout", "-q", "-b", "feature")
        self.git("checkout", "-q", "main")
        self.plist(bundle, "1.0.1")  # base branch bumps after the branch point
        self.git("commit", "-q", "-am", "bump on main")
        self.git("checkout", "-q", "feature")
        (bundle / "Contents" / "Server Plugin" / "plugin.py").write_text(PLUGIN_OK + "\n# change\n")
        self.assertIn("IND010", rules(lint(bundle, "main"), "error"))

    def test_ind007_comment_or_string_does_not_count_as_call(self):
        bundle = self.repo_with_devices(self.DEV1)
        self.set_devices(bundle, self.DEV2)
        (bundle / "Contents" / "Server Plugin" / "plugin.py").write_text(
            plugin_with("    # TODO stateListOrDisplayStateIdChanged()\n"
                        "    NOTE = 'stateListOrDisplayStateIdChanged'\n"))
        self.assertIn("IND007", rules(lint(bundle, "HEAD")))

    def test_ind007_skips_when_a_module_cannot_be_parsed(self):
        bundle = self.repo_with_devices(self.DEV1)
        self.set_devices(bundle, self.DEV2)
        (bundle / "Contents" / "Server Plugin" / "broken.py").write_text("def x(:\n")
        ctx = lint(bundle, "HEAD")
        self.assertNotIn("IND007", rules(ctx))
        self.assertIn("IND007 (a Python file could not be parsed)", ctx.skipped)

    def test_ind010_no_merge_base_warns(self):
        bundle = self.setup_repo()
        self.git("branch", "-M", "main")
        self.git("checkout", "-q", "--orphan", "other")
        self.git("commit", "-q", "-m", "unrelated")
        ctx = lint(bundle, "main")
        found = [f for f in ctx.findings if f.rule == "IND010"]
        self.assertEqual([f.severity for f in found], ["warning"])
        self.assertIn("no merge-base", found[0].message)
        self.assertTrue(any("no merge-base" in x for x in ctx.skipped))
        self.assertIn("no merge-base", lp.build_parser().format_help().replace("\n", " ").replace("  ", " "))

    def test_ind010_git_timeout_is_skip_warning(self):
        bundle = self.setup_repo()
        with mock.patch.object(lp.subprocess, "run", side_effect=subprocess.TimeoutExpired("git", 60)):
            ctx = lint(bundle, "HEAD")
        self.assertEqual([f.severity for f in ctx.findings if f.rule == "IND010"], ["warning"])
        self.assertTrue(any("IND010" in x for x in ctx.skipped))

    def test_post_base_git_failure_is_skip_warning(self):
        bundle = self.repo_with_devices(self.DEV1)
        self.set_devices(bundle, self.DEV2)
        (bundle / "Contents" / "Server Plugin" / "plugin.py").write_text(PLUGIN_OK + "\n# change\n")
        with mock.patch.object(lp, "git_show_at_base", side_effect=lp.GitError("git show failed")):
            ctx = lint(bundle, "HEAD")
        for rule in ("IND007", "IND010"):
            self.assertEqual([f.severity for f in ctx.findings if f.rule == rule], ["warning"], rule)
            self.assertTrue(any(x.startswith(rule) for x in ctx.skipped), rule)

    def test_ind010_off_without_flag(self):
        bundle = self.setup_repo()
        (bundle / "Contents" / "Server Plugin" / "plugin.py").write_text(PLUGIN_OK + "\n# change\n")
        self.assertNotIn("IND010", rules(lint(bundle)))


class CliTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = self._tmp.name
        self.addCleanup(self._tmp.cleanup)

    def test_exit_clean(self):
        bundle = make_bundle(self.tmp)
        code, out, _ = run_cli(str(bundle))
        self.assertEqual(code, 0)
        self.assertIn("0 error(s), 0 warning(s)", out)

    def test_exit_error(self):
        bundle = make_bundle(self.tmp, PLUGIN_OK + "\nX = __file__\n")
        code, out, _ = run_cli(str(bundle))
        self.assertEqual(code, 1)
        self.assertRegex(out, r"plugin\.py:\d+: IND001 error .*\(docs/plugin-dev/gotchas\.md#__file__-is-not-defined\)")

    def test_strict_with_warnings_only(self):
        bundle = make_bundle(self.tmp, PLUGIN_OK, {"MenuItems.xml": "<MenuItems><MenuItem/></MenuItems>"})
        self.assertEqual(run_cli(str(bundle))[0], 0)
        self.assertEqual(run_cli(str(bundle), "--strict")[0], 1)

    def test_bundle_suffix_is_case_insensitive(self):
        direct = make_bundle(self.tmp, PLUGIN_OK + "\nX = __file__\n", name="Foo.IndigoPlugin")
        self.assertEqual(run_cli(str(direct))[0], 1)
        with tempfile.TemporaryDirectory() as other:
            make_bundle(Path(other) / "sub", name="Bar.INDIGOPLUGIN")
            code, out, _ = run_cli(other)
            self.assertEqual(code, 0)
            self.assertIn("1 bundle(s)", out)

    def test_no_bundle_found(self):
        code, _, err = run_cli(self.tmp)
        self.assertEqual(code, 2)
        self.assertIn("no .indigoPlugin bundle", err)

    def test_directory_search_and_json(self):
        make_bundle(Path(self.tmp) / "nested" / "deeper", PLUGIN_OK + "\nX = __file__\n")
        code, out, _ = run_cli(self.tmp, "--json")
        self.assertEqual(code, 1)
        data = json.loads(out)
        self.assertEqual(set(data), {"findings", "skipped", "summary"})
        self.assertEqual(set(data["findings"][0]), {"rule", "severity", "file", "line", "message", "doc"})
        self.assertEqual(data["findings"][0]["rule"], "IND001")
        self.assertEqual(data["summary"], {"errors": 1, "warnings": 0, "bundles": 1})

    def test_json_includes_skipped(self):
        bundle = make_bundle(self.tmp, "def broken(:\n")
        data = json.loads(run_cli(str(bundle), "--json")[1])
        self.assertTrue(data["skipped"])

    def test_unmatched_paths_exit_2_but_others_reported(self):
        good = make_bundle(self.tmp, PLUGIN_OK + "\nX = __file__\n")
        a_file = Path(self.tmp) / "notes.txt"
        a_file.write_text("x")
        code, out, err = run_cli(str(good), str(Path(self.tmp) / "missing"), str(a_file), "")
        self.assertEqual(code, 2)
        self.assertIn("IND001", out)
        for needle in ("missing", "notes.txt", "''"):
            self.assertIn(needle, err)

    def test_unreadable_directory_is_skipped_not_fatal(self):
        if os.geteuid() == 0:
            self.skipTest("root can read everything")
        root = Path(self.tmp) / "tree"
        make_bundle(root)
        locked = root / "locked"
        locked.mkdir()
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o755)
        code, out, _ = run_cli(str(root))
        self.assertEqual(code, 0)
        self.assertIn("unreadable directory", out)
        inner = make_bundle(Path(self.tmp) / "t2")
        inner_locked = inner / "Contents" / "Server Plugin" / "locked"
        inner_locked.mkdir()
        inner_locked.chmod(0)
        self.addCleanup(inner_locked.chmod, 0o755)
        self.assertTrue(any("unreadable directory" in x for x in lint(inner).skipped))


class DocsAndExamplesTests(unittest.TestCase):
    def test_doc_anchors_exist(self):
        def slug(heading):
            s = heading.strip().lower().replace("`", "")
            s = re.sub(r"[^\w\- ]", "", s)
            return s.replace(" ", "-")
        for rule, (_sev, doc, _title) in lp.RULES.items():
            path, _, anchor = doc.partition("#")
            page = REPO / path
            self.assertTrue(page.is_file(), f"{rule}: {path} missing")
            if anchor:
                heads = [slug(m.group(1)) for m in re.finditer(r"^#+ (.+)$", page.read_text(), re.M)]
                self.assertIn(anchor, heads, f"{rule}: anchor #{anchor} not a heading in {path}")

    def test_sdk_examples_have_zero_errors(self):
        examples = REPO / "sdk-examples"
        bundles = lp.find_bundles([examples])
        self.assertEqual(len(bundles), 16)
        for b in bundles:
            ctx = lint(b)
            errors = [f.as_text() for f in ctx.findings if f.severity == "error"]
            self.assertEqual(errors, [], b.name)


if __name__ == "__main__":
    unittest.main()
