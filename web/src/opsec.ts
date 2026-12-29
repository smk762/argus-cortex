/**
 * The opsec gate for published docs: finds text that names a private address, a home directory, a host path, a person
 * or a machine, or a term on the private denylist.
 *
 * It refuses, never redacts: the author swaps in a placeholder (`<GPU_HOST>`, `<LAN_HOST>`) or a container path.
 * Where a rule must guess, it reports: a false hit costs an edit, a missed one publishes a leak. Loopback, the
 * documentation address ranges and the reserved example domains name nothing real, so they pass.
 *
 * Text only. A caller with images or compressed files extracts their text first.
 */

export type OpsecRule =
  | "private-ip"
  | "link-local"
  | "home-path"
  | "server-path"
  | "email"
  | "user-at-host"
  | "denylist";

export interface OpsecFinding {
  rule: OpsecRule;
  /** What was found. Never a denylisted term, nor text that overlaps one. */
  match: string;
  /** 1-based. */
  line: number;
}

export interface OpsecOptions {
  /** Refuse `~/x` too. Off by default: it names no one, and the suite's docs use `~/.config/argus/suite.env`. */
  refuseTilde?: boolean;
  /** Refuse `user@host`, an ssh or scp target. On by default; turn it off for source code full of `name@tag` text. */
  userAtHost?: boolean;
}

interface Pattern {
  rule: OpsecRule;
  re: RegExp;
}

// Only a digit bounds an IPv4 address, so one glued to a word (`host_10.0.0.5`) counts. The lookahead consumes nothing,
// so every four-number window of a longer dotted run (`1.10.0.0.5`) is tried.
const IPV4 = /(?<!\d)(?=((\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3}))(?!\d))/g;

function ipv4Rule(a: number, b: number): OpsecRule | null {
  if (a === 10) return "private-ip";
  if (a === 172 && b >= 16 && b <= 31) return "private-ip";
  if (a === 192 && b === 168) return "private-ip";
  if (a === 100 && b >= 64 && b <= 127) return "private-ip"; // CGNAT, which Tailscale and other overlays use
  if (a === 169 && b === 254) return "link-local";
  return null;
}

// fe80::/10 (fe80 to febf) and fc00::/7. A letter before it is a word it is glued to; a digit or colon makes it part of
// a longer address. The address must end where hex does, so `fdcc::before` is a name, not `fdcc::bef`.
const IPV6 =
  /(?<![\d:])((?:fe[89ab][0-9a-f]|f[cd][0-9a-f]{2}):[0-9a-f:]*(?![0-9a-z:]))(?:%[\w.-]+)?(?:\/\d{1,3}(?!\d))?/gi;

/** Whether an IPv6 candidate says enough to be one: it has `::`, or three groups (`fd12:34:` is a word and a colon). */
function namesAnAddress(candidate: string): boolean {
  return candidate.includes("::") || candidate.replace(/:$/, "").split(":").length >= 3;
}

const NAME = String.raw`[\w.-]+`;
// A path starts after anything but a path or word character: `:`, `,`, `[`, `>` and `file://` all precede real ones,
// while `/data/mnt/x` and `https://site/home/x` only contain the word. In JSON and compiled scripts it can also follow an
// escape (`"\n/home/x"`), whose last character looks like a word.
const AFTER_ESCAPE = String.raw`(?<=\\(?:[nrtbfv0]|u[0-9A-Fa-f]{4}|x[0-9A-Fa-f]{2}))`;
const PATH_START = String.raw`(?:(?<![\w.~-])|${AFTER_ESCAPE})`;
// JSON may escape a slash.
const SEP = String.raw`\\?/`;

const PATTERNS: Pattern[] = [
  { rule: "home-path", re: new RegExp(String.raw`${PATH_START}/(?:home|root)${SEP}${NAME}`, "g") },
  // After a lone drive letter this is the Windows rule's.
  { rule: "home-path", re: new RegExp(String.raw`${PATH_START}(?<!(?<![A-Za-z0-9])[A-Za-z]:)/Users${SEP}${NAME}`, "g") },
  // Windows ignores case, and takes either separator, escaped or not.
  {
    rule: "home-path",
    re: new RegExp(String.raw`(?:(?<![A-Za-z0-9])|${AFTER_ESCAPE})[A-Z]:[\\/]+(?:Users|Documents and Settings)[\\/]+${NAME}`, "gi"),
  },
  // A share: `\\nas\Users\x`, `\\wsl$\Ubuntu\home\x`.
  {
    rule: "home-path",
    re: new RegExp(String.raw`(?<![A-Z]:|\\)\\+(?:home|root|Users|Documents and Settings)\\+${NAME}`, "gi"),
  },
  // Another user's home, `~name/`.
  { rule: "home-path", re: /(?<![\w.~/\\-])~[A-Za-z_][\w.-]*\//g },
  // Mount points that exist on one machine. A container path (`/data/x`, `/models`) is the documented alternative.
  { rule: "server-path", re: new RegExp(String.raw`${PATH_START}/(?:srv|mnt|media|volume\d+|var${SEP}www)${SEP}${NAME}`, "g") },
];

const TILDE: Pattern = { rule: "home-path", re: new RegExp(String.raw`(?<![\w.~/\\-])~[\\/]+${NAME}`, "g") };

// Starts only where a local part can, with each part length-bounded (RFC 5321), so a long run with no `@` is read once.
// The domain must end where a hostname ends: `\b` would stop at a dot and treat a truncated capture as the whole name.
const EMAIL_LOCAL = String.raw`[\w.%+-]{1,64}`;
const EMAIL_HOST = String.raw`[\w-]{1,63}(?:\.[\w-]{1,63}){0,8}\.[a-z]{2,63}`;
const EMAIL_END = String.raw`(?![\w.-])`;
const EMAIL = new RegExp(String.raw`(?<![\w.%+-])${EMAIL_LOCAL}@(${EMAIL_HOST})${EMAIL_END}`, "gi");
// RFC 2606 and 6761: an address here reaches no one.
const RESERVED_DOMAIN = /(?:^|\.)(?:example\.(?:com|net|org)|example|test|invalid|localhost)$/i;

// `user@host`, unless EMAIL already matched this address, or it is loopback or a package or action version. A version
// counts only when it is the whole name: more name after it, or an scp path, makes it a host. Four dotted numbers are
// an address, not a version. Deferring to EMAIL only when EMAIL actually matches keeps a too-long local part, a
// too-long label, or a domain EMAIL's `{0,8}` cap would truncate from passing both rules.
const EMAIL_AT = String.raw`${EMAIL_LOCAL}@${EMAIL_HOST}${EMAIL_END}`;
const PRERELEASE = String.raw`-(?:alpha|beta|canary|dev|experimental|next|nightly|pre|preview|rc)\d*`;
const FULL_VERSION = String.raw`v?\d+\.\d+\.\d+(?:${PRERELEASE}(?:[.-][0-9a-f]+)*|-\d+)?(?::\d+(?::\d+)?(?![/~]))?`;
const SHORT_VERSION = String.raw`v?\d+(?:(?:\.\d+){0,2}\.x|\.\d+(?:${PRERELEASE}(?:[.-]\d+)*)?)?`;
const VERSION = String.raw`(?:${FULL_VERSION}|${SHORT_VERSION}|latest|next)(?![\w-]|\.\w|:[\w~/.])`;
const LOOPBACK = String.raw`(?:localhost|127\.0\.0\.1|\[::1\])(?![\w-]|\.\w)`;
const USER_AT_HOST: Pattern = {
  rule: "user-at-host",
  re: new RegExp(
    String.raw`(?<![\w.%+-])(?!${EMAIL_AT})[.%+-]*\w[\w.%+-]*@(?!${VERSION})(?!${LOOPBACK})` +
      String.raw`(?:\[[0-9a-f:.]+\]|[a-z0-9][\w-]*(?:\.[\w-]+)*)`,
    "gi",
  ),
};

/** The denylist's terms: comma or newline separated, trimmed, blanks dropped. */
export function parseDenylist(raw: string | undefined): string[] {
  return (raw ?? "")
    .split(/[,\n]/)
    .map((term) => term.trim())
    .filter(Boolean);
}

/**
 * The private denylist from `OPSEC_DENYLIST` (a CI secret, never committed).
 *
 * It fails closed: with no terms it throws in GitHub Actions, or anywhere when `required` is set (a deploy from a
 * laptop). `OPSEC_NO_DENYLIST=1` says the run gets no secret, as a fork's or Dependabot's pull request doesn't, and
 * leaves the built-in rules alone.
 */
export function denylistFromEnv(
  env: Record<string, string | undefined>,
  { required = env["GITHUB_ACTIONS"] === "true", variable = "OPSEC_DENYLIST" } = {},
): string[] {
  const terms = parseDenylist(env[variable]);
  if (terms.length === 0 && required && env["OPSEC_NO_DENYLIST"] !== "1") {
    throw new Error(
      `${variable} is empty, so the opsec gate would skip the private denylist. Set it, or OPSEC_NO_DENYLIST=1 where the run gets no secrets.`,
    );
  }
  return terms;
}

/** A term as a pattern that also finds overlapping occurrences. Matched on the text itself, not on a lowercased copy. */
function termPattern(term: string): RegExp {
  return new RegExp(`(?=(${term.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}))`, "giu");
}

/**
 * Every opsec problem in `text`. Empty means it may be published.
 *
 * `denylist` is required: a caller that forgot it would pass every private term. Pass `denylistFromEnv(process.env)`,
 * or `[]` when there really is none. A denylist hit names the entry's number, never the term, once per line.
 */
export function opsecFindings(text: string, denylist: readonly string[], options: OpsecOptions = {}): OpsecFinding[] {
  if (!Array.isArray(denylist)) throw new TypeError("opsecFindings needs the denylist: pass [] when there is none");
  if (denylist.some((term) => typeof term !== "string" || !term.trim())) {
    throw new TypeError("opsecFindings: the denylist has a blank term");
  }
  const terms = denylist.map(termPattern);
  const patterns = [
    ...PATTERNS,
    ...(options.refuseTilde ? [TILDE] : []),
    ...((options.userAtHost ?? true) ? [USER_AT_HOST] : []),
  ];
  const out: OpsecFinding[] = [];

  text.split("\n").forEach((content, i) => {
    const line = i + 1;
    const secret: { from: number; to: number; entry: number }[] = [];
    terms.forEach((re, j) => {
      for (const m of content.matchAll(re)) secret.push({ from: m.index, to: m.index + m[1]!.length, entry: j + 1 });
    });
    const report = (rule: OpsecRule, match: string, from: number): void => {
      const hidden = secret.find((s) => from < s.to && s.from < from + match.length);
      out.push({ rule, match: hidden ? `<redacted: denylist entry #${hidden.entry}>` : match, line });
    };

    for (const m of content.matchAll(IPV4)) {
      const octets = m.slice(2, 6).map(Number);
      const rule = octets.every((o) => o <= 255) ? ipv4Rule(octets[0]!, octets[1]!) : null;
      if (rule) report(rule, m[1]!, m.index);
    }
    for (const m of content.matchAll(IPV6)) {
      if (namesAnAddress(m[1]!)) report(/^fe/i.test(m[1]!) ? "link-local" : "private-ip", m[0], m.index);
    }
    for (const { rule, re } of patterns) for (const m of content.matchAll(re)) report(rule, m[0], m.index);
    for (const m of content.matchAll(EMAIL)) if (!RESERVED_DOMAIN.test(m[1]!)) report("email", m[0], m.index);
    for (const entry of new Set(secret.map((s) => s.entry))) {
      out.push({ rule: "denylist", match: `denylist entry #${entry}`, line });
    }
  });
  return out;
}
