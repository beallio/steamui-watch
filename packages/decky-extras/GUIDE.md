# Build with `@beallio/decky-extras`

This guide shows how to add `@beallio/decky-extras` to a Decky plugin and gives examples of what you can build with it. For the API reference, update rules and limits, see the [package README](README.md).

The package gives your plugin two things that the public `@decky/ui` API does not export:

- **Steam components** (`extras.<Name>`, `findExtra`): native controls such as a segmented radio group, a toggle row, a slider with fixed values, PIN and password inputs, dialog button rows and a warning box.
- **Steam values** (`findSteamValue`): Steam functions and objects, for example the router history store.

Your plugin bundles the package. It works with the standard Decky Loader and official `@decky/ui`; it does not need a custom loader.

## 1. Add the package

Start from a normal Decky plugin (for example the [decky-plugin-template](https://github.com/SteamDeckHomebrew/decky-plugin-template)) that builds with `@decky/rollup`. Then add the package:

```sh
npm install https://github.com/beallio/steamui-watch/releases/download/decky-extras-v0.8.0/beallio-decky-extras-0.8.0.tgz
```

Do not change the Rollup setup. `@decky/rollup` already maps `react` to Steam's React and `@decky/ui` to the loader's library, and it bundles this package into your `dist/index.js`.

## 2. A first panel

```tsx
import { definePlugin } from "@decky/api";
import { PanelSection, PanelSectionRow, staticClasses } from "@decky/ui";
import { useState } from "react";
import { extras, stopExtrasUpdates } from "@beallio/decky-extras";

const { RadioGroup, RadioButton, ToggleRow } = extras;

function Content() {
  const [quality, setQuality] = useState("mid");
  const [enabled, setEnabled] = useState(true);
  return (
    <PanelSection title="Settings">
      <PanelSectionRow>
        <RadioGroup value={quality} onChange={setQuality}>
          <RadioButton value="low">Low</RadioButton>
          <RadioButton value="mid">Mid</RadioButton>
          <RadioButton value="high">High</RadioButton>
        </RadioGroup>
      </PanelSectionRow>
      <PanelSectionRow>
        <ToggleRow label="Enabled" value={enabled} onChange={setEnabled} />
      </PanelSectionRow>
    </PanelSection>
  );
}

export default definePlugin(() => ({
  name: "My Plugin",
  titleView: <div className={staticClasses.Title}>My Plugin</div>,
  content: <Content />,
  icon: <span>MP</span>,
  onDismount() {
    stopExtrasUpdates();
  },
}));
```

Each wrapper renders nothing when its component is not found in the running Steam build, and it writes one warning to the console. Always call `stopExtrasUpdates()` when the plugin unloads.

## 3. Examples of what to build

The props below are the ones the package's checks render with. Steam does not document these components: test your controls in Gaming Mode, and read the [observed props reference](https://github.com/beallio/steamui-watch/tree/finder-data/props) for more names.

### Steam icons

`SteamIcon` renders a named icon from the running Steam client. Set `size` in pixels and pass `direction` for a directional icon.

```tsx
import { IconBrowser, SteamIcon } from "@beallio/decky-extras";

function SteamIconExample() {
  return (
    <div>
      <SteamIcon name="Arrow" direction="right" size={24} />
      <IconBrowser />
    </div>
  );
}
```

`IconBrowser` searches the available names. Select a cell (A button or click) to copy its snippet, for example `<SteamIcon name="Clock" />`, to the clipboard; the snippet also stays visible under the grid. Put it on a plugin page or a debug panel to find an icon name; directional icons appear once per direction. Without `size`, `SteamIcon` is `1em` square, so it follows the text size.

### Settings panel with native controls

Use Steam's own controls instead of drawing your own, so your panel looks and moves like the rest of the Quick Access menu.

```tsx
const { DiscreteSlider, LabelValueField, WarningBox, LoadingThrobber } = extras;

<DiscreteSlider label="Frame limit" rValues={[15, 30, 40, 60]} value={fps} onChange={setFps} showValue />
<LabelValueField label="Status">{connected ? "Connected" : "Offline"}</LabelValueField>
{error && <WarningBox type="Warning" body={error} />}
{loading && <LoadingThrobber size="medium" />}
```

`DiscreteSlider` only stops on the values in `rValues`, which suits presets such as frame limits, power levels or refresh intervals.

### Sign-in and pairing forms

```tsx
const { PinInput, SegmentedCharacterInput, PasswordInput, TextArea } = extras;

<PinInput digits={4} value={pin} onChange={setPin} />                    // device pairing code
<SegmentedCharacterInput length={5} value={code} onChange={setCode} />   // one box per character
<PasswordInput value={apiKey} onChange={setApiKey} />                     // API key with show/hide
<TextArea value={notes} onChange={setNotes} />                            // notes that grow
```

On current Steam clients, `PinInput` can also label the Enter key of Steam's on-screen keyboard and run your action when the user presses it:

```tsx
import { useState } from "react";
import { DialogButton } from "@decky/ui";
import { extras } from "@beallio/decky-extras";

const { PinInput } = extras;

function PairingForm({ pair }: { pair: (pin: string) => void }) {
  const [pin, setPin] = useState("");
  const ready = pin.length === 4;
  const submit = () => {
    if (ready) pair(pin);
  };
  return <>
    <PinInput digits={4} value={pin} onChange={setPin} validateDigit={(digit: string) => /^\d$/.test(digit)}
      onEnterKeyPress={submit} strEnterKeyLabel="Pair" />
    <DialogButton disabled={!ready} onClick={submit}>Pair</DialogButton>
  </>;
}
```

- Without `validateDigit`, `PinInput` also accepts letters.
- Steam calls `onEnterKeyPress` for an incomplete PIN too, so check the length.
- Keep the button. The Enter key of a hardware keyboard does not call `onEnterKeyPress`, and older Steam clients ignore both keyboard props.
- The on-screen keyboard stays open after `onEnterKeyPress`.

### Dialogs and confirmations

Inside a modal (for example one opened with `showModal` from `@decky/ui`), use Steam's button rows so the buttons match Steam's dialogs:

```tsx
const { DialogTwoButton, StackedConfirmButtons } = extras;

<DialogTwoButton strOKText="Delete" strCancelText="Keep" onOK={remove} onCancel={closeModal} />
<StackedConfirmButtons strPrimaryButtonText="Continue" strCancelButtonText="Cancel" onPrimary={next} onCancel={closeModal} />
```

### Panels that follow the current Steam page

`RouterHistoryStore` is Steam's routing store. Its `m_history` object is the history that Steam's router uses, so a plugin can react when the user opens another page, for example to show options for the game page that is open:

```tsx
import { useEffect, useState } from "react";
import { findSteamValue } from "@beallio/decky-extras";

type Location = { pathname?: string };
type History = { location?: Location; listen?: (cb: (location: Location) => void) => () => void };

function useSteamPath() {
  const history = (findSteamValue("RouterHistoryStore") as { m_history?: History } | null)?.m_history;
  const [path, setPath] = useState(history?.location?.pathname ?? "");
  useEffect(() => history?.listen?.((location) => setPath(location.pathname ?? "")), [history]);
  return path;
}

function GameOptions() {
  const appId = useSteamPath().match(/^\/library\/app\/(\d+)/)?.[1];
  return appId ? <div>Options for app {appId}</div> : <div>Open a game page to see its options.</div>;
}
```

`listen` returns a function that stops listening; returning it from `useEffect` removes the listener when the panel closes. Steam can call the listener more than once for one page change.

### A sortable list

`ListHeader` and `DetailRow` build a list in the style of Steam's storage lists, for example saved games or downloads:

```tsx
import { useMemo, useState } from "react";
import { DialogButton } from "@decky/ui";
import { DetailRow, ListHeader, SteamIcon } from "@beallio/decky-extras";

type Save = { name: string; author: string; date: string };

function SaveList({ saves, restore }: { saves: Save[]; restore: (save: Save) => void }) {
  const [sort, setSort] = useState<"date" | "name">("date");
  const [descending, setDescending] = useState(true);
  const sorted = useMemo(() => [...saves].sort((a, b) => (descending ? -1 : 1) * a[sort].localeCompare(b[sort])), [saves, sort, descending]);
  return <>
    <ListHeader label="Saves" count={saves.length}
      sortOptions={[{ label: "Date", value: "date" }, { label: "Name", value: "name" }]}
      sort={sort} onSortChange={setSort} descending={descending} onDescendingChange={setDescending} />
    {sorted.map((save) => (
      <DetailRow key={save.name} title={save.name}
        details={[{ icon: "User", text: save.author }, { icon: "Clock", text: save.date }]}
        value={sort === "date" ? save.date : save.name}
        actions={<DialogButton onClick={() => restore(save)}><SteamIcon name="Download" size={18} /></DialogButton>} />
    ))}
  </>;
}
```

Pressing A on the sort selector moves to the next option; the arrow button switches the direction.

### Fallbacks for missing controls

A Steam update can remove or change a component. Use `findExtra` when you want your own fallback instead of an empty space:

```tsx
import { findExtra } from "@beallio/decky-extras";
import { ToggleField } from "@decky/ui";

function EnabledToggle(props: { value: boolean; onChange: (value: boolean) => void }) {
  // Look it up on each render: a later definitions update can then supply a control that was missing.
  const ToggleRow = findExtra("ToggleRow");
  return ToggleRow
    ? <ToggleRow label="Enabled" value={props.value} onChange={props.onChange} />
    : <ToggleField label="Enabled" checked={props.value} onChange={props.onChange} />;
}
```

Call `findExtra` inside the component, not once at module level: a value stored when the plugin loads never changes. `findExtra` is a quick lookup, so calling it on each render costs little.

`findSteamValue` returns `null` in the same cases. Check the result and its fields before you use them.

### Low-level: Steam's toast component

`findSteamValue("ValveToastRenderer")` returns the function component that draws a group of Steam notification toasts (props `group` and `location`). Decky Loader already patches it to draw Decky toasts. To show a toast, use `toaster` from `@decky/api`. Use this value only to read or render Steam's toast drawing; do not patch it again.

## 4. Test in Gaming Mode

1. Build the plugin (`npm run build`) and make a ZIP that contains one folder named after the plugin, with `plugin.json`, `package.json` and `dist/index.js`.
2. Install it with Decky's **Settings → Developer → Install Plugin from ZIP File**.
3. Open the plugin in the Quick Access menu. Check that each control draws, takes controller focus and changes state, and that no "unavailable or ambiguous" warnings appear in the console.
4. Test on both Steam Stable and Steam Beta if you can. Some components are found on only one of them. For example, `CalloutMessage` is not found on Beta clients that use ES modules.

## Verified example

On 2026-11-23 a test plugin built this way with package 0.4.0 ran in Gaming Mode on a SteamOS VM (Steam Beta 1795048523, ES modules, Decky Loader with `@decky/ui` 5). Results:

- 35 of 36 extras were found; `CalloutMessage` was missing, as expected on Beta.
- `RadioGroup`, `ToggleRow`, `TextButton`, `DiscreteSlider`, `LabelValueField`, `WarningBox`, `LoadingThrobber` and `DialogHBar` drew in the Quick Access menu. Clicks changed the radio choice, the toggle and a click counter.
- `RouterHistoryStore.m_history.listen` reported each page change while the panel was open.
- The package downloaded `decky-extras-v2.json` (HTTP 200), and unloading the plugin ran `stopExtrasUpdates`.

That test did not cover Steam Stable, a physical Deck, controller navigation inside the controls, or a visual check of the drawing.

On the same VM, a second test plugin with the package 0.5.0 build ran the icon API in Gaming Mode:

- `SteamIcon` drew `Clock` at 24 px, `Settings` at 16 px (the `1em` default), and `Arrow` (`direction="right"`) at 24 px. A missing name and `FrameControllerPairing` without `controllerProps` drew their fallbacks.
- `IconBrowser` drew all 493 names (508 SVGs). With the controller D-pad, focus moved from the search field into the grid cells, and the A button selected a cell: it showed `<SteamIcon name="Accelerometer" />` and called `onSelect` once.
- With the A button, the snippet was copied: the browser showed "Copied", and pasting with Ctrl+V into a text field gave `<SteamIcon name="Accelerometer" />`. The Clipboard API alone failed there ("Document is not focused"), so the package copies the way Steam's own copy commands do.
- Typing `carat` in the search field left 8 cells: `Carat` and `DoubleCarat` in four directions.
- The console had no errors from the plugin; the only warning was the expected one for the missing name.
- A `SteamIcon` worked as the plugin's icon in the Decky plugin list.

That test also did not cover Steam Stable, a physical Deck, or a visual check of the drawing.

A third test plugin, with the package 0.6.0 build, checked the patterns in the Quick Access menu on the same VM:

- `ListHeader` drew the label, count, rule, sort selector and direction button; its controls showed the focus ring under the D-pad.
- The A button on the sort selector changed the sort from Date to Name, and on the direction button reversed the list order. A first build that opened Steam's context menu lost the choice: the menu opened in Steam's main window and the Quick Access menu unmounted the plugin. The selector now cycles instead.
- `DetailRow` drew the title, the details line with `User` and `Clock` icons, the value column and two icon buttons. Moving down from the direction button reached the first row's right-hand button, and A ran its action.
- `SortByGeneric` ignores its width props; `SteamIcon` now sizes the drawn `<svg>` directly, and it measured 16 px.
- A click on an `IconBrowser` cell called `onSelect` once.

That test did not cover Steam Stable, a physical Deck, or a visual check of the drawing.

On 2026-12-30 the `PairingForm` example ran in a Steam dialog in Gaming Mode on the same VM, this time on Steam Stable 1797911173, with the package 0.7.1 source and a virtual controller:

- The Enter key of Steam's on-screen keyboard showed the label. With 2 digits it did not call `pair`; with 4 digits it called `pair` once, and the keyboard stayed open.
- `validateDigit` rejected a letter. Without it, the letter was accepted.
- After B closed the keyboard, D-pad down reached the Pair button, and A called `pair`.
- A simulated hardware Enter key did not call `onEnterKeyPress`.

That test did not cover the Quick Access menu, Steam Beta, or a physical Deck.

On the same day, a test plugin built with `@decky/rollup` from the package 0.8.0 build ran in the Quick Access menu on the same VM and Steam version. It was installed from a ZIP and uninstalled afterwards:

- `RadioGroup`, `ToggleRow`, the sort selector of `ListHeader`, the `DetailRow` button and a plain `Focusable` styled with `tokens` all responded to the virtual controller, and the `tokens` focus ring was drawn.
- `findSteamValue("RouterHistoryStore")` followed a page change, and `refreshExtras()` downloaded the definitions (HTTP 200).
- Uninstalling the plugin ran its unload hook.

That test did not cover Steam Beta or a physical Deck.
