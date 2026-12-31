#!/usr/bin/env bun
// `install_links.ts VERSION` points the install commands in README.md and GUIDE.md at that release.
import { readFile, writeFile } from "node:fs/promises";
import { resolve } from "node:path";

const LINK = /decky-extras-v[\d.]+\/beallio-decky-extras-[\d.]+\.tgz/g;

export function setInstallVersion(text: string, version: string): string {
  if (!/^\d+\.\d+\.\d+$/.test(version)) throw new Error(`not a release version: ${version}`);
  if (text.search(LINK) < 0) throw new Error("no decky-extras install link found");
  return text.replace(LINK, `decky-extras-v${version}/beallio-decky-extras-${version}.tgz`);
}

if (import.meta.main) {
  for (const name of ["README.md", "GUIDE.md"]) {
    const file = resolve(import.meta.dir, name);
    await writeFile(file, setInstallVersion(await readFile(file, "utf8"), process.argv[2] ?? ""));
  }
}
