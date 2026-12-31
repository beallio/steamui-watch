#!/usr/bin/env bun
// `install_links.ts VERSION` points the install commands in README.md and GUIDE.md at that release, if it is
// the version in the package.json beside this file.
import { readFile, writeFile } from "node:fs/promises";
import { resolve } from "node:path";

const LINK = /decky-extras-v[\d.]+\/beallio-decky-extras-[\d.]+\.tgz/g;

export function setInstallVersion(text: string, version: string): string {
  if (!/^\d+\.\d+\.\d+$/.test(version)) throw new Error(`not a release version: ${version}`);
  if (text.search(LINK) < 0) throw new Error("no decky-extras install link found");
  return text.replace(LINK, `decky-extras-v${version}/beallio-decky-extras-${version}.tgz`);
}

if (import.meta.main) {
  const version = process.argv[2] ?? "";
  const current = JSON.parse(await readFile(resolve(import.meta.dir, "package.json"), "utf8")).version;
  // A re-run of an old workflow must not move the links back. The check is here, not in the workflow, because
  // a re-run uses its old workflow file but runs this script from a fresh clone of main.
  if (version !== current) {
    console.log(`install links not changed: main has ${current}, this run has ${version}`);
    process.exit();
  }
  for (const name of ["README.md", "GUIDE.md"]) {
    const file = resolve(import.meta.dir, name);
    await writeFile(file, setInstallVersion(await readFile(file, "utf8"), version));
  }
}
