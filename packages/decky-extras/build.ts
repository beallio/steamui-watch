#!/usr/bin/env bun
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { resolve } from "node:path";
import { parseArgs } from "node:util";
import { setInstallVersion } from "./install_links";
import { componentsOf, parseManifest } from "./match";

const { values } = parseArgs({ options: { outdir: { type: "string" } }, strict: true, allowPositionals: false });
const sourceDir = import.meta.dir;
const outdir = resolve(values.outdir ?? resolve(sourceDir, "dist"));
const manifest = parseManifest(JSON.parse(await readFile(resolve(sourceDir, "extras.json"), "utf8")));
const names = Object.keys(componentsOf(manifest));
const valueNames = Object.keys(manifest.extras).filter((name) => !names.includes(name));
const union = (list: string[]) => list.map((name) => JSON.stringify(name)).join(" | ") || "never";
const declaration = `import type * as React from "react";

export type ExtraName = ${union(names)};
export type SteamValueName = ${union(valueNames)};
export type ExtraProps = Record<string, unknown>;
export type ExtraComponent = React.ComponentType<ExtraProps> | React.ExoticComponent<ExtraProps>;
export type ExtraWrapper = React.ForwardRefExoticComponent<ExtraProps & React.RefAttributes<unknown>>;
export type Extras = { readonly [Name in ExtraName]: ExtraWrapper };
export declare const extras: Extras;
export declare function findExtra(name: ExtraName): ExtraComponent | null;
export declare function findSteamValue(name: SteamValueName): unknown;
export declare function refreshExtras(): Promise<boolean>;
export declare function stopExtrasUpdates(): void;
export type SteamIconProps = { name: string; size?: number; fallback?: React.ReactNode; [prop: string]: unknown };
export type IconBrowserProps = { onSelect?: (name: string, snippet: string) => void };
export declare function findSteamIcon(name: string): React.ComponentType<Record<string, unknown>> | React.ExoticComponent<Record<string, unknown>> | null;
export declare function steamIconNames(): string[];
export declare function SteamIcon(props: SteamIconProps): React.ReactElement | null;
export declare function IconBrowser(props: IconBrowserProps): React.ReactElement;
export type SortOption<T extends string = string> = { label: string; value: T };
export type ListHeaderProps<T extends string = string> = {
  label: React.ReactNode;
  count?: number;
  /** The sort selector appears only with sortOptions, sort and onSortChange. */
  sortOptions?: readonly SortOption<T>[];
  sort?: T;
  /** NoInfer (TypeScript 5.4+): T comes from sortOptions and sort, so a useState setter fits. */
  onSortChange?: (value: NoInfer<T>) => void;
  /** The direction button appears only with descending and onDescendingChange. */
  descending?: boolean;
  onDescendingChange?: (descending: boolean) => void;
  ascendingLabel?: string;
  descendingLabel?: string;
};
export declare function ListHeader<T extends string = string>(props: ListHeaderProps<T>): React.ReactElement;
export type DetailItem = { icon?: string; text: React.ReactNode };
export type DetailRowProps = { title: React.ReactNode; details?: readonly DetailItem[]; value?: React.ReactNode; actions?: React.ReactNode };
export declare function DetailRow(props: DetailRowProps): React.ReactElement;
export declare const tokens: {
  color: { textPrimary: string; textBody: string; textSecondary: string; divider: string };
  text: { title: React.CSSProperties; caps: React.CSSProperties };
  /** Render css in a style element once, and pass className as a Focusable's focusClassName. */
  focusRing: { className: string; css: string };
};
export declare const CSS_CLASSES_URL: string;
export type CssClassesManifest = { schema: 1; revision: number; classes: Record<string, string[]> };
export type CssRuleLike = { selectorText?: unknown; cssRules?: ArrayLike<CssRuleLike> | null };
export type StyleSheetLike = { href?: string | null; cssRules?: ArrayLike<CssRuleLike> | null };
export type ActiveCssClassesResult = { classes: Record<string, string>; sawSteamSheets: boolean; pendingSheets: boolean };
export type CssClassesRuntimeOptions = {
  bundled?: unknown;
  url?: string;
  cacheKey?: string;
  keys?: readonly string[];
  styleSheets?: () => ArrayLike<StyleSheetLike> | null | undefined;
  fetch?: typeof fetch;
  storage?: () => Pick<Storage, "getItem" | "setItem"> | null;
  now?: () => number;
  setTimer?: (callback: () => void, delay: number) => unknown;
  clearTimer?: (timer: unknown) => void;
};
export declare function parseCssClassesManifest(value: unknown): CssClassesManifest;
export declare function selectActiveCssClasses(
  candidates: Record<string, readonly string[]>,
  styleSheets: ArrayLike<StyleSheetLike> | null | undefined,
  options?: { keys?: readonly string[] },
): ActiveCssClassesResult;
export declare function createCssClassesRuntime(options?: CssClassesRuntimeOptions): {
  get(key: string): string | null;
  getAll(): Readonly<Record<string, string>>;
  status(): Readonly<{ sawSteamSheets: boolean; pendingSheets: boolean; revision: number }>;
  rescan(): boolean;
  start(): void;
  refresh(): Promise<boolean>;
  subscribe(listener: () => void): () => void;
  dispose(): void;
};
`;

await mkdir(outdir, { recursive: true });
const result = await Bun.build({
  entrypoints: [resolve(sourceDir, "index.ts")],
  outdir,
  target: "browser",
  format: "esm",
  external: ["react", "@decky/ui"],
});
if (!result.success) throw new Error(result.logs.map((log) => log.message).join("\n"));
const packageJson = JSON.parse(await readFile(resolve(sourceDir, "package.json"), "utf8"));
await Promise.all([
  writeFile(resolve(outdir, "index.d.ts"), declaration),
  writeFile(resolve(outdir, "package.json"), `${JSON.stringify(packageJson, null, 2)}\n`),
  // The repository's link moves only after the release exists; the packaged copy names its own version.
  writeFile(resolve(outdir, "README.md"), setInstallVersion(await readFile(resolve(sourceDir, "README.md"), "utf8"), packageJson.version)),
]);
