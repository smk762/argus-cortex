// Runs against dist/, the code that is published. Each app also compares its strip with its vendored stripHtml().
import assert from "node:assert/strict";
import { test } from "node:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { DemoStrip, type DemoStripProps, type StripData } from "../dist/demo-strip.js";

type Site = "lab" | "one" | "two";
type Label = "recorded" | "browser";

const strip: StripData<Site, Label> = {
  ariaLabel: "Lab demos",
  home: { site: "lab", label: "The Lab", href: "https://lab.example/" },
  links: [
    { site: "one", label: "One", href: "https://one.example/" },
    { site: "two", label: "Two & more", href: "https://two.example/" },
  ],
  label: "Live demo",
  defaultLabel: "recorded",
  labelSuffixes: { recorded: " · recorded output", browser: " · runs in your browser" },
  markPath: "M0 0Z",
};

const render = (props: Omit<DemoStripProps<Site, Label>, "strip">) =>
  renderToStaticMarkup(createElement(DemoStrip<Site, Label>, { strip, ...props }));

const current = (html: string) => [...html.matchAll(/<a [^>]*aria-current="page"[^>]*>/g)].map(([a]) => /data-dh-site="(\w+)"/.exec(a)?.[1]);

test("renders the strip's markup", () => {
  assert.equal(
    render({ current: "one" }),
    '<nav class="dh-strip" aria-label="Lab demos" data-dh-site="one">' +
      '<a class="dh-strip-home" href="https://lab.example/" data-dh-site="lab">' +
      '<svg class="dh-strip-mark" viewBox="0 0 100 100" width="18" height="18" aria-hidden="true" focusable="false">' +
      '<path fill-rule="evenodd" d="M0 0Z"></path></svg><span class="dh-strip-name">The Lab</span></a>' +
      '<ul class="dh-strip-links">' +
      '<li><a href="https://one.example/" data-dh-site="one" aria-current="page">One</a></li>' +
      '<li><a href="https://two.example/" data-dh-site="two">Two &amp; more</a></li></ul>' +
      '<p class="dh-strip-label">Live demo<span class="dh-strip-more"> · recorded output</span></p></nav>',
  );
});

test("marks only this site's link current, the home link included", () => {
  assert.deepEqual(current(render({ current: "two" })), ["two"]);
  assert.deepEqual(current(render({ current: "lab" })), ["lab"]);
});

test("shows the suffix that label picks, and only that one", () => {
  const html = render({ current: "one", label: "browser" });
  assert.match(html, /<span class="dh-strip-more"> · runs in your browser<\/span>/);
  assert.doesNotMatch(html, /recorded output/);
});

test("a site or label the strip doesn't list is a type error", () => {
  // @ts-expect-error: "three" is not a site of this strip.
  createElement(() => DemoStrip({ strip, current: "three" }));
  // @ts-expect-error: "live" is not one of its labels.
  createElement(() => DemoStrip({ strip, current: "one", label: "live" }));
});
