// Runs against dist/, the code that is published.
import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { denylistFromEnv, opsecFindings, parseDenylist } from "../dist/opsec.js";
import { ALLOWED, REFUSED, WITH_OPTIONS } from "./opsec.cases.ts";

describe("the case table", () => {
  for (const [text, ...expected] of REFUSED) {
    it(`refuses ${text}`, () => {
      assert.deepEqual(
        opsecFindings(text, []),
        expected.map(([rule, match]) => ({ rule, match, line: 1 })),
      );
    });
  }
  for (const text of ALLOWED) it(`allows ${text}`, () => assert.deepEqual(opsecFindings(text, []), []));
  for (const [text, options, rules] of WITH_OPTIONS) {
    it(`${JSON.stringify(options)}: ${text}`, () => {
      assert.deepEqual(opsecFindings(text, [], options).map((f) => f.rule), rules);
    });
  }
});

describe("addresses EMAIL cannot fully match", () => {
  it("still reports a long local part, a long label, and a many-label domain", () => {
    const hidden = [
      `${"a".repeat(65)}@realmail.net`,
      `user@${"a".repeat(64)}.com`,
      "x@a.b.c.d.e.f.g.h.i.test.corp.com",
    ];
    for (const text of hidden) {
      assert.notDeepEqual(opsecFindings(text, []), [], text);
    }
  });
});

describe("the denylist", () => {
  it("is reported by entry number and line, never by term, once per line", () => {
    assert.deepEqual(opsecFindings("ok\nthe Secret-Host box, SECRET-HOST", ["other", "secret-host"]), [
      { rule: "denylist", match: "denylist entry #2", line: 2 },
    ]);
  });

  it("hides any finding that contains or overlaps a term", () => {
    const found = opsecFindings("/home/alice/notes /home/bob/x bob@ali.net", ["alice", "x bob@ali"]);
    assert.deepEqual(found.map((f) => f.match), [
      "<redacted: denylist entry #1>",
      "/home/bob",
      "<redacted: denylist entry #2>",
      "denylist entry #1",
      "denylist entry #2",
    ]);
    assert.doesNotMatch(JSON.stringify(found), /ali/);
  });

  it("hides every overlapping occurrence of a term", () => {
    assert.doesNotMatch(JSON.stringify(opsecFindings("aba /home/ababa", ["aba"])), /ab/);
  });

  it("keeps its place when lowercasing would change the text's length, and reads a term literally", () => {
    assert.deepEqual(opsecFindings(`${"İ".repeat(20)} /home/bob\nab`, ["AB"]).map((f) => [f.rule, f.match, f.line]), [
      ["home-path", "/home/bob", 1],
      ["denylist", "denylist entry #1", 2],
    ]);
    assert.deepEqual(opsecFindings("axb", ["a.b"]), []);
    assert.equal(opsecFindings("a.b $(c) [d]", ["a.b", "$(c)", "[d]"]).length, 3);
  });

  it("is required, and may hold no blank term", () => {
    const loose = opsecFindings as unknown as (text: string, denylist?: unknown) => unknown;
    assert.throws(() => loose("text"), TypeError);
    assert.throws(() => loose("text", "alice"), TypeError);
    for (const blank of ["", " "]) assert.throws(() => loose("text", ["alice", blank]), TypeError);
  });

  it("is parsed from commas and newlines", () => {
    assert.deepEqual(parseDenylist(" alpha, beta\r\ngamma\n,"), ["alpha", "beta", "gamma"]);
    assert.deepEqual(parseDenylist(undefined), []);
  });
});

describe("denylistFromEnv", () => {
  it("fails closed in GitHub Actions, or where the caller requires it", () => {
    for (const OPSEC_DENYLIST of [undefined, "", " ,\n"]) {
      assert.throws(() => denylistFromEnv({ GITHUB_ACTIONS: "true", OPSEC_DENYLIST }), /OPSEC_DENYLIST/);
      assert.throws(() => denylistFromEnv({ OPSEC_DENYLIST }, { required: true }), /OPSEC_DENYLIST/);
    }
    assert.throws(() => denylistFromEnv({ GITHUB_ACTIONS: "true", OPSEC_NO_DENYLIST: "0" }), /OPSEC_DENYLIST/);
  });

  it("runs without one locally, or on an explicit opt-out", () => {
    assert.deepEqual(denylistFromEnv({}), []);
    assert.deepEqual(denylistFromEnv({ GITHUB_ACTIONS: "true", OPSEC_NO_DENYLIST: "1" }), []);
  });

  it("reads another variable when told to", () => {
    assert.deepEqual(denylistFromEnv({ DOCS_OPSEC_DENYLIST: "a, b" }, { variable: "DOCS_OPSEC_DENYLIST" }), ["a", "b"]);
    assert.throws(() => denylistFromEnv({ GITHUB_ACTIONS: "true" }, { variable: "DOCS_OPSEC_DENYLIST" }), /DOCS_OPSEC/);
  });
});

describe("cost", () => {
  const hostile: Record<string, string> = {
    "a long run with no @": "a.".repeat(200_000),
    backslashes: "\\".repeat(200_000),
    "IPv6-like groups": "fd00:".repeat(80_000),
    tildes: "~a".repeat(200_000),
    slashes: "C:" + "/".repeat(200_000),
    "many hits": "host 10.0.0.1 and pad\n".repeat(20_000),
    "version-like names": "a@1.0.0-rc" + ".1".repeat(100_000) + "x",
  };
  for (const [name, text] of Object.entries(hostile)) {
    it(`stays linear on ${name}`, () => {
      const started = performance.now();
      opsecFindings(text, ["secret"]);
      const ms = performance.now() - started;
      assert.ok(ms < 2000, `${Math.round(ms)} ms`);
    });
  }
});
