import { expect, test } from "bun:test";
import {
  CSS_CLASSES_URL,
  createCssClassesRuntime,
  parseCssClassesManifest,
  selectActiveCssClasses,
  type StyleSheetLike,
} from "./cssClasses";

const manifest = (revision: number, classes: Record<string, string[]>) => ({
  schema: 1 as const,
  revision,
  classes,
});

const jsonResponse = (body: string, status = 200) =>
  new Response(body, { status, headers: { "content-type": "application/json" } });

test("parseCssClassesManifest validates schema, revision, keys, and CSS identifiers", () => {
  const parsed = parseCssClassesManifest(manifest(3, {
    "appdetailsachievementssection.AchievementsSection": ["_1s_9c", "_1s_9c", "z9A-b"],
  }));
  expect(parsed.revision).toBe(3);
  expect(parsed.classes["appdetailsachievementssection.AchievementsSection"]).toEqual(["_1s_9c", "z9A-b"]);

  for (const bad of [
    null,
    { schema: 2, revision: 1, classes: {} },
    { schema: 1, revision: 0, classes: {} },
    { schema: 1, revision: 1, classes: {}, extra: true },
    { schema: 1, revision: 1, classes: { "a.b": [] } },
    { schema: 1, revision: 1, classes: { "a.b": ["not valid!"] } },
    { schema: 1, revision: 1, classes: { "a.b": ["123startsWithDigit"] } },
    { schema: 1, revision: 1, classes: { constructor: ["_abc"] } },
  ]) {
    expect(() => parseCssClassesManifest(bad)).toThrow();
  }
});

test("selectActiveCssClasses matches nested rules across Steam /css/ sheets and omits stale hashes", () => {
  const sheets: StyleSheetLike[] = [
    // Plugin inline stylesheet: ignored because it has no /css/ href.
    { href: null, cssRules: [{ selectorText: ".StaleHash" }] },
    // Steam /css/ stylesheet with top-level and nested @media / @layer rules.
    {
      href: "https://steamloopback.host/css/chunk~abc123.css",
      cssRules: [
        { selectorText: ".ActiveA:hover > ._Nested_1" },
        {
          cssRules: [
            { selectorText: ".ActiveB, .OtherThing" },
          ],
        },
      ],
    },
  ];

  const result = selectActiveCssClasses(
    {
      a: ["StaleHash", "ActiveA"],
      b: ["ActiveB"],
      missing: ["StaleHash"],
    },
    sheets,
  );

  expect(result.sawSteamSheets).toBe(true);
  expect(result.pendingSheets).toBe(false);
  expect(result.classes).toEqual({ a: "ActiveA", b: "ActiveB" });
});

test("selectActiveCssClasses flags pending loading sheets and falls back when no Steam sheets exist", () => {
  const throwingSheet: StyleSheetLike = {
    href: "https://steamloopback.host/css/loading.css",
    get cssRules() {
      throw new Error("SecurityError");
    },
  };
  const emptySheet: StyleSheetLike = {
    href: "https://steamloopback.host/css/empty.css",
    cssRules: [],
  };
  const loaded = selectActiveCssClasses({ k: ["_a"] }, [throwingSheet, emptySheet]);
  expect(loaded.sawSteamSheets).toBe(true);
  expect(loaded.pendingSheets).toBe(true);
  expect(loaded.classes).toEqual({});

  const fallback = selectActiveCssClasses({ k: ["_first", "_second"] }, [{ href: null, cssRules: [] }]);
  expect(fallback.sawSteamSheets).toBe(false);
  expect(fallback.classes).toEqual({ k: "_first" });
});

test("createCssClassesRuntime fetches with cache no-cache, caps at 64 KiB, persists, and rescans", async () => {
  const store = new Map<string, string>();
  const storage = () => ({
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => { store.set(k, v); },
  });
  let activeSheets: StyleSheetLike[] = [
    { href: "https://steamloopback.host/css/library.css", cssRules: [{ selectorText: ".NewHash" }] },
  ];
  const calls: Array<{ url: string; cache?: string }> = [];
  let nextResponse: Response = jsonResponse(JSON.stringify(manifest(2, { hero: ["NewHash", "OldHash"] })));
  const fetcher = (async (input: string | URL | Request, init?: RequestInit) => {
    calls.push({ url: String(input), cache: init?.cache });
    return nextResponse;
  }) as typeof fetch;

  const runtime = createCssClassesRuntime({
    bundled: manifest(1, { hero: ["OldHash"] }),
    fetch: fetcher,
    storage,
    styleSheets: () => activeSheets,
  });

  // Before download, OldHash is not in activeSheets so hero is omitted.
  expect(runtime.get("hero")).toBeNull();
  expect(await runtime.refresh()).toBe(true);
  expect(calls[0]).toEqual({ url: CSS_CLASSES_URL, cache: "no-cache" });
  expect(runtime.get("hero")).toBe("NewHash");
  expect(runtime.status().revision).toBe(2);
  expect(store.size).toBe(1);

  // Oversized response (> 64 KiB) is rejected and last-good state is preserved.
  nextResponse = jsonResponse(JSON.stringify(manifest(3, { hero: ["x".repeat(70_000)] })));
  expect(await runtime.refresh()).toBe(false);
  expect(runtime.get("hero")).toBe("NewHash");
  expect(runtime.status().revision).toBe(2);

  // Same-revision content mutation is rejected.
  nextResponse = jsonResponse(JSON.stringify(manifest(2, { hero: ["TamperedHash"] })));
  expect(await runtime.refresh()).toBe(false);
  expect(runtime.get("hero")).toBe("NewHash");

  // Rescan picks up newly loaded stylesheets and notifies subscribers.
  let notifications = 0;
  const unsub = runtime.subscribe(() => { notifications += 1; });
  activeSheets = [
    { href: "https://steamloopback.host/css/library.css", cssRules: [{ selectorText: ".OldHash" }] },
  ];
  expect(runtime.rescan()).toBe(true);
  expect(runtime.get("hero")).toBe("OldHash");
  expect(notifications).toBeGreaterThanOrEqual(2);
  unsub();
  runtime.dispose();
});
