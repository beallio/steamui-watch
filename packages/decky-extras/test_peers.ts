import { mock } from "bun:test";

class FakeReactComponent {
  props: unknown;

  constructor(props: unknown) {
    this.props = props;
  }
}

export const Clock = function Clock() {};
const uiIcons = { Clock };

// Bun shares mock.module across test files in the same run; register the Steam peer mocks once
// so execution order between icons.test.ts and patterns.test.ts cannot clobber each other.
mock.module("react", () => ({
  Component: FakeReactComponent,
  Fragment: Symbol.for("react.fragment"),
  createElement: () => null,
  forwardRef: (component: unknown) => component,
  useEffect: () => undefined,
  useState: (value: unknown) => [value, () => undefined],
}));
mock.module("@decky/ui", () => ({
  IconsModule: uiIcons,
  createModuleMapping: () => new Map(),
}));
mock.module("./index", () => ({ findSteamValue: () => null }));
