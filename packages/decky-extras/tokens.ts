import type * as React from "react";

const title: React.CSSProperties = { fontSize: 16, fontWeight: 500, lineHeight: "20px" };
const caps: React.CSSProperties = { fontSize: 12, fontWeight: 700, lineHeight: "22px", letterSpacing: "0.5px", textTransform: "uppercase" };
const focusClass = "decky-extras-focus";

/** Steam's Gaming Mode look, as the patterns use it. Names are public API and follow semver. */
export const tokens = {
  // Steam's own color variables, with fallbacks where Steam does not set them.
  color: {
    textPrimary: "var(--gpSystemLightestGrey, #dcdedf)",
    textBody: "var(--gpSystemLighterGrey, #b8bcbf)",
    textSecondary: "var(--gpSystemLightGrey, #8b929a)",
    divider: "rgba(103, 112, 123, 0.3)",
  },
  text: { title, caps },
  // A plain Focusable has no gamepad focus ring of its own; Steam's controls do. The doubled class outranks
  // Steam's `div:focus { outline: none }`.
  focusRing: {
    className: focusClass,
    css: `.${focusClass}.${focusClass}{outline:2px solid rgba(255,255,255,0.8);outline-offset:2px;border-radius:4px}`,
  },
};
