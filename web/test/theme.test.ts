// Runs against dist/, the code that is published.
import assert from "node:assert/strict";
import { afterEach, test } from "node:test";

import { effectiveScheme, serverScheme, subscribeScheme, type DhTheme, type Scheme } from "../dist/theme.js";

const NAMES = ["window", "document", "matchMedia"] as const;

afterEach(() => {
  for (const name of NAMES) Reflect.deleteProperty(globalThis, name);
});

/** A page with these parts. `system` is left out for a browser with no `matchMedia`. */
function page({ dhTheme, dataTheme, system }: { dhTheme?: DhTheme; dataTheme?: string; system?: Scheme }) {
  const listeners = new Set<(event: unknown) => void>();
  let scheme = system;
  const globals: Record<(typeof NAMES)[number], unknown> = {
    window: { dhTheme },
    document: { documentElement: { dataset: { theme: dataTheme } } },
    matchMedia: system && ((query: string) => {
      assert.equal(query, "(prefers-color-scheme: dark)");
      return {
        get matches() {
          return scheme === "dark";
        },
        addEventListener: (_type: string, fn: (event: unknown) => void) => listeners.add(fn),
        removeEventListener: (_type: string, fn: (event: unknown) => void) => listeners.delete(fn),
      };
    }),
  };
  for (const name of NAMES) Object.defineProperty(globalThis, name, { value: globals[name], configurable: true });
  return {
    listeners,
    setSystem(next: Scheme) {
      scheme = next;
      for (const fn of listeners) fn({ matches: next === "dark" });
    },
  };
}

function script(effective: Scheme) {
  const listeners = new Set<Parameters<DhTheme["subscribe"]>[0]>();
  const dhTheme: DhTheme = {
    get: () => null,
    effective: () => effective,
    set: () => assert.fail("the theme was written"),
    subscribe: (fn) => {
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
  };
  return { dhTheme, listeners };
}

test("dh-theme.js answers when it ran, whatever the page and system say", () => {
  page({ dhTheme: script("dark").dhTheme, dataTheme: "light", system: "light" });
  assert.equal(effectiveScheme(), "dark");
});

const FALLBACKS: [name: string, dataTheme: string | undefined, system: Scheme | undefined, want: Scheme][] = [
  ["data-theme dark over a light system", "dark", "light", "dark"],
  ["data-theme light over a dark system", "light", "dark", "light"],
  ["a dark system", undefined, "dark", "dark"],
  ["a light system", undefined, "light", "light"],
  ["a data-theme that is no scheme", "sepia", "dark", "dark"],
  ["no matchMedia", undefined, undefined, "light"],
  ["data-theme with no matchMedia", "dark", undefined, "dark"],
];
for (const [name, dataTheme, system, want] of FALLBACKS) {
  test(`without dh-theme.js: ${name}`, () => {
    page({ dataTheme, system });
    assert.equal(effectiveScheme(), want);
  });
}

test("subscribes through dh-theme.js, not to the system as well", () => {
  const { dhTheme, listeners } = script("dark");
  const { listeners: systemListeners } = page({ dhTheme, system: "light" });
  const calls: unknown[][] = [];
  const stop = subscribeScheme((...args: unknown[]) => calls.push(args));
  assert.equal(systemListeners.size, 0);
  for (const fn of listeners) fn({ theme: "dark", stored: "dark", source: "toggle" });
  assert.deepEqual(calls, [[]]);
  stop();
  assert.equal(listeners.size, 0);
});

test("without dh-theme.js, follows the system's scheme until stopped", () => {
  const { listeners, setSystem } = page({ system: "light" });
  const seen: Scheme[] = [];
  const stop = subscribeScheme((...args: unknown[]) => {
    assert.deepEqual(args, []);
    seen.push(effectiveScheme());
  });
  setSystem("dark");
  setSystem("light");
  assert.deepEqual(seen, ["dark", "light"]);
  stop();
  assert.equal(listeners.size, 0);
});

test("without dh-theme.js or matchMedia, subscribing does nothing", () => {
  page({});
  subscribeScheme(() => assert.fail("called"))();
});

test("imports and renders on a server, which has no window", () => {
  assert.equal(typeof globalThis.window, "undefined");
  assert.equal(serverScheme(), "light");
});
