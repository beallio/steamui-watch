#!/usr/bin/env bun
/**
 * Run the real @decky/ui finders and the decky-loader runtime finders against a Steam Deck
 * client bundle in headless Chrome, without Steam. decky-watch.yml runs it daily.
 *
 *   bun tools/runtime_probe.ts [--branch stable|publicbeta]... [--bundle-dir DIR]
 *                              [--decky-ui-webpack PATH] [--decky-ui-esm PATH] [--chrome PATH]
 *                              [--report-dir DIR] [--snapshot-dir DIR] [--props-dir DIR] [--baseline-dir DIR] [--keep]
 *
 * Like decky-loader, the probe picks how to boot by the bundle's format, not by its branch: a
 * Webpack client gets --decky-ui-webpack (the fork's @decky/ui-legacy plus the shims of its
 * frontend/src/stable/boot.ts), an ES-module client gets --decky-ui-esm (@decky/ui 5's module
 * system, with module scopes read over CDP like the loader's backend does). A package path that
 * does not exist is an error (exit 2); an empty path skips that format's bundles. The page is
 * served at Steam's own origin, https://steamloopback.host.
 *
 * Steam's page boots against a stand-in `SteamClient` that answers every call, then the stand-in
 * goes inert and each @decky/ui file is imported on its own, so one failing file cannot hide the
 * rest. Exit status 1 when any finder fails, unless --report-dir is given: then each branch
 * with failures gets REPORT_DIR/<stable|beta>-<version>.md, each passing branch an empty .ok file,
 * and the exit status only reports errors.
 * With --snapshot-dir, each branch whose finders all pass also gets SNAPSHOT_DIR/<stable|beta>-<version>.decky-ui-<version>.json:
 * for every finder result that is a Steam object, where Steam exports it and its fingerprint.
 * With --props-dir, it also records observed prop names for every extra component, following forwarded props.
 * Only names and analysis notes are saved; Valve's source stays in memory.
 * With --baseline-dir, failing reports include conservative repair suggestions checked by object identity on both branches.
 * See docs/background.md, "Headless runtime trial" and "Finder snapshots". The loader's React-tree
 * finders need the Gaming Mode window, which this page never draws.
 */
import { $ } from "bun";
import { mkdir, mkdtemp, rm } from "node:fs/promises";
import { basename, join, resolve } from "node:path";
import { parseArgs } from "node:util";
import extrasData from "../packages/decky-extras/extras.json";
import { componentsOf, matchExtras, parseManifest } from "../packages/decky-extras/match";
import { analyzeProps } from "./prop_surface";
import { readSource } from "./finder_table";
import { checkRepair, loadBaseline, makeRepair, rankCandidates, type Candidate } from "./finder_repair";

const extras = parseManifest(extrasData);


const CDN = "https://client-update.steamstatic.com";
// Steam's own origin: @decky/ui 5's initModules only reads module scripts served from here.
const ORIGIN = "https://steamloopback.host";
const BOOT_MS = 12_000;
// Longest wait for one CDP reply. The full probe evaluation takes a few seconds.
const CDP_TIMEOUT_MS = 120_000;
const repo = resolve(import.meta.dir, "..");
const { values: args } = parseArgs({
  // Imported by the tests: then there are no command-line options to read.
  args: import.meta.main ? Bun.argv.slice(2) : [],
  options: {
    branch: { type: "string", multiple: true },
    "bundle-dir": { type: "string" },
    "decky-ui-webpack": { type: "string", default: resolve(repo, "../decky-loader/frontend/node_modules/@decky/ui-legacy") },
    "decky-ui-esm": { type: "string", default: resolve(repo, "../decky-loader/frontend/node_modules/@decky/ui-v5") },
    chrome: { type: "string", default: process.env.CHROME ?? "google-chrome" },
    keep: { type: "boolean", default: false },
    "report-dir": { type: "string" },
    "snapshot-dir": { type: "string" },
    "props-dir": { type: "string" },
    "icons-dir": { type: "string" },
    "baseline-dir": { type: "string" },
    "extras-only": { type: "boolean", default: false },
  },
});

// Extras whose minified Vite body has no literal text to match; `not` atoms cannot help, they only narrow.
// Beta CalloutMessage is `({children,className})=>div(cls(A,className),[div(B),div(cls(B,C)),children])` with hashed
// class constants. Strictly required on Webpack Stable, allowed to be 0 matches on Vite Beta.
export const VITE_OPTIONAL_EXTRAS = new Set(["CalloutMessage"]);

/** decky-loader's IS_ESM_CLIENT test (frontend/src/stable/client.ts): library.js loads as a module script. */
export function isViteHtml(html: string): boolean {
  return [...html.matchAll(/<script\b[^>]*>/gi)].some(([tag]) => /\btype=["']?module\b/i.test(tag) && /\bsrc=["'][^"']*library\.js/i.test(tag));
}

// Every property and call returns the stand-in; `.then(cb)` calls cb with a non-thenable copy, so
// awaited Steam calls finish (a thenable value would loop forever). Inert once __stubInert is set,
// or finders such as CommonUIModule would match it.
export const STUB = `(() => {
  const mk = (thenable) => {
    const f = function () { return window.__stubInert ? undefined : self; };
    const self = new Proxy(f, { get: (t, k) => {
      if (window.__stubInert || k === Symbol.toPrimitive || k === Symbol.iterator) return undefined;
      if (k === "toString") return () => "";
      if (k === "then") return thenable ? (res) => { if (typeof res === "function") res(q); return p; } : undefined;
      return self;
    } });
    return self;
  };
  const q = mk(false), p = mk(true);
  window.SteamClient = p;
})();`;

// Same globals decky-loader sets before importing @decky/ui.
const GLOBALS = `
  window.SP_REACT = W.findModule((m) => m.Component && m.PureComponent && m.useLayoutEffect);
  window.SP_REACTDOM = W.findModule((m) => m.createPortal && m.createRoot) || W.findModule((m) => m.createPortal && m.__DOM_INTERNALS_DO_NOT_USE_OR_WARN_USERS_THEY_CANNOT_UPGRADE);
  const jsx = W.findModule((m) => (m.jsx && m.jsxs) || (m.jsx && Object.keys(m).length == 1));
  window.SP_JSX = jsx?.jsxs ? jsx : jsx && { jsx: jsx.jsx, jsxs: jsx.jsx, Fragment: window.SP_REACT?.Fragment };`;

/**
 * Page code that sets `W`, `@decky/ui`'s module helpers, and `C`, its common modules, booted the way
 * decky-loader boots them for the bundle's format, then the React globals the loader sets.
 * Webpack (frontend/src/stable/boot.ts): the 4.x helpers plus the 5.x names the loader's hooks call.
 * ES modules (frontend/src/index.ts): @decky/ui 5's module system, initialized once per page; each
 * scope lookup calls the `__probeResolveScope` binding that openSteamPage answers over CDP.
 * `W.scan` is what extras, snapshots and repairs search: Webpack modules, or ES module scopes.
 */
export const BOOT = (isVite: boolean) => isVite ? `
  const W = await (async () => {
    const m = await import("/probe/module-system.js");
    window.__probeModules ??= m.initModules(async (object) => {
      const int = (window._deckyModuleResolverInternals ??= { scopes: new Map(), scopedObjects: new Map(), done: new Map(), next: 0 });
      const id = ++int.next;
      int.scopedObjects.set(id, object);
      try {
        const { promise, resolve } = Promise.withResolvers();
        int.done.set(id, resolve);
        __probeResolveScope(String(id));
        await promise;
        return int.scopes.get(id);
      } finally { int.done.delete(id); int.scopes.delete(id); int.scopedObjects.delete(id); }
    });
    await window.__probeModules;
    return Object.create(m, { scan: { get: () => m.moduleScopes } });
  })();
  const C = await import("/probe/common-modules.js");
  ${GLOBALS}` : `
  const W = await (async () => {
    const m = await import("/probe/webpack.js");
    return Object.create(m, Object.getOwnPropertyDescriptors({
      findVar: m.findModuleExport, findModuleScopeByVar: m.findModuleByExport, findScope: m.findModule, get scan() { return m.modules; },
    }));
  })();
  const C = W;
  ${GLOBALS}`;

/**
 * String literals and property names in minified source. Minification keeps both, so they identify
 * the same code in a later build. Names shorter than 3 characters are left out: webpack export keys
 * are minified. Runs in the page too, so it uses nothing from outside.
 */
export function fingerprint(source: string) {
  const strings = new Set<string>(), names = new Set<string>();
  // shortcut: a template literal counts as one string, `${…}` included; parse it if a matcher needs the parts.
  const code = source.replace(/"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|`(?:[^`\\]|\\.)*`/g, (s) => {
    strings.add(s.slice(1, -1).slice(0, 200));
    return '""';
  });
  for (const m of code.matchAll(/\.([A-Za-z_$][\w$]{2,})|[{,]([A-Za-z_$][\w$]{2,}):/g)) names.add(m[1] ?? m[2]);
  return { strings: [...strings].sort(), names: [...names].sort() };
}

/** Sorted Steam icon names and directional components; runs both in the page and in its unit test. */
export function iconNames(registry: Record<string, unknown>) {
  const names = Object.keys(registry).sort();
  const directional = names.filter((name) => {
    const icon = registry[name] as { render?: unknown; type?: unknown } | null;
    let source = "";
    try { source = Function.prototype.toString.call(icon?.render ?? icon?.type ?? icon); } catch {}
    return /direction:[\w$]+/.test(source) && /case["'`]up["'`]/.test(source);
  });
  return { names, directional };
}

/** decky-loader's right-stick gamepad source lookup (frontend/src/rightStickNavigationLogic.ts); runs in the page and in tests. */
export function findRightStickGamepadSource(steamUI: unknown): unknown {
  const nav = (steamUI as { NavigationManager?: Record<string, unknown> } | null | undefined)?.NavigationManager;
  if (
    !nav ||
    typeof nav.OnButtonDown !== "function" ||
    typeof nav.OnButtonUp !== "function" ||
    typeof nav.GetActiveContext !== "function" ||
    !Array.isArray(nav.m_rgGamepadInputSources)
  ) return null;
  const physical = nav.m_rgGamepadInputSources.find(
    (s) => s && typeof (s as Record<string, unknown>).HandleControllerInputMessages === "function",
  );
  let proto = physical ? Object.getPrototypeOf(physical) : null;
  while (proto && proto !== Object.prototype) {
    if (
      Object.prototype.hasOwnProperty.call(proto, "SetSourceType") &&
      Object.prototype.hasOwnProperty.call(proto, "SetRepeatAllowed") &&
      Object.prototype.hasOwnProperty.call(proto, "OnButtonDown") &&
      Object.prototype.hasOwnProperty.call(proto, "OnButtonUp") &&
      typeof proto.constructor === "function"
    ) {
      const Base = proto.constructor as new () => Record<string, unknown>;
      const input = new Base();
      return typeof input?.RegisterForGamepadButtonDown === "function" &&
        typeof input?.RegisterForGamepadButtonUp === "function"
        ? Base
        : null;
    }
    proto = Object.getPrototypeOf(proto);
  }
  return null;
}

const PROBE = (files: string[], isVite: boolean, extrasOnly = false) => `(async (files, manifest, isVite, extrasOnly) => {
  window.__stubInert = true;
  const out = {
    boot: {},
    files: {},
    loader: {},
    extras: Object.fromEntries(Object.keys(manifest.extras).map((name) => [name, "unavailable"])),
    snapshot: {},
    icons: null,
  };
  let W, C;
  try { ({ W, C } = await (async () => { ${BOOT(isVite)}
    return { W, C }; })()); } catch (e) { out.boot.decky_ui = "threw: " + e; return out; }
  // Finder results are recorded by identity, so it does not matter how a finder searched.
  const fingerprint = ${fingerprint};
  const iconNames = ${iconNames};
  const findRightStickGamepadSource = ${findRightStickGamepadSource};
  const where = new Map(), moduleIds = new Map();
  for (const [id, m] of W.scan) {
    if (!m || (typeof m !== "object" && typeof m !== "function")) continue;
    moduleIds.set(m, id);
    for (const k of Object.keys(m)) {
      let v; try { v = m[k]; } catch { continue; }
      if (v && (typeof v === "object" || typeof v === "function")) { if (!where.has(v)) where.set(v, []); where.get(v).push(id + ":" + k); }
    }
  }
  const keysOf = (v) => {
    const keys = new Set();
    for (let o = v; o && o !== Object.prototype; o = Object.getPrototypeOf(o)) for (const k of Object.getOwnPropertyNames(o)) keys.add(k);
    keys.delete("constructor");
    return [...keys].sort();
  };
  const describe = (v) => {
    const f = v?.render ?? v?.type ?? v;
    if (typeof f !== "function") return { keys: keysOf(v) };
    const d = fingerprint(Function.prototype.toString.call(f));
    const methods = f.prototype ? Object.getOwnPropertyNames(f.prototype).filter((k) => k !== "constructor").sort() : [];
    return methods.length ? { ...d, methods } : d;
  };
  // Library-made objects (helpers, wrappers) are not Steam exports and are left out.
  const record = (name, v) => {
    if (!v || (typeof v !== "object" && typeof v !== "function")) return;
    const at = where.get(v) ?? (moduleIds.has(v) ? [moduleIds.get(v)] : null);
    if (!at) return;
    try { out.snapshot[name] = { at, ...describe(v) }; } catch (e) { out.snapshot[name] = { at, error: String(e).slice(0, 200) }; }
  };
  // The same objects the package's index.ts searches: createScopeMapping, which the loader's Webpack boot maps to modules.
  const matchExtras = ${matchExtras};
  // A structural match is not enough for these: it must be the object @decky/ui itself uses.
  const identity = { SteamIcons: ["@decky/ui IconsModule", C?.IconsModule] };
  for (const [name, matches] of Object.entries(matchExtras(W.scan, manifest))) {
    out.extras[name] = matches.length === 1 && identity[name] && matches[0] !== identity[name][1] ? "not " + identity[name][0] : matches.length;
    if (name === "SteamIcons" && matches.length === 1 && matches[0] === identity.SteamIcons[1]) out.icons = iconNames(matches[0]);
    if (matches.length === 1) record("extras:" + name, matches[0]);
  }
  for (const k of ["SP_REACT", "SP_REACTDOM", "SP_JSX"]) out.boot[k] = !!window[k];
  out.boot.modules = W.modules.size;
  if (extrasOnly) return out;
  for (const k of ["CommonUIModule", "IconsModule", "ReactRouter"]) { out.boot[k] = C[k] != null; record(k, C[k]); }
  for (const f of files) {
    try {
      const m = await import("/probe/" + f);
      const missing = Object.entries(m).filter(([, v]) => v == null).map(([k]) => k);
      out.files[f] = missing.length ? "missing: " + missing.join(", ") : "ok";
      for (const [k, v] of Object.entries(m)) record(f + ":" + k, v);
    } catch (e) { out.files[f] = "threw: " + String(e).slice(0, 200); }
  }
  // decky-loader frontend/src predicates that run without a rendered Gaming Mode tree.
  const check = (name, fn) => {
    try { const v = fn(); out.loader[name] = v ? "ok" : "missing"; record(name, v); } catch (e) { out.loader[name] = "threw: " + e; }
  };
  const store = /^\\(\\)=>\\([\\w$]+\\|\\|(?:[\\w$]+\\(|\\([\\w$]+=)new [\\w$]+\\),[\\w$]+\\)$/;
  check("errorboundary-hook: error reporting store", () => W.findModuleExport((e) => typeof e == "function" && e?.toString
    && (store.test(e.toString()) || e.toString() == "()=>(store||=new CErrorReportingStore,store)")));
  check("router-hook: Route", () => W.findVar((e) => typeof e == "function" && /routePath:[\\w$]+\\.match\\?\\.path./.test(e.toString())));
  check("tabs-hook: QAM renderer", () => Object.values(W.findModuleScopeByVar((e) => e?.type?.toString?.()?.includes("QuickAccessMenuBrowserView")) ?? {})
    .find((e) => e?.type?.toString?.()?.includes("QuickAccessMenuBrowserView")));
  check("toaster: Valve toast renderer", () => W.findVar((e) => typeof e == "function" && /controller:[\`"]notification[\`"],method:/.test(e?.toString?.() ?? "")));
  check("toaster: NotificationStore removal methods", () => typeof window.NotificationStore?.RemoveGroupFromTray === "function"
    && typeof window.NotificationStore?.RemoveFromToastsWhere === "function");
  // Not copied on purpose: filepicker/patches/library.ts's m_history store search is commented out of patches/index.ts.
  check("vr-dashboard-bar: bar button", () => W.findVar((e) => e?.render?.toString()?.includes("VRDashboardBarSmallButtonActive")));
  check("vr-dashboard-bar: bar component", () => W.findVar((e) => /vrLocation==[\`"]dashboard-bar[\`"]/.test(e?.type?.toString?.() ?? "")));
  // ActiveWindowInstance / MenuStore / CompositionStateStore focus checks need Gaming Mode and stay static-only in decky_watch.py.
  check("right-stick-navigation: gamepad input source", () => findRightStickGamepadSource(window.SteamUIStore));
  // Vite/Rolldown tree-shakes CSS class modules out of JS; on ES modules @decky/ui 5 supplies the loader's class lists.
  if (!isVite) {
    const { findClassModule } = await import("/probe/class-mapper.js");
    check("DropdownMultiselect: classes", () => W.findModule((m) => m?.DropDownControlButton && m?.["duration-app-launch"]));
    check("stable boot: IconsModule", () => W.findModuleExport((e) => e?.ABXYButton && e?.VR) || C.IconsModule);
    check("stable boot: toastClasses", () => findClassModule((m) => m.ShortTemplate && m.StandardTemplateContainer));
    check("stable boot: tabsClasses", () => findClassModule((m) => m.TabCount && m.TabTitle));
  }
  // @decky/ui finders whose result is private, so a failure leaves no null export.
  // components/Modal.js: showModal is always a function; it calls the private showModalRaw.
  check("@decky/ui Modal.js: showModalRaw", () => W.findModuleExport((e) => typeof e === "function" && e.toString?.().includes("props.bDisableBackgroundDismiss") && !e?.prototype?.Cancel));
  return out;
})(${JSON.stringify(files)}, ${JSON.stringify(extras)}, ${isVite}, ${extrasOnly})`;

export async function fetchBundle(branch: string, dir: string) {
  const get = (url: string) => fetch(url, { headers: { "User-Agent": "steamui-watch" } });
  const manifest = await (await get(`${CDN}/steam_client_steamdeck_${branch}_steamrt64`)).text();
  const version = manifest.match(/"version"\s+"(\d+)"/)?.[1];
  const block = manifest.match(/"steamui_websrc_all"\s*\{([^}]*)\}/)?.[1] ?? "";
  const fields = Object.fromEntries([...block.matchAll(/"(\w+)"\s+"([^"]*)"/g)].map((m) => [m[1], m[2]]));
  if (!version || !fields.file || !fields.sha2) throw new Error(`${branch}: manifest has no version or steamui_websrc_all entry`);
  const zip = new Uint8Array(await (await get(`${CDN}/${fields.file}`)).arrayBuffer());
  if (new Bun.CryptoHasher("sha256").update(zip).digest("hex") !== fields.sha2.toLowerCase())
    throw new Error(`${fields.file}: SHA-256 does not match the manifest`);
  await Bun.write(join(dir, "bundle.zip"), zip);
  await $`unzip -q ${join(dir, "bundle.zip")} -d ${dir}`;
  return { label: `${branch} ${version}`, root: join(dir, "steamui"), report: `${branch === "publicbeta" ? "beta" : branch}-${version}` };
}

/** Bundle @decky/ui into ROOT/probe: the boot modules for the bundle's format, the files PROBE checks, and `extra` entry files. */
export async function buildProbe(root: string, work: string, uiPackage: string, isVite: boolean, extra: string[] = []) {
  const ui = join(uiPackage, "dist");
  const shims = join(work, "shims");
  // decky-loader's rollup maps these imports to the globals PROBE sets.
  await Bun.write(join(shims, "react.js"), `export default window.SP_REACT; const R = () => window.SP_REACT;
export const useState = (...a) => R().useState(...a); export const useEffect = (...a) => R().useEffect(...a);
export const createElement = (...a) => R().createElement(...a); export const Fragment = window.SP_REACT?.Fragment;`);
  await Bun.write(join(shims, "jsx.js"), `export const jsx = (...a) => window.SP_JSX.jsx(...a);
export const jsxs = (...a) => window.SP_JSX.jsxs(...a);`);
  const files = ["modules/Router.js", "utils/static-classes.js", "deck-hooks/useParams.js",
    ...[...new Bun.Glob("components/*.js").scanSync(ui)].filter((f) => !f.endsWith("index.js")).sort()];
  const result = await Bun.build({
    entrypoints: [...(isVite ? ["module-system.js", "common-modules.js"] : ["webpack.js", "class-mapper.js"]), ...files, ...extra].map((f) => join(ui, f)),
    root: ui, outdir: join(root, "probe"), format: "esm", target: "browser", splitting: true,
    plugins: [{ name: "react-globals", setup(build) {
      build.onResolve({ filter: /^react\/jsx-runtime$/ }, () => ({ path: join(shims, "jsx.js") }));
      build.onResolve({ filter: /^react$/ }, () => ({ path: join(shims, "react.js") }));
    } }],
  });
  if (!result.success) throw new AggregateError(result.logs, "bundling @decky/ui failed");
  return files;
}

type CdpReply = { id?: number; result?: Record<string, unknown>; error?: { message: string }; method?: string; params?: Record<string, unknown> };
/** A CDP event: a message without an `id`. */
export type CdpEvent = { method: string; params: Record<string, unknown> };
type ProbeResult = {
  boot: Record<string, boolean | number | string>;
  files: Record<string, string>;
  loader: Record<string, string>;
  extras: Record<string, number | string>;
  snapshot: Record<string, { at: string[]; [key: string]: unknown }>;
  icons: { names: string[]; directional: string[] } | null;
};

/** A CDP connection. `send`'s T is the protocol's result shape for `method`; it is not checked. */
export interface CdpClient {
  send<T = Record<string, unknown>>(method: string, params?: object, sessionId?: string): Promise<T>;
  /** Calls `listener` for every event. */
  on(listener: (event: CdpEvent) => void): void;
  close(): void;
}

/** A booted Steam page: `evaluate` runs an expression (awaited, returned by value); `close` stops Chrome and the server. */
export interface SteamPage {
  evaluate<T>(expression: string): Promise<T>;
  close(): Promise<void>;
  isVite: boolean;
}

/** CDP client. A call rejects when the connection fails or closes, or after `timeoutMs` without a reply. */
export function cdp(url: string, timeoutMs = CDP_TIMEOUT_MS): CdpClient {
  const ws = new WebSocket(url);
  const pending = new Map<number, PromiseWithResolvers<CdpReply>>();
  const opened = Promise.withResolvers<void>();
  opened.promise.catch(() => {}); // a send() call reports the failure
  let lost: Error | undefined;
  const fail = (reason: string) => {
    lost ??= new Error(`CDP connection ${reason}`);
    opened.reject(lost);
    for (const call of pending.values()) call.reject(lost);
    pending.clear();
  };
  ws.onopen = () => opened.resolve();
  ws.onerror = () => fail("failed");
  ws.onclose = () => fail("closed");
  const listeners: ((event: CdpEvent) => void)[] = [];
  ws.onmessage = (m) => {
    const reply: CdpReply = JSON.parse(String(m.data));
    if (reply.id === undefined) {
      if (reply.method) for (const listener of listeners) listener({ method: reply.method, params: reply.params ?? {} });
      return;
    }
    pending.get(reply.id)?.resolve(reply);
    pending.delete(reply.id);
  };
  let id = 0;
  // T: the CDP result shape for `method`; the protocol defines it, so it is not checked here.
  const send = async <T = Record<string, unknown>>(method: string, params = {}, sessionId?: string): Promise<T> => {
    await opened.promise;
    if (lost) throw lost;
    const callId = ++id;
    const call = Promise.withResolvers<CdpReply>();
    pending.set(callId, call);
    const timer = setTimeout(() => call.reject(new Error(`${method}: no CDP reply within ${timeoutMs} ms`)), timeoutMs);
    try {
      ws.send(JSON.stringify({ id: callId, method, params, sessionId }));
      const { result, error } = await call.promise;
      if (error) throw new Error(`${method}: ${error.message}`);
      return result as unknown as T;
    } finally {
      clearTimeout(timer);
      pending.delete(callId);
    }
  };
  return { send, on: (listener) => listeners.push(listener), close: () => ws.close() };
}

const CONTENT_TYPES: Record<string, string> = { js: "application/javascript", css: "text/css", html: "text/html", json: "application/json", svg: "image/svg+xml", png: "image/png", woff2: "font/woff2" };

/**
 * Serve the extracted bundle at ROOT from https://steamloopback.host (CDP request interception, so no
 * certificate is needed), open its page in headless Chrome with the stand-in `SteamClient`, and wait
 * for Steam's app to boot. On an ES-module client, answer BOOT's scope lookups the way decky-loader's
 * backend does (backend-rust/src/cef.rs, resolve_scope). `evaluate` runs an expression in the page
 * (awaited, returned by value).
 */
export async function openSteamPage(root: string, work: string, chrome = args.chrome!): Promise<SteamPage> {
  const isVite = isViteHtml(await Bun.file(join(root, "index.html")).text());
  const proc = Bun.spawn([chrome, "--headless=new", "--remote-debugging-port=0", `--user-data-dir=${join(work, "profile")}`,
    "--no-first-run", "--no-default-browser-check", "about:blank"], { stderr: "pipe", stdout: "ignore" });
  let browser: CdpClient | undefined;
  const close = async () => {
    browser?.close();
    proc.kill();
    await proc.exited;
  };
  try {
    let log = "";
    const reader = proc.stderr.getReader();
    while (!/DevTools listening on (ws:\S+)/.test(log)) {
      const { value, done } = await reader.read();
      if (done) throw new Error(`Chrome exited before DevTools was ready:\n${log}`);
      log += new TextDecoder().decode(value);
    }
    reader.releaseLock();
    const page = (browser = cdp(log.match(/DevTools listening on (ws:\S+)/)![1]));
    const { targetId } = await page.send<{ targetId: string }>("Target.createTarget", { url: "about:blank" });
    const { sessionId } = await page.send<{ sessionId: string }>("Target.attachToTarget", { targetId, flatten: true });
    const send = <T = Record<string, unknown>>(method: string, params: object = {}) => page.send<T>(method, params, sessionId);
    const serve = async (requestId: string, url: string) => {
      const path = decodeURIComponent(new URL(url).pathname);
      // SharedJSContext runs at /routes/...; the app is a single page.
      const file = Bun.file(join(root, path.startsWith("/routes/") ? "index.html" : path));
      if (path.includes("..") || !(await file.exists())) return send("Fetch.fulfillRequest", { requestId, responseCode: 404 });
      const type = CONTENT_TYPES[path.startsWith("/routes/") ? "html" : path.split(".").pop()!] ?? "application/octet-stream";
      return send("Fetch.fulfillRequest", { requestId, responseCode: 200, responseHeaders: [{ name: "content-type", value: type }],
        body: Buffer.from(await file.arrayBuffer()).toString("base64") });
    };
    const resolveScope = async (key: number) => {
      const objectGroup = `scope-${key}`;
      try {
        const evaluated = await send<{ result: { objectId?: string } }>("Runtime.evaluate",
          { expression: `window._deckyModuleResolverInternals.scopedObjects.get(${key})`, objectGroup });
        const fn = evaluated.result.objectId;
        const { internalProperties = [] } = await send<{ internalProperties?: { name: string; value?: { objectId?: string } }[] }>(
          "Runtime.getProperties", { objectId: fn });
        const scopes = internalProperties.find((p) => p.name === "[[Scopes]]")?.value?.objectId;
        const { result = [] } = scopes ? await send<{ result?: { value?: { description?: string; objectId?: string } }[] }>(
          "Runtime.getProperties", { objectId: scopes }) : {};
        const scope = result.find((s) => s.value?.description === "Module")?.value?.objectId;
        if (fn && scope) await send("Runtime.callFunctionOn", { objectId: fn, arguments: [{ value: key }, { objectId: scope }],
          functionDeclaration: "function(k, s) { window._deckyModuleResolverInternals.scopes.set(k, s); }" });
      } finally {
        await send("Runtime.releaseObjectGroup", { objectGroup });
        // Without a scope the page's lookup returns undefined, as in decky-loader.
        await send("Runtime.evaluate", { expression: `window._deckyModuleResolverInternals.done.get(${key})?.()` });
      }
    };
    page.on(({ method, params }) => {
      let done: Promise<unknown> | undefined;
      if (method === "Fetch.requestPaused" && params.request && typeof params.request === "object" && "url" in params.request)
        done = serve(String(params.requestId), String(params.request.url));
      else if (method === "Runtime.bindingCalled" && params.name === "__probeResolveScope") done = resolveScope(Number(params.payload));
      done?.catch((e) => console.error(`${method}: ${e}`));
    });
    await send("Fetch.enable", { patterns: [{ urlPattern: `${ORIGIN}/*` }] });
    await send("Runtime.enable");
    await send("Runtime.addBinding", { name: "__probeResolveScope" });
    await send("Page.enable");
    await send("Page.addScriptToEvaluateOnNewDocument", { source: STUB });
    await send("Page.navigate", { url: `${ORIGIN}/routes/library/home/` });
    await Bun.sleep(BOOT_MS);
    const evaluate = async <T>(expression: string): Promise<T> => {
      const { result, exceptionDetails } = await send<{ result: { value: T }; exceptionDetails?: unknown }>(
        "Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
      if (exceptionDetails) throw new Error(`page evaluation failed: ${JSON.stringify(exceptionDetails).slice(0, 500)}`);
      return result.value;
    };
    return { evaluate, close, isVite };
  } catch (e) {
    await close();
    throw e;
  }
}

/** Keep candidate objects in the page: a generated finder must return that exact object, not just similar text. */
export async function collectRepairCandidates(page: SteamPage): Promise<Candidate[]> {
  return page.evaluate(`(async () => {
    ${BOOT(page.isVite)}
    const fingerprint = ${fingerprint};
    const objects = new Map();
    const add = (v, at) => {
      if (!v || v === window || !["object", "function"].includes(typeof v)) return;
      if (!objects.has(v)) objects.set(v, []);
      if (!objects.get(v).includes(at)) objects.get(v).push(at);
    };
    for (const [id, m] of W.scan) {
      add(m, id);
      for (const k of Object.keys(m ?? {})) {
        let v; try { v = m[k]; } catch { continue; }
        add(v, id + ":" + k);
        if (k === "default" && v && typeof v === "object") {
          for (const name in v) { try { add(v[name], id + ":default:" + name); } catch {} }
        }
      }
    }
    window.__repairObjects = [];
    const candidates = [];
    for (const [v, at] of objects) {
      try {
        const f = v?.render ?? v?.type ?? v;
        let data;
        if (typeof f === "function") {
          const source = Function.prototype.toString.call(f);
          const methods = f.prototype ? Object.getOwnPropertyNames(f.prototype).filter(k => k !== "constructor").sort() : [];
          data = { ...fingerprint(source), methods, source, via: v?.render ? "render" : v?.type ? "type" : "value" };
        } else {
          const keys = new Set();
          for (let o = v; o && o !== Object.prototype; o = Object.getPrototypeOf(o))
            for (const k of Object.getOwnPropertyNames(o)) if (k !== "constructor") keys.add(k);
          data = { keys: [...keys].sort() };
        }
        candidates.push({ at, ...data });
        window.__repairObjects.push(v);
      } catch (e) {
        candidates.push({ at, error: String(e).slice(0, 200) });
        window.__repairObjects.push(v);
      }
    }
    return candidates;
  })()`);
}

/** One booted bundle. `ui` is the @decky/ui package used for its format, `uiVersion` that package's version. */
type RepairRun = { label: string; report: string; ui: string; uiVersion: string; out: ProbeResult; bad: string[]; page: SteamPage; candidates?: Candidate[] };

/** Reports only; candidates and Valve's function bodies never enter saved snapshots or issues. */
async function repairReports(runs: RepairRun[]) {
  if (!args["baseline-dir"] || !runs.some((run) => run.bad.length)) return;
  for (const run of runs) run.candidates = await collectRepairCandidates(run.page);
  for (const run of runs.filter((run) => run.bad.length)) {
    const ui = run.uiVersion;
    const lines = ["", "## Suggested finder repairs", "",
      "Suggestions are review aids, not automatic fixes. Match scores combine location and fingerprint evidence; they are not probabilities.", ""];
    const [branch, version] = run.report.split("-");
    let baseline;
    try { baseline = await loadBaseline(args["baseline-dir"], branch, version ?? "0", ui); }
    catch (e) { lines.push(`Baseline unavailable: ${String(e)}`, ""); }
    if (!baseline) {
      lines.push("No last-good snapshot for an older client on this branch with the same `@decky/ui` version. No repair selected.", "");
    } else {
      lines.push(`Last-good snapshot: \`${basename(baseline.file)}\` (\`${baseline.snapshot.client}\`, \`@decky/ui ${ui}\`).`, "");
      const missing = Object.entries(baseline.snapshot.finders).filter(([name]) => !run.out.snapshot[name]);
      if (!missing.length) lines.push("No recorded Steam object corresponds to this failure. No repair selected.", "");
      for (const [name, previous] of missing) {
        lines.push(`### ${name}`, "", `Previous exports: ${previous.at.map((at) => `\`${at}\``).join(", ")}.`, "");
        const ranked = rankCandidates(previous, run.candidates!);
        lines.push(ranked.reason, "");
        if (ranked.ranked.length) {
          lines.push("| Candidate exports | Match score |", "|---|---:|",
            ...ranked.ranked.slice(0, 3).map((item) => `| ${item.at.map((at) => `\`${at}\``).join(", ")} | ${item.score} |`), "");
        }
        if (!ranked.candidate) continue;
        const beforeAtoms = new Set([...(previous.strings ?? []), ...(previous.names ?? []), ...(previous.methods ?? []), ...(previous.keys ?? [])]);
        const shared = [...new Set([...(ranked.candidate.strings ?? []), ...(ranked.candidate.names ?? []),
          ...(ranked.candidate.methods ?? []), ...(ranked.candidate.keys ?? [])])].filter((atom) => beforeAtoms.has(atom));
        if (shared.length) lines.push(`Shared fingerprint atoms: ${shared.slice(0, 8).map((atom) => `\`${JSON.stringify(atom).slice(0, 100)}\``).join(", ")}.`, "");
        const targets = [{ label: run.label, candidate: ranked.candidate, candidates: run.candidates! }];
        for (const other of runs.filter((other) => other !== run)) {
          const current = other.out.snapshot[name];
          const known = current && other.candidates!.find((candidate) => candidate.at.some((at) => current.at.includes(at)));
          const target = known ?? rankCandidates(previous, other.candidates!).candidate;
          if (target) targets.push({ label: other.label, candidate: target, candidates: other.candidates! });
        }
        if (targets.length !== 2 || !runs.some((r) => r.report.startsWith("stable-")) || !runs.some((r) => r.report.startsWith("beta-"))) {
          lines.push("Not verified on both stable and beta: a branch or its target is unavailable. No finder suggested.", "");
          continue;
        }
        const oldTexts: string[] = [];
        const sep = name.indexOf(".js:");
        if (sep !== -1 && !name.startsWith("@decky/ui ")) {
          const file = name.slice(0, sep + 3);
          const parsed = readSource(await Bun.file(join(run.ui, "dist", file)).text(), file);
          const entry = parsed.entries.find((entry) => entry.name === `${file}: ${name.slice(sep + 4)}`);
          if (entry && "code" in entry) for (const clause of entry.code) for (const atom of clause)
            if ("text" in atom) oldTexts.push(atom.text);
        }
        const repair = makeRepair(targets, oldTexts);
        if (!repair.expression) { lines.push(repair.reason, ""); continue; }
        let verified = true;
        const checks: string[] = [];
        for (const target of targets) {
          const other = runs.find((r) => r.label === target.label)!;
          const index = other.candidates!.indexOf(target.candidate);
          try {
            const actual = await other.page.evaluate<{ same: boolean; matches: number }>(`(async () => {
              ${BOOT(other.page.isVite)}
              const checkRepair = ${checkRepair};
              // Candidates come from W.scan: Webpack modules, or ES module scopes searched with findScope/findVar.
              const helpers = { findModule: W.findScope, findModuleExport: W.findVar };
              return checkRepair((W) => (${repair.expression}), helpers, window.__repairObjects[${index}]);
            })()`);
            verified &&= actual.same && actual.matches === 1;
            checks.push(`- \`${other.label}\`: distinct real-helper match count: ${actual.matches}; ${actual.same ? "returned the expected object (`===`)" : "identity check failed"} at ${target.candidate.at.map((at) => `\`${at}\``).join(", ")}.`);
          } catch (e) { verified = false; checks.push(`- \`${other.label}\`: finder check failed: ${String(e).slice(0, 300)}.`); }
        }
        lines.push(...checks, "");
        if (verified) lines.push(repair.reason, "", "Replacement search (`W` is `@decky/ui`'s module helpers; on an ES-module client read `findModuleExport` as `findVar` and `findModule` as `findScope`):", "", "```js", repair.expression, "```", "",
          "Review the selected object and test in Gaming Mode before changing the finder.", "");
        else lines.push("No finder suggested: real-helper uniqueness and identity checks did not pass on both branches.", "");
      }
    }
    if (args["report-dir"]) {
      const path = join(args["report-dir"], `${run.report}.md`);
      await Bun.write(path, await Bun.file(path).text() + lines.join("\n"));
    } else console.log(lines.join("\n"));
  }
}

export function isExtraPassing(name: string, count: number | string, isVite: boolean): boolean {
  if (count === 1) return true;
  return isVite && count === 0 && VITE_OPTIONAL_EXTRAS.has(name);
}

function failures(label: string, out: ProbeResult, isVite = false) {
  const bad = [...Object.entries(out.boot), ...Object.entries(out.files), ...Object.entries(out.loader)]
    .filter(([k, v]) => k !== "modules" && v !== true && v !== "ok")
    .map(([k, v]) => `${k}: ${v === false ? "missing" : v}`);
  if (typeof out.boot.modules === "number" && out.boot.modules === 0) bad.push("modules: 0 loaded");
  const extraResults = Object.entries(out.extras);
  bad.push(...extraResults.filter(([name, count]) => !isExtraPassing(name, count, isVite))
    .map(([name, count]) => `extras:${name}: ${typeof count === "number" ? `${count} matches` : count}`));
  console.log(`${label}: ${out.boot.modules ?? 0} modules${isVite ? " (Vite ESM)" : ""}; ${bad.length ? bad.length + " failing" : "all finders ok"}`);
  for (const [name, count] of extraResults) {
    const note = isVite && count === 0 && VITE_OPTIONAL_EXTRAS.has(name) ? " (optional on Vite)" : "";
    console.log(`  extras:${name}: ${typeof count === "number" ? `${count} matches` : count}${note}`);
  }
  for (const line of bad.filter((line) => !line.startsWith("extras:"))) console.log(`  ${line}`);
  return bad;
}

async function writeReport(name: string, label: string, ui: string, bad: string[]) {
  const footer = "The page ran without Steam, against a stand-in `SteamClient`. Confirm on the SteamOS VM, then update the finder "
    + "or `tools/runtime_probe.ts`. Close this issue when done.";
  await Bun.write(join(args["report-dir"]!, `${name}.md`), [
    `Headless runtime check of the Steam Deck client \`${label}\` with \`@decky/ui\` ${ui}.`, "",
    ...bad.map((line) => `- ${line.replace(/^([^:]+):/, "**$1**:")}`), "",
    footer, "",
  ].join("\n"));
}

if (import.meta.main) {
  // A given package path must exist, or a broken download would pass as "nothing to check".
  // Only an explicit empty path skips that format's clients.
  const packages = {
    webpack: args["decky-ui-webpack"] && resolve(args["decky-ui-webpack"]),
    esm: args["decky-ui-esm"] && resolve(args["decky-ui-esm"]),
  };
  for (const [format, path] of Object.entries(packages)) {
    if (path && !(await Bun.file(join(path, "package.json")).exists())) {
      console.error(`--decky-ui-${format}: no @decky/ui package at ${path}`);
      process.exit(2);
    }
  }
  let ok = true;
  // Project convention (AGENTS.md): $TMPDIR, else /var/tmp/omp-1000, never /tmp.
  const temp = process.env.TMPDIR || "/var/tmp/omp-1000";
  await mkdir(temp, { recursive: true, mode: 0o700 });
  const work = await mkdtemp(join(temp, "runtime-probe-"));
  const runs: RepairRun[] = [];
  const pages: SteamPage[] = [];
  try {
    const bundles = args["bundle-dir"]
      ? [{ label: resolve(args["bundle-dir"]), root: resolve(args["bundle-dir"]), report: "local" }]
      : await Promise.all((args.branch ?? ["stable", "publicbeta"]).map(async (b) => {
          await mkdir(join(work, b));
          return fetchBundle(b, join(work, b));
        }));
    if (args["report-dir"]) await mkdir(args["report-dir"], { recursive: true });
    if (args["snapshot-dir"]) await mkdir(args["snapshot-dir"], { recursive: true });
    if (args["icons-dir"]) await mkdir(args["icons-dir"], { recursive: true });
    if (args["props-dir"]) await mkdir(args["props-dir"], { recursive: true });
    for (const { label, root, report } of bundles) {
      const isVite = isViteHtml(await Bun.file(join(root, "index.html")).text());
      const uiPackage = isVite ? packages.esm : packages.webpack;
      if (!uiPackage) {
        console.log(`${label}: skipped, no @decky/ui package for ${isVite ? "ES-module" : "Webpack"} clients`);
        continue;
      }
      const ui: string = (await Bun.file(join(uiPackage, "package.json")).json()).version;
      const runWork = join(work, report);
      await mkdir(runWork, { recursive: true });
      const files = await buildProbe(root, runWork, uiPackage, isVite);
      const page = await openSteamPage(root, runWork);
      pages.push(page);
      const out = await page.evaluate<ProbeResult>(PROBE(files, page.isVite, args["extras-only"]));
      let sources: Record<string, string> | undefined;
      if (args["props-dir"] && Object.entries(out.extras).every(([name, count]) => isExtraPassing(name, count, page.isVite))) {
        sources = page.isVite
          ? Object.fromEntries(await Promise.all([...new Bun.Glob("*.js").scanSync(root)].map(async (file) => [file, await Bun.file(join(root, file)).text()])))
          : await page.evaluate<Record<string, string>>(`(() => {
          let require;
          window.webpackChunksteamui.push([[Symbol("prop-surface")], {}, (r) => { require = r; }]);
          return Object.fromEntries(Object.entries(require.m).map(([id, factory]) => [id, Function.prototype.toString.call(factory)]));
        })()`);
      }
      const bad = failures(`${label} (@decky/ui ${ui})`, out, page.isVite);
      runs.push({ label, report, ui: uiPackage, uiVersion: ui, page, out, bad });
      if (args["report-dir"]) await (bad.length ? writeReport(report, label, ui, bad) : Bun.write(join(args["report-dir"], `${report}.ok`), ""));
      // Only a clean run is a baseline: the workflow keeps the first file per version forever, so a
      // partial snapshot would hide the good one a later run makes. A broken build falls back to an older snapshot.
      if (args["snapshot-dir"] && bad.length === 0) {
        const snapshot = { client: label, decky_ui: ui, modules: out.boot.modules, finders: out.snapshot };
        await Bun.write(join(args["snapshot-dir"], `${report}.decky-ui-${ui}.json`), JSON.stringify(snapshot, null, 2) + "\n");
      }
      if (args["icons-dir"] && out.icons) {
        const [branch, version] = report === "local" ? ["local", "0"] : report.split("-");
        const snapshot = { schema: 1, branch, version, ...out.icons };
        await Bun.write(join(args["icons-dir"], `${branch}-${version}.json`), JSON.stringify(snapshot, null, 2) + "\n");
        console.log(`${label}: SteamIcons: ${out.icons.names.length} names (${out.icons.directional.length} directional)`);
      }
      if (args["props-dir"] && sources) {
        const found = Object.keys(componentsOf(extras)).filter((name) => out.extras[name] === 1);
        const entries = Object.fromEntries(found.map((name) => {
          // An ES module scope is named by its URL; the content hash changes with each build.
          const at = out.snapshot["extras:" + name]?.at.map((location) => location.replace(/\?[^:]*/, ""));
          if (!at?.length) throw new Error(`${label}: ${name} has no exported identity for prop analysis`);
          return [name, at];
        }));
        const surfaces = analyzeProps(sources, entries, page.isVite ? "esm" : "webpack");
        const [branch, version] = report === "local" ? ["local", "0"] : report.split("-");
        const components = Object.fromEntries(Object.entries(surfaces).map(([name, surface]) => [name, { at: entries[name], ...surface }]));
        await Bun.write(join(args["props-dir"], `${branch}-${version}.json`), JSON.stringify({
          schema: 1, branch, version, revision: extras.revision, components,
        }, null, 2) + "\n");
        console.log(`${label}: prop surfaces recorded for ${Object.keys(components).length} extras`);
      }
      ok &&= bad.length === 0;
    }
    await repairReports(runs);
  } finally {
    await Promise.all(pages.map((page) => page.close()));
    if (args.keep) console.log(`kept ${work}`); else await rm(work, { recursive: true, force: true });
  }
  process.exit(ok || args["report-dir"] ? 0 : 1);
}
