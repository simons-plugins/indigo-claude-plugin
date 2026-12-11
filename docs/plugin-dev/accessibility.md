# Accessibility: barriers a plugin can put in front of its users

Some Indigo users rely on VoiceOver, the keyboard, zoom, or telling apart colours that look
alike to them. A plugin reaches those users through its configuration dialogs, its device states
and icons, and any web pages or images it serves. This page lists the ways a plugin can shut
them out, in the same four parts as [`gotchas.md`](gotchas.md):

- **Symptom**: what a user meets.
- **Cause**: why it happens.
- **Fix**: what to write instead.
- **Detect**: how to find it in a diff or a codebase.

The lint (`tools/lint_plugin.py`) checks the mechanical forms as rules IND012 to IND020. They are
all warnings: each is a likely barrier, not a crash, so read the code before reporting one. The
entries [without a rule](#needs-judgement) need a reviewer's judgement.

How VoiceOver reads an Indigo dialog (which text it treats as a control's name) has not been
measured. The entries below rest on what a sighted user sees as well, so they hold either way.

## Contents

- [Configuration dialogs](#configuration-dialogs)
- [HTML pages the plugin serves](#html-pages-the-plugin-serves)
- [Needs judgement](#needs-judgement)

---

## Configuration dialogs

### A control with no label

Lint rule IND012.

- **Symptom**: a text field, menu, list, checkbox or colour picker with nothing next to it. A
  sighted user guesses from the layout; a VoiceOver user hears "text field" and no more.
- **Cause**: the `Field` has no `<Label>`, or an empty one (`<Label/>`, `<Label>:</Label>`). A
  `type="label"` field placed above it is separate text, and is not tied to the control.
- **Fix**: give every visible control a short `<Label>`. A checkbox may use its `<Description>`
  instead, because that text sits next to the box. Put long help in a `type="label"` field below
  the control (see [`concepts/configui.md`](concepts/configui.md)).
- **Detect**: a `Field` of type `textfield`, `menu`, `list`, `checkbox` or `colorpicker` whose
  `<Label>` has no letters or digits. Fields with `hidden="true"` are skipped. So are
  those with `hidden="yes"`, which the reference does not list but an SDK example uses.

### A button whose title is only a symbol

Lint rule IND013.

- **Symptom**: a button titled `↻`, `…`, `+` or `>>`. VoiceOver reads the symbol's name ("clockwise
  open circle arrow") or nothing, and the purpose is a guess for everyone.
- **Cause**: the button's `<Title>` is its only name.
- **Fix**: use words: `Refresh`, `More…`, `Add Device`.
- **Detect**: a `type="button"` field whose `<Title>` has no letters or digits.

### Text that points at a colour

Lint rule IND014. It also checks the visible text of HTML pages.

- **Symptom**: "Fields shown in red are required", "the status dot turns green when connected",
  "colour-coded by zone". A colour-blind user cannot tell red from green; VoiceOver does not
  announce colour at all.
- **Cause**: the instruction, or the thing it describes, uses colour as the only signal.
  `fontColor` on a label field (`red`, `orange`, `green`, `blue`) has the same problem when the
  colour is the point.
- **Fix**: say it in words, and change the thing described to carry a word or shape as well:
  "Required", "Connected", a ✓ or ✕, a legend with labels.
- **Detect**: dialog text (`Label`, `Description`, `Title`, `tooltip`) and HTML text that says
  "shown in red", "turns green", "red items", "colour-coded" and similar. `Name` and `Option` are
  left out because they hold the names of things, such as a TV remote's "Red button". The lint
  matches phrases, not meaning, so a device name such as "Red Lamp" is not matched, and a
  sentence that does depend on colour without those words is missed.

### Validation errors shown only in red

Lint rule IND015. From `reference/canonical/plugin-dev/reference/xml/configui/validation.md`.

- **Symptom**: the user clicks Save and nothing seems to happen. A sighted user may notice a red
  field; a colour-blind or VoiceOver user may not. The message itself is in a tooltip on the
  field's label, which appears only on mouse hover.
- **Cause**: when a `validate…ConfigUi` method returns an errors dict, Indigo "will turn each
  field with an error red and add a tooltip to the label part of the field". Only the
  `showAlertText` key puts the message in a sheet that everyone sees and VoiceOver reads.
- **Fix**: whenever the errors dict is not empty, add `errors_dict["showAlertText"]` with a
  sentence naming each field and what is wrong with it.

  ```python
  if errors_dict:
      errors_dict["showAlertText"] = "Port must be a number from 1 to 65535."
      return False, values_dict, errors_dict
  ```

- **Detect**: a `validate…ConfigUi` method that returns a three-item tuple and never sets
  `showAlertText`. The lint judges only an errors dict whose every key it can see. It cannot see
  them all when the dict comes from a helper, is passed to one, or is filled by a method call
  (`errors.update(…)`) or by a key held in a variable, other than the variable of a loop over
  literal values. It lists those methods under "checks skipped": read the code that fills the dict.

---

## HTML pages the plugin serves

These apply to every `.html` or `.htm` file in the bundle outside `Contents/Packages`: pages under
`Resources/static/`, Jinja2 templates under `Resources/templates/`, and help pages. Users open them
on phones and tablets as often as on a Mac.

In a template, the lint still checks a tag that contains template syntax (`{{`, `{%`, `<%`,
`${`): an `<img src="{{ url }}">` has no `alt` whatever the URL is. Where the template could supply what looks
missing (`<img {{ attrs }}>`), it reports the rule and line under "checks skipped" instead. Check those
by hand.

### An image with no alt attribute

Lint rule IND016.

- **Symptom**: VoiceOver reads the image's file name ("test dot png"), or "image".
- **Cause**: `<img>`, `<area>` or `<input type="image">` without `alt`.
- **Fix**: `alt="Living room temperature graph"` for an image that carries information;
  `alt=""` for one that is decoration, so it is skipped.
- **Detect**: one of those tags with no `alt` attribute, no `aria-label` or `title`, no
  `aria-hidden="true"` or `hidden`, and no `role="presentation"`.

### A control or link with no name

Lint rule IND017.

- **Symptom**: VoiceOver says "button", "link" or "edit text" with nothing after it. Icon-only
  buttons (a ⏻ or an SVG) are the common case.
- **Cause**: a `<button>` or `<a href>` with no words in it (nothing, or only a symbol such as
  `↑`), no image `alt` text and no `aria-label`; an
  `<input>`, `<select>` or `<textarea>` with no `<label>`, `aria-label`, `aria-labelledby` or
  `title`. A `placeholder` disappears when the user types and is not a label.
- **Fix**: give the control text, or `aria-label="Turn off Kitchen Light"`. For a form field, use
  `<label for="port">Port</label><input id="port">`, or wrap the field in its `<label>`.
- **Detect**: as above. A control with `hidden` or `aria-hidden="true"` is skipped. A label that
  comes from script at run time is not seen.

### A page with no language

Lint rule IND018.

- **Symptom**: VoiceOver reads an English page with the voice and pronunciation of the user's
  system language.
- **Cause**: `<html>` has no `lang` attribute.
- **Fix**: `<html lang="en">`, or the page's actual language.
- **Detect**: the first `<html>` tag has no `lang`. The rule does not apply
  to a template fragment with no `<html>` tag, so nothing is reported for one.

### A viewport that blocks zoom

Lint rule IND019.

- **Symptom**: on a phone, pinch to zoom does nothing, so a user with low vision cannot enlarge a
  dashboard's small text.
- **Cause**: `<meta name="viewport">` with `user-scalable=no` (or `0`), or `maximum-scale` below
  2. Pages need to work at 200% zoom.
- **Fix**: `<meta name="viewport" content="width=device-width, initial-scale=1">`.
- **Detect**: those values in the viewport `content`.

### A click handler the keyboard cannot reach

Lint rule IND020.

- **Symptom**: a tile or row that works with a mouse or a tap does nothing for a keyboard or
  Switch Control user, and VoiceOver does not announce it as something that can be pressed.
- **Cause**: `onclick` on a `<div>`, `<span>`, `<td>`, `<img>` or an `<a>` with no `href`. These
  cannot take keyboard focus and have no role.
- **Fix**: use a `<button>`. If that is not possible, add `role="button"`, `tabindex="0"` and a
  key handler for Enter and Space.
- **Detect**: an inline `onclick` on an element that is not focusable, without both `role` and
  `tabindex`, and with no link, button or other focusable element inside it. Handlers attached from script
  (`addEventListener`) are not seen by the lint, so check them by hand.

---

## Needs judgement

No lint rule covers these. Check them when the change touches the area.

### Device state icons that differ only by colour

`reference/canonical/scripting/reference/devices/base-class.md` describes several state images by
colour alone: `SensorOn` is a green circle, `SensorTripped` a red circle and `SensorOff` a gray
one; `Locked` is a green lock and `Unlocked` a red lock. When a plugin picks one of these with
`updateStateImageOnServer`, the icon cannot be the only place the state is shown. Check that the
device's display state (`UiDisplayStateId` in `Devices.xml`) has text that says the same thing,
and that the `uiValue` passed with it is not empty or a lone symbol.

### Charts and images the plugin draws

For a plugin that draws charts (matplotlib or similar) or status images:

- Are lines or series told apart by colour alone? Add markers, line styles or direct labels.
- Is red against green used to mean bad against good? Use a colour-blind-safe palette, and a
  shape or text as well.
- Is there text in the image (title, axis labels, legend) at a size that can be read?
- Where the image is shown in a page, does it have `alt` text that gives the reading, not
  "chart"?

### Colour and contrast in a page's CSS

- Is ordinary text at least 4.5:1 against its background (3:1 for large text and for the edges
  of controls)? A grey on a dark dashboard is the usual failure.
- Does the page remove the focus ring (`outline: none`, `outline: 0`) without a `:focus-visible`
  style in its place?
- Does a status that changes colour also change its text or icon?

### Content that changes by itself

- Does a page that refreshes values by script announce changes that matter, for example with an
  `aria-live="polite"` region for alarms or errors?
- Does it move focus, or reload the page, while the user is reading or typing?

### Text that only some users can reach

- Is a field's purpose explained only in its `tooltip`? Tooltips need a mouse, and the canonical
  reference notes that a disabled text field or menu does not show its tooltip at all. Put
  needed help in a `type="label"` field.
- Is important text set in `fontSize="mini"`, or in `fontColor="darkgray"` where it is needed to
  use the dialog?
- Does a log message rely on an emoji or symbol alone ("✅", "⚠️") to say whether something
  worked? Put the word in as well.
