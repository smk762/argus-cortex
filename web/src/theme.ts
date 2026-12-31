// Reads the light/dark scheme that dh-theme.js, the script every web UI vendors, keeps. The script owns the choice: it
// sets `data-theme` on <html>, handles clicks on `[data-dh-theme-toggle]` and updates their `aria-pressed`. Nothing here
// writes any of those.

export type Scheme = "light" | "dark";

/** What dh-theme.js puts on `window.dhTheme`. */
export interface DhTheme {
  /** The stored choice, or null when the system's scheme is followed. */
  get(): Scheme | null;
  effective(): Scheme;
  set(theme: Scheme | null): void;
  subscribe(listener: (detail: { theme: Scheme; stored: Scheme | null; source: string }) => void): () => void;
}

declare global {
  interface Window {
    /** Missing when dh-theme.js did not run. */
    dhTheme?: DhTheme;
  }
}

/** The system's preference, or null where there is no `matchMedia` (jsdom, for one). */
const systemDark = () => (typeof matchMedia === "function" ? matchMedia("(prefers-color-scheme: dark)") : null);

/** The scheme on screen now. If dh-theme.js did not run: `data-theme`, then the system's, then light. */
export function effectiveScheme(): Scheme {
  if (window.dhTheme) return window.dhTheme.effective();
  const set = document.documentElement.dataset.theme;
  if (set === "light" || set === "dark") return set;
  return systemDark()?.matches ? "dark" : "light";
}

/** The scheme to render on the server, where the real one isn't known: light, until hydration reads it. */
export const serverScheme = (): Scheme => "light";

/**
 * Call `listener`, with no arguments, when the scheme may have changed. Returns the function that stops it.
 *
 * If dh-theme.js did not run, only a change of the system's scheme is reported.
 */
export function subscribeScheme(listener: () => void): () => void {
  const call = () => listener();
  if (window.dhTheme) return window.dhTheme.subscribe(call);
  const system = systemDark();
  system?.addEventListener("change", call);
  return () => system?.removeEventListener("change", call);
}
