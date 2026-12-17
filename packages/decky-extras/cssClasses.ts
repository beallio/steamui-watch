export const CSS_CLASSES_URL = "https://beallio.github.io/steamui-watch/decky-css-classes.json";
const DEFAULT_CACHE_KEY = "beallio:decky-css-classes:v1";
const MAX_MANIFEST_BYTES = 64 * 1024;
const REQUEST_TIMEOUT_MS = 10_000;
const RETRY_MS = 60_000;
const REFRESH_MS = 6 * 60 * 60 * 1000;
const MAX_KEYS = 512;
const MAX_CANDIDATES_PER_KEY = 16;
const CSS_IDENT_RE = /^-?[A-Za-z_][A-Za-z0-9_-]*$/;
const FORBIDDEN_KEYS = new Set(["__proto__", "constructor", "prototype"]);

export type CssClassesManifest = {
  schema: 1;
  revision: number;
  classes: Record<string, string[]>;
};

export type CssRuleLike = {
  selectorText?: unknown;
  cssRules?: ArrayLike<CssRuleLike> | null;
};

export type StyleSheetLike = {
  href?: string | null;
  cssRules?: ArrayLike<CssRuleLike> | null;
};

export type ActiveCssClassesResult = {
  classes: Record<string, string>;
  sawSteamSheets: boolean;
  pendingSheets: boolean;
};

type StorageLike = Pick<Storage, "getItem" | "setItem">;
type TimerToken = unknown;

export type CssClassesRuntimeOptions = {
  bundled?: unknown;
  url?: string;
  cacheKey?: string;
  keys?: readonly string[];
  styleSheets?: () => ArrayLike<StyleSheetLike> | null | undefined;
  fetch?: typeof fetch;
  storage?: () => StorageLike | null;
  now?: () => number;
  setTimer?: (callback: () => void, delay: number) => TimerToken;
  clearTimer?: (timer: TimerToken) => void;
};

const isPlainObject = (value: unknown): value is Record<string, unknown> =>
  value !== null && typeof value === "object" && !Array.isArray(value);

const isValidCssIdent = (value: unknown): value is string =>
  typeof value === "string" && value.length > 0 && value.length <= 120 && CSS_IDENT_RE.test(value);

const isSafeKey = (key: string): boolean =>
  key.length > 0 && key.length <= 120 && !FORBIDDEN_KEYS.has(key);

/** Validates a schema-1 decky-css-classes.json manifest and deduplicates candidate arrays. */
export function parseCssClassesManifest(value: unknown): CssClassesManifest {
  if (!isPlainObject(value)) throw new Error("Invalid CSS classes manifest");
  for (const key of Object.keys(value)) {
    if (key !== "schema" && key !== "revision" && key !== "classes") {
      throw new Error(`Unexpected CSS classes manifest field: ${key}`);
    }
  }
  if (value.schema !== 1) throw new Error("Unsupported CSS classes manifest schema");
  if (!Number.isSafeInteger(value.revision) || (value.revision as number) < 1) {
    throw new Error("Invalid CSS classes manifest revision");
  }
  if (!isPlainObject(value.classes)) throw new Error("Invalid CSS classes map");

  const entries = Object.entries(value.classes);
  if (entries.length > MAX_KEYS) throw new Error("CSS classes manifest exceeds key limit");

  const classes: Record<string, string[]> = Object.create(null);
  for (const [key, rawCandidates] of entries) {
    if (!isSafeKey(key)) throw new Error(`Invalid CSS classes key: ${key}`);
    if (!Array.isArray(rawCandidates) || rawCandidates.length === 0 || rawCandidates.length > MAX_CANDIDATES_PER_KEY) {
      throw new Error(`Invalid candidate list for CSS class key: ${key}`);
    }
    const deduped: string[] = [];
    for (const candidate of rawCandidates) {
      if (!isValidCssIdent(candidate)) {
        throw new Error(`Invalid CSS class identifier for key ${key}`);
      }
      if (!deduped.includes(candidate)) deduped.push(candidate);
    }
    classes[key] = deduped;
  }
  return { schema: 1, revision: value.revision as number, classes };
}

const isSteamCssHref = (href: unknown): boolean => {
  if (typeof href !== "string" || !href) return false;
  try {
    return new URL(href, "https://steamloopback.host").pathname.includes("/css/");
  } catch {
    return href.includes("/css/");
  }
};

const extractClassTokensFromSelector = (selectorText: string, out: Set<string>): void => {
  const re = /\.(-?[A-Za-z_][A-Za-z0-9_-]*)/g;
  let match: RegExpExecArray | null;
  while ((match = re.exec(selectorText)) !== null) {
    out.add(match[1]);
  }
};

const collectRuleTokens = (rules: ArrayLike<CssRuleLike>, out: Set<string>): void => {
  for (let i = 0; i < rules.length; i++) {
    const rule = rules[i];
    if (!rule || typeof rule !== "object") continue;
    if (typeof rule.selectorText === "string" && rule.selectorText.includes(".")) {
      extractClassTokensFromSelector(rule.selectorText, out);
    }
    let nested: ArrayLike<CssRuleLike> | null | undefined;
    try {
      nested = rule.cssRules;
    } catch {
      nested = null;
    }
    if (nested && typeof nested.length === "number" && nested.length > 0) {
      collectRuleTokens(nested, out);
    }
  }
};

/**
 * Resolves each semantic key to the active Steam CSS class present in loaded `/css/` stylesheets.
 *
 * Uses cross-window-safe property checks (never `instanceof CSSStyleSheet`) so sheets owned by
 * Steam's SP popup window work identically to the caller's window. When Steam `/css/` sheets are
 * present, unmatched keys are omitted rather than returning stale hashes; when no `/css/` sheets
 * are present yet, falls back to each key's first candidate and sets `sawSteamSheets: false`.
 */
export function selectActiveCssClasses(
  candidates: Record<string, readonly string[]>,
  styleSheets: ArrayLike<StyleSheetLike> | null | undefined,
  options?: { keys?: readonly string[] },
): ActiveCssClassesResult {
  const activeTokens = new Set<string>();
  let sawSteamSheets = false;
  let pendingSheets = false;

  if (styleSheets && typeof styleSheets.length === "number") {
    for (let i = 0; i < styleSheets.length; i++) {
      const sheet = styleSheets[i];
      if (!sheet || typeof sheet !== "object" || !isSteamCssHref(sheet.href)) continue;
      sawSteamSheets = true;
      let rules: ArrayLike<CssRuleLike> | null | undefined;
      try {
        rules = sheet.cssRules;
      } catch {
        pendingSheets = true;
        continue;
      }
      if (!rules || typeof rules.length !== "number" || rules.length === 0) {
        pendingSheets = true;
        continue;
      }
      collectRuleTokens(rules, activeTokens);
    }
  }

  const keyList = options?.keys ?? Object.keys(candidates);
  const classes: Record<string, string> = {};
  for (const key of keyList) {
    if (!isSafeKey(key) || !Object.prototype.hasOwnProperty.call(candidates, key)) continue;
    const list = candidates[key];
    if (!Array.isArray(list) || list.length === 0) continue;
    if (!sawSteamSheets) {
      const first = list.find(isValidCssIdent);
      if (first) classes[key] = first;
      continue;
    }
    for (const candidate of list) {
      if (isValidCssIdent(candidate) && activeTokens.has(candidate)) {
        classes[key] = candidate;
        break;
      }
    }
  }

  return { classes, sawSteamSheets, pendingSheets };
}

const emptyManifest = (): CssClassesManifest => ({ schema: 1, revision: 0, classes: Object.create(null) });

const equalManifest = (a: CssClassesManifest, b: CssClassesManifest): boolean => {
  if (a.schema !== b.schema || a.revision !== b.revision) return false;
  const aKeys = Object.keys(a.classes);
  const bKeys = Object.keys(b.classes);
  if (aKeys.length !== bKeys.length) return false;
  for (const key of aKeys) {
    const av = a.classes[key];
    const bv = b.classes[key];
    if (!bv || av.length !== bv.length) return false;
    for (let i = 0; i < av.length; i++) {
      if (av[i] !== bv[i]) return false;
    }
  }
  return true;
};

const equalRecord = (a: Record<string, string>, b: Record<string, string>): boolean => {
  const aKeys = Object.keys(a);
  const bKeys = Object.keys(b);
  if (aKeys.length !== bKeys.length) return false;
  for (const key of aKeys) {
    if (a[key] !== b[key]) return false;
  }
  return true;
};

/**
 * Self-updating runtime for Steam CSS class candidates from `decky-css-classes.json`.
 * Mirrors `createExtrasRuntime`: validates before caching, enforces a 64 KiB stream cap,
 * preserves last-good data on error, and matches candidates against active Steam `/css/` sheets.
 */
export function createCssClassesRuntime(options: CssClassesRuntimeOptions = {}) {
  const bundled = options.bundled !== undefined ? parseCssClassesManifest(options.bundled) : emptyManifest();
  const url = options.url ?? CSS_CLASSES_URL;
  const cacheKey = options.cacheKey ?? DEFAULT_CACHE_KEY;
  const fetcher = options.fetch ?? globalThis.fetch;
  const getStorage = options.storage ?? (() => {
    try { return typeof window === "undefined" ? null : window.localStorage; }
    catch { return null; }
  });
  const getSheets = options.styleSheets ?? (() =>
    typeof document === "undefined" ? null : (document.styleSheets as unknown as ArrayLike<StyleSheetLike>)
  );
  const now = options.now ?? Date.now;
  const setTimer = options.setTimer ?? ((callback, delay) => globalThis.setTimeout(callback, delay));
  const clearTimer = options.clearTimer ?? ((timer) => globalThis.clearTimeout(timer as ReturnType<typeof setTimeout>));

  let manifest: CssClassesManifest = bundled;
  let active: ActiveCssClassesResult = { classes: {}, sawSteamSheets: false, pendingSheets: false };
  let initialized = false;
  let disposed = false;
  let attempted = false;
  let nextRefreshAt = 0;
  let inFlight: Promise<boolean> | null = null;
  let refreshTimer: TimerToken;
  let refreshTimerActive = false;
  let requestTimer: TimerToken;
  let requestTimerActive = false;
  let requestController: AbortController | null = null;
  const subscribers = new Set<() => void>();

  function cachedManifest(): CssClassesManifest | null {
    try {
      const raw = getStorage()?.getItem(cacheKey);
      if (!raw || raw.length > MAX_MANIFEST_BYTES || new TextEncoder().encode(raw).byteLength > MAX_MANIFEST_BYTES) {
        return null;
      }
      return parseCssClassesManifest(JSON.parse(raw));
    } catch {
      return null;
    }
  }

  function recompute(): boolean {
    let sheets: ArrayLike<StyleSheetLike> | null | undefined;
    try { sheets = getSheets(); }
    catch { sheets = null; }
    const next = selectActiveCssClasses(manifest.classes, sheets, options.keys ? { keys: options.keys } : undefined);
    const changed = !equalRecord(active.classes, next.classes)
      || active.sawSteamSheets !== next.sawSteamSheets
      || active.pendingSheets !== next.pendingSheets;
    active = next;
    return changed;
  }

  function initialize(): void {
    if (initialized || disposed) return;
    initialized = true;
    const cached = cachedManifest();
    if (cached && cached.revision > bundled.revision) {
      manifest = cached;
    }
    recompute();
  }

  function notify(): void {
    for (const subscriber of subscribers) {
      try { subscriber(); }
      catch { /* A subscriber failure cannot invalidate resolved classes. */ }
    }
  }

  function clearScheduledRefresh(): void {
    if (!refreshTimerActive) return;
    clearTimer(refreshTimer);
    refreshTimerActive = false;
  }

  function scheduleRefresh(): void {
    if (disposed || !subscribers.size || refreshTimerActive || inFlight) return;
    const delay = Math.max(0, nextRefreshAt - now());
    refreshTimerActive = true;
    refreshTimer = setTimer(() => {
      refreshTimerActive = false;
      if (subscribers.size && !disposed) void refresh();
    }, delay);
  }

  function start(): void {
    if (disposed) return;
    initialize();
    if (inFlight) return;
    if (!attempted || now() >= nextRefreshAt) void refresh();
    else scheduleRefresh();
  }

  async function download(): Promise<void> {
    const controller = new AbortController();
    requestController = controller;
    requestTimerActive = true;
    requestTimer = setTimer(() => controller.abort(), REQUEST_TIMEOUT_MS);
    let reader: ReadableStreamDefaultReader<Uint8Array> | undefined;
    try {
      const response = await fetcher(url, { cache: "no-cache", signal: controller.signal });
      if (!response.ok) throw new Error(`CSS classes download returned HTTP ${response.status}`);
      const contentLength = response.headers.get("content-length");
      if (contentLength !== null && Number(contentLength) > MAX_MANIFEST_BYTES) {
        throw new Error("CSS classes manifest exceeds 64 KiB");
      }
      if (!response.body) throw new Error("CSS classes response has no readable body");
      reader = response.body.getReader();
      const decoder = new TextDecoder("utf-8", { fatal: true });
      const chunks: string[] = [];
      let size = 0;
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        size += value.byteLength;
        if (size > MAX_MANIFEST_BYTES) throw new Error("CSS classes manifest exceeds 64 KiB");
        chunks.push(decoder.decode(value, { stream: true }));
      }
      if (controller.signal.aborted || disposed) throw new Error("CSS classes request was aborted");
      chunks.push(decoder.decode());
      const candidate = parseCssClassesManifest(JSON.parse(chunks.join("")));
      if (candidate.revision < manifest.revision) throw new Error("CSS classes manifest revision is stale");
      if (candidate.revision === manifest.revision && manifest.revision > 0 && !equalManifest(candidate, manifest)) {
        throw new Error("CSS classes manifest changed without a revision bump");
      }
      if (candidate.revision > manifest.revision) {
        manifest = candidate;
        try { getStorage()?.setItem(cacheKey, JSON.stringify(candidate)); }
        catch { /* Storage is optional; in-memory candidates remain usable. */ }
        if (recompute()) notify();
      }
    } catch (error) {
      try { void reader?.cancel().catch(() => {}); } catch { /* Stream may already be closed. */ }
      throw error;
    } finally {
      if (requestTimerActive) clearTimer(requestTimer);
      requestTimerActive = false;
      if (requestController === controller) requestController = null;
    }
  }

  function refresh(): Promise<boolean> {
    if (disposed) return Promise.resolve(false);
    initialize();
    if (inFlight) return inFlight;
    clearScheduledRefresh();
    attempted = true;
    const request = download().then(
      () => { nextRefreshAt = now() + REFRESH_MS; return true; },
      () => { nextRefreshAt = now() + RETRY_MS; return false; },
    ).finally(() => {
      inFlight = null;
      if (subscribers.size) scheduleRefresh();
    });
    inFlight = request;
    return request;
  }

  return {
    get(key: string): string | null {
      initialize();
      return Object.prototype.hasOwnProperty.call(active.classes, key) ? active.classes[key] : null;
    },
    getAll(): Readonly<Record<string, string>> {
      initialize();
      return { ...active.classes };
    },
    status(): Readonly<{ sawSteamSheets: boolean; pendingSheets: boolean; revision: number }> {
      initialize();
      return { sawSteamSheets: active.sawSteamSheets, pendingSheets: active.pendingSheets, revision: manifest.revision };
    },
    rescan(): boolean {
      initialize();
      const changed = recompute();
      if (changed) notify();
      return changed;
    },
    start,
    refresh,
    subscribe(listener: () => void): () => void {
      if (disposed) return () => {};
      subscribers.add(listener);
      initialize();
      listener();
      start();
      return () => {
        subscribers.delete(listener);
        if (!subscribers.size) clearScheduledRefresh();
      };
    },
    dispose(): void {
      if (disposed) return;
      disposed = true;
      clearScheduledRefresh();
      subscribers.clear();
      if (requestTimerActive) clearTimer(requestTimer);
      requestTimerActive = false;
      requestController?.abort();
    },
  };
}
