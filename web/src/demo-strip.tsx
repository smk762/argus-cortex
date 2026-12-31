// The Dragonhound Labs family bar on the hosted demos, as React. The links, labels and mark come from the app's own
// vendored dh-strip.mjs, and the styles from its dh-strip.css, so a re-sync of those reaches the page with no edit here.
import type { ReactElement } from "react";

export interface StripLink<Site extends string = string> {
  readonly site: Site;
  readonly label: string;
  readonly href: string;
}

/** The parts of dh-strip.mjs's `strip` that are rendered. */
export interface StripData<Site extends string = string, Label extends string = string> {
  readonly ariaLabel: string;
  readonly home: StripLink<Site>;
  readonly links: readonly StripLink<Site>[];
  readonly label: string;
  readonly defaultLabel: Label;
  readonly labelSuffixes: Readonly<Record<Label, string>>;
  readonly markPath: string;
}

export interface DemoStripProps<Site extends string, Label extends string> {
  /** `strip` from the app's vendored dh-strip.mjs. */
  strip: StripData<Site, Label>;
  /** This site. Its link is marked current. */
  current: NoInfer<Site>;
  /** Which label suffix to show. Leave it out for the strip's default. */
  label?: NoInfer<Label>;
}

/** The strip, as dh-strip.mjs's own `stripHtml({ current, label })` writes it, with `data-dh-site` on the `<nav>` too. */
export function DemoStrip<Site extends string, Label extends string>({
  strip,
  current,
  label = strip.defaultLabel,
}: DemoStripProps<Site, Label>): ReactElement {
  const { home } = strip;
  const page = (site: Site) => (site === current ? "page" : undefined);
  return (
    <nav className="dh-strip" aria-label={strip.ariaLabel} data-dh-site={current}>
      <a className="dh-strip-home" href={home.href} data-dh-site={home.site} aria-current={page(home.site)}>
        <svg className="dh-strip-mark" viewBox="0 0 100 100" width="18" height="18" aria-hidden="true" focusable="false">
          <path fillRule="evenodd" d={strip.markPath} />
        </svg>
        <span className="dh-strip-name">{home.label}</span>
      </a>
      <ul className="dh-strip-links">
        {strip.links.map((link) => (
          <li key={link.site}>
            <a href={link.href} data-dh-site={link.site} aria-current={page(link.site)}>
              {link.label}
            </a>
          </li>
        ))}
      </ul>
      <p className="dh-strip-label">
        {strip.label}
        <span className="dh-strip-more">{strip.labelSuffixes[label]}</span>
      </p>
    </nav>
  );
}
