# `@beallio/decky-extras`

This package provides stable React wrappers for selected Steam UI components that are not exported by name from the public `@decky/ui` API, plus selected Steam functions and objects. It uses Steam's module map and a small, validated finder manifest; it does not evaluate downloaded code or depend on fork-only APIs.

New to the package? Read the [guide with examples of what to build](https://github.com/beallio/steamui-watch/blob/main/packages/decky-extras/GUIDE.md).

## Install in a plugin

Install the immutable package tarball as a dependency (no npm login is required):

```sh
npm install https://github.com/beallio/steamui-watch/releases/download/decky-extras-v0.8.0/beallio-decky-extras-0.8.0.tgz
```

Keep `react` and `@decky/ui` as the plugin's runtime peers. The standard Decky Rollup setup maps `react` to Steam's `SP_REACT` and `@decky/ui` to the installed Decky frontend library; bundle `@beallio/decky-extras` itself into the plugin. The supported minimum is official `@decky/ui` 4.15.1 (public `createModuleMapping`) and React 16.8 (hooks and `forwardRef`); `@decky/ui` 5.x also works. On Steam ES-module clients, the package uses `createScopeMapping` when available; official 4.x clients fall back to `createModuleMapping`. Finder text atoms support both quote styles used in Steam bundles. The package does not import a bundled copy of either peer.

Use a wrapper where an extra is needed:

```tsx
import { useState } from "react";
import { extras } from "@beallio/decky-extras";

const { RadioGroup, RadioButton } = extras;

export function Choice() {
  const [value, setValue] = useState("a");
  return <RadioGroup value={value} onChange={setValue}>
    <RadioButton value="a">First</RadioButton>
    <RadioButton value="b">Second</RadioButton>
  </RadioGroup>;
}
```

The wrapper has stable identity, forwards props and `ref`, and renders nothing if the finder has no unique match. It subscribes while mounted, so a later successful definition download can resolve a missing component and re-render the wrapper. Missing or ambiguous results are warned once per component name.

For an explicit fallback, `findExtra(name)` returns the raw matched Steam component or `null` and starts a refresh if one is due:

```tsx
import { findExtra } from "@beallio/decky-extras";

const RadioGroup = findExtra("RadioGroup") ?? MyRadioGroupFallback;
```

This is a snapshot, not a reactive wrapper. Call `refreshExtras()` and then `findExtra()` again if an imperative consumer needs to observe a later recovery. `refreshExtras(): Promise<boolean>` forces a request and returns `true` for a valid, current response (including no change), or `false` on HTTP, parsing, size, revision, or network failure.

Call `stopExtrasUpdates()` from the plugin's unload hook. Automatic retry/hourly refresh timers exist only while one or more `extras` wrappers are mounted; unmounting the last wrapper stops the timer. A one-off `findExtra` still performs its due request but does not keep a background timer alive.

Import `stopExtrasUpdates` from the same package and call it from the plugin unload callback:

```ts
onDismount() {
  stopExtrasUpdates();
}
```

### Steam functions and objects

Some entries are not components but Steam functions, classes or objects, such as stores. `findSteamValue(name)` returns the one matched value or `null`, and starts a refresh if one is due:

```ts
import { findSteamValue } from "@beallio/decky-extras";

const history = findSteamValue("RouterHistoryStore") as { m_history?: unknown } | null;
```

The result is `unknown`: cast it to the shape your plugin needs and check it before use. Objects and functions are Steam's live values, so their fields change as Steam runs. Numbers and strings are never offered, because on ES-module clients they would be copies taken when the loader started. Like `findExtra`, this is a snapshot; call it again after `refreshExtras()`.

### Steam icons

`findSteamIcon(name)` returns the Steam icon component or `null`. `steamIconNames()` returns the sorted names in the active registry.

Use `SteamIcon` to render an icon. `size` sets the icon's width and height in pixels; without it the icon is `1em` square, so it follows the text size (most Steam icons have no size of their own and would fill their container). Some Steam icons, such as `SortByGeneric`, fix their own size, so `SteamIcon` also sets the size on the drawn `<svg>` through a wrapping `<span>`. The wrapper passes other props to the Steam component. The icons come from the `SteamIcons` extra (`findSteamValue("SteamIcons")`), or from `@decky/ui`'s `IconsModule` if that extra is missing.

```tsx
import { SteamIcon } from "@beallio/decky-extras";

<SteamIcon name="Clock" size={24} fallback={<span>Clock is not available</span>} />
<SteamIcon name="Arrow" direction="right" size={24} />
```

Some names may be missing on a Steam build. A missing name warns once and renders `fallback`, or nothing when no fallback is set. Directional icons default to `direction="up"`. `FrameControllerPairing` needs `controllerProps.role`; it renders the fallback when this prop is missing.

`IconBrowser` filters names without regard to case. Its cells support gamepad focus and click. When a user selects a cell, it shows the snippet as text, copies it to the clipboard, shows "Copied" or "Not copied: select the text", and calls optional `onSelect(name, snippet)`. In Steam it copies the way Steam's own copy commands do (`SteamClient.Browser.NotifyUserActivation` and `execCommand("copy")`), because the Clipboard API refuses to write while gamepad navigation has no DOM focus.

Icon names may be missing on a Steam build, and Stable glyphs may differ from Beta glyphs. The package does not contain Valve SVG paths, CSS, or images; icons render from the user's Steam client.

### Patterns

Patterns are small layouts built from the parts above and from public `@decky/ui` components. Their API belongs to this package and follows semver.

`ListHeader` is a list header in the style of Steam's storage lists: a label and count, a rule, a sort selector, and a sort-direction button.

```tsx
import { ListHeader } from "@beallio/decky-extras";

<ListHeader label="Saves" count={saves.length}
  sortOptions={[{ label: "Date", value: "date" }, { label: "Name", value: "name" }]}
  sort={sort} onSortChange={setSort} descending={descending} onDescendingChange={setDescending} />
```

Activating the sort selector moves to the next option. It does not open Steam's context menu: from the Quick Access menu that menu opens in Steam's main window, which hides the Quick Access menu and unmounts the plugin, so the choice would be lost with the component's state. Both controls are controlled: the selector appears only with `sortOptions`, `sort` and `onSortChange`, and the direction button only with `descending` and `onDescendingChange`. `onSortChange` uses TypeScript's `NoInfer` (TypeScript 5.4 or newer), so a `useState` setter for a string union fits.

`DetailRow` is a list row with a title, a details line, an optional value column and action buttons:

```tsx
import { DetailRow, SteamIcon } from "@beallio/decky-extras";
import { DialogButton } from "@decky/ui";

<DetailRow title={save.name}
  details={[{ icon: "User", text: save.author }, { icon: "Clock", text: save.date }]}
  value={save.date}
  actions={<DialogButton onClick={() => restore(save)}><SteamIcon name="Download" size={18} /></DialogButton>} />
```

Each details item can name a Steam icon. The actions sit in one gamepad group: moving down from a column keeps the controller near the same horizontal position. Header controls show a white focus ring.

### Design tokens

`tokens` holds the colors, text styles and focus ring that the patterns use, so your own layouts can match them:

- `tokens.color`: `textPrimary`, `textBody`, `textSecondary` and `divider`. The text colors use Steam's CSS variables (`--gpSystem…`) where they are set, and otherwise fixed Steam greys. Steam Stable 1797911173 did not set these variables in Gaming Mode, so it showed the fixed colors.
- `tokens.text`: `title` and `caps`, as React style objects without a color.
- `tokens.focusRing`: a `className` and its `css` rule. A plain `Focusable` shows no focus ring of its own. Render the rule once in a `<style>`, and pass the class as `focusClassName`.

```tsx
import { tokens } from "@beallio/decky-extras";
import { Focusable } from "@decky/ui";

<>
  <style>{tokens.focusRing.css}</style>
  <Focusable focusClassName={tokens.focusRing.className} onActivate={open}>
    <div style={{ ...tokens.text.title, color: tokens.color.textPrimary }}>Cloud saves</div>
    <div style={{ ...tokens.text.caps, color: tokens.color.textSecondary }}>3 files</div>
  </Focusable>
</>
```

The names follow semver. Read the values, but do not change them: the patterns use the same object.

### Steam CSS class candidates

Plugins that style or query Steam's hashed CSS classes can resolve active class names directly from Steam's loaded `/css/` stylesheets without depending on CSS Loader:

```ts
import { createCssClassesRuntime } from "@beallio/decky-extras";

const cssClasses = createCssClassesRuntime({
  // Optional offline baseline in schema-1 decky-css-classes.json format:
  // bundled: myBundledCssClasses,
});
await cssClasses.refresh();
const sectionClass = cssClasses.get("appdetailsachievementssection.AchievementsSection");
// Call cssClasses.dispose() on plugin unload.
```

`createCssClassesRuntime` fetches `https://beallio.github.io/steamui-watch/decky-css-classes.json` with `cache: "no-cache"`, validates schema 1 and strict CSS identifiers (`64 KiB` cap, monotonic `revision`), caches to `localStorage`, and matches candidates against active Steam `/css/` stylesheets via `selectActiveCssClasses` (cross-window safe, recursively inspects nested `@media`/`@layer` rules, and omits unmatched keys rather than returning stale hashes).

## Definitions and cache

The package ships with the canonical finder definitions in its bundle and fetches newer data from:

`https://beallio.github.io/steamui-watch/decky-extras-v2.json`

Packages before 0.4.0 read `decky-extras.json`, which keeps the older format and lists components only.

The request is deferred until the first wrapper mount, `findExtra` or `findSteamValue` call, or explicit `refreshExtras` call, so importing the package does not block plugin startup. Steam's modules are searched for each extra when a plugin first asks for it, not for all extras at once. Each response must be successful, readable within 10 seconds, no larger than 64 KiB, valid UTF-8 JSON, and valid schema-2 finder data before it can change the in-memory definitions or `localStorage` cache. The browser request uses `cache: "no-cache"`: Steam's browser then sends the stored ETag (`If-None-Match`), GitHub Pages answers `304 Not Modified` when the feed is unchanged, and the browser gives the package its cached copy. On the SteamOS VM such a check moved about 150 bytes instead of the 9 KB file. The package does not send `If-None-Match` itself: from Steam's page origin that header needs a CORS preflight, which GitHub Pages rejects with HTTP 405, and Pages does not let scripts read the `ETag` header.

Validated downloaded definitions are cached in localStorage. If storage is blocked, unavailable, full, or malformed, the package continues with the bundled or in-memory definitions. On startup it uses only a cache revision newer than the bundle. Older downloads never replace newer definitions; a changed payload must increment `revision`, even if the change is only a finder correction. Failed requests retain the last-good definitions, retry after one minute while wrappers are mounted, and retry hourly after success while mounted. Definitions are data only: clauses combine with AND and each clause's fixed `text`/`member`/`binding`/`key` atoms (or their `not` forms) combine with OR; downloads cannot provide regexes or executable code. An update that changes the kind of a name the package was built with (for example, component to object) is rejected.

If a downloaded update makes a working finder missing or ambiguous, the entire update is rejected before it replaces the cache. The previous definitions stay usable across plugin reloads. A component that never uniquely matched remains unavailable.

Runtime implementation changes require a new package version and immutable release asset. Finder-only changes require a monotonic manifest revision and can be picked up by already installed packages.

## Observed props

The daily check generates a [versioned reference for all extra components](https://github.com/beallio/steamui-watch/tree/finder-data/props). It lists prop names read by Steam and followed through supported component wrappers, plus analysis limits. The same JSON and Markdown files are in the `decky-extra-props` artifact on [Watch Decky finders runs](https://github.com/beallio/steamui-watch/actions/workflows/decky-watch.yml).

This is a starting point for plugin authors, not TypeScript declarations or a complete API contract. Types, requiredness, defaults, and meanings remain unknown; dynamic code and custom wrappers can hide more props. Added or removed observed names produce a review issue. Check affected controls in Gaming Mode before changing a plugin.

To generate the reference locally, see [prop discovery in the developer guide](../../DEVELOPER.md#discover-and-watch-extra-component-props).

## Compatibility limits

Steam components are internal, version-dependent implementations. A finder must identify exactly one distinct Steam object; zero or multiple matches are exposed as unavailable, never guessed. The generated declarations use the exact component-name union but intentionally accept open props as `unknown`: this package does not promise undocumented Steam prop names, callback types, or compatibility across Steam updates. A unique source match does not prove that a component's prop contract stayed the same.

`CalloutMessage` is not found on Steam clients that load as ES modules (Steam Beta since 1795048523): its code there contains no text that tells it apart. Use `findExtra("CalloutMessage")` with a fallback if you need it on both.

These components are intended for the normal Decky plugin tree in Steam Gaming Mode. Some rely on Steam's React context, CSS, controller-focus setup, or live Steam state and may render incorrectly or do nothing in a browser, desktop mode, or a tree without the corresponding native providers. The package does not create those providers or substitute fake official APIs.

## Building the package

With Bun available, build the npm-packable directory (default: `packages/decky-extras/dist`):

```sh
bun packages/decky-extras/build.ts
# or choose an output directory
bun packages/decky-extras/build.ts --outdir "$TMPDIR/decky-extras-package"
```

The output contains `index.js`, generated `index.d.ts`, `package.json`, and this README; `index.js` bundles the runtime and manifest while leaving `react` and `@decky/ui` external. From that output directory, `npm pack` creates the installable tarball.
