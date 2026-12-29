/**
 * The gate's one table: what it refuses, and what it lets through. Each row came from a case one of the UIs' own copies
 * was fixed for. Names here are made up, and every public address is from a documentation range.
 */
import type { OpsecOptions, OpsecRule } from "../dist/opsec.js";

/** [text, the findings as rule and match] */
export const REFUSED: [string, ...[OpsecRule, string][]][] = [
  // IPv4: RFC 1918, CGNAT, link-local
  ["10.0.0.5", ["private-ip", "10.0.0.5"]],
  ["172.16.0.1 172.31.9.9", ["private-ip", "172.16.0.1"], ["private-ip", "172.31.9.9"]],
  ["http://192.168.200.20:8106", ["private-ip", "192.168.200.20"]],
  ["100.64.0.1 and 100.127.255.254", ["private-ip", "100.64.0.1"], ["private-ip", "100.127.255.254"]],
  ["169.254.1.1", ["link-local", "169.254.1.1"]],
  // ... glued to a word, in a longer dotted run, or ending a sentence
  ["HOST_192.168.1.5", ["private-ip", "192.168.1.5"]],
  ["10.1.2.3_node", ["private-ip", "10.1.2.3"]],
  ["gpu.192.168.1.5", ["private-ip", "192.168.1.5"]],
  ["8.8.8.8.10.0.0.5", ["private-ip", "10.0.0.5"]],
  ["The host is 192.168.1.5.", ["private-ip", "192.168.1.5"]],
  // IPv6: all of fe80::/10 and fc00::/7, compressed, with a zone or a prefix, cut short, or glued to a word
  ["fe80::1", ["link-local", "fe80::1"]],
  ["fe90::1:2", ["link-local", "fe90::1:2"]],
  ["febf::a:b", ["link-local", "febf::a:b"]],
  ["(fe80::)", ["link-local", "fe80::"]],
  ["fe80::1%eth0", ["link-local", "fe80::1%eth0"]],
  ["fd12:3456:789a::/48", ["private-ip", "fd12:3456:789a::/48"]],
  ["FD12:3456::1", ["private-ip", "FD12:3456::1"]],
  ["fd12:3456:789a:1", ["private-ip", "fd12:3456:789a:1"]],
  ["nodefd00::2", ["private-ip", "fd00::2"]],
  // Unix and macOS homes, whatever comes before
  ["see /home/alice/models", ["home-path", "/home/alice"]],
  ["/Users/alice/x", ["home-path", "/Users/alice"]],
  ["/root/keys", ["home-path", "/root/keys"]],
  ["file:///home/alice/x", ["home-path", "/home/alice"]],
  ["PATH=$PATH:/home/alice/bin", ["home-path", "/home/alice"]],
  ["rsync -a gpu-box:/home/alice/data", ["home-path", "/home/alice"]],
  ["file:/Users/bob", ["home-path", "/Users/bob"]],
  ["<code>/home/alice</code>", ["home-path", "/home/alice"]],
  ["D:/home/alice", ["home-path", "/home/alice"]],
  ["~alice/models", ["home-path", "~alice/"]],
  // ... an escape in JSON or a compiled script
  [String.raw`"\n/home/alice/build"`, ["home-path", "/home/alice"]],
  [String.raw`"\u0022/Users/alice"`, ["home-path", "/Users/alice"]],
  [String.raw`"\/home\/alice\/x"`, ["home-path", String.raw`/home\/alice`]],
  [String.raw`"\t/mnt/nas"`, ["server-path", "/mnt/nas"]],
  [String.raw`"\nC:\\Users\\alice"`, ["home-path", String.raw`C:\\Users\\alice`]],
  // Windows homes and shares, once each
  [String.raw`C:\Users\alice\notes`, ["home-path", String.raw`C:\Users\alice`]],
  [String.raw`c:\users\alice`, ["home-path", String.raw`c:\users\alice`]],
  ["C:/UserS/alice", ["home-path", "C:/UserS/alice"]],
  ["C:/Users/alice", ["home-path", "C:/Users/alice"]],
  [String.raw`{"p":"C:\\Users\\alice"}`, ["home-path", String.raw`C:\\Users\\alice`]],
  [String.raw`D:\Documents and Settings\bob`, ["home-path", String.raw`D:\Documents and Settings\bob`]],
  [String.raw`\\nas\USERS\alice`, ["home-path", String.raw`\USERS\alice`]],
  [String.raw`\\wsl$\Ubuntu\home\alice`, ["home-path", String.raw`\home\alice`]],
  // Host mounts
  ["(/mnt/nas/photos)", ["server-path", "/mnt/nas"]],
  ["-v /media/photos:/data/images", ["server-path", "/media/photos"]],
  ["[/srv/argus]", ["server-path", "/srv/argus"]],
  ["/volume1/photos", ["server-path", "/volume1/photos"]],
  ["/var/www/site", ["server-path", "/var/www/site"]],
  ["./x:/mnt/disk1", ["server-path", "/mnt/disk1"]],
  // People and machines
  ["mail someone.else+tag@realmail.net now", ["email", "someone.else+tag@realmail.net"]],
  ["f@notexample.com", ["email", "f@notexample.com"]],
  ["ssh alice@gpu-box", ["user-at-host", "alice@gpu-box"]],
  ["scp out alice@gpu-box:/data", ["user-at-host", "alice@gpu-box"]],
  ["scp out alice@203.0.113.5:/data", ["user-at-host", "alice@203.0.113.5"]],
  ["ssh alice@[2001:db8::5]", ["user-at-host", "alice@[2001:db8::5]"]],
  ["ssh alice@gpu-box.lan1", ["user-at-host", "alice@gpu-box.lan1"]],
  ["Log in as alice@gpu-box. Then run it.", ["user-at-host", "alice@gpu-box"]],
  // EMAIL's RFC length caps must not hide a real address from both rules
  [`mail ${"a".repeat(65)}@realmail.net now`, ["user-at-host", `${"a".repeat(65)}@realmail.net`]],
  [`user@${"a".repeat(64)}.com`, ["user-at-host", `user@${"a".repeat(64)}.com`]],
  ["x@a.b.c.d.e.f.g.h.i.test.corp.com", ["user-at-host", "x@a.b.c.d.e.f.g.h.i.test.corp.com"]],
];

export const ALLOWED: string[] = [
  "COMFYUI_URL=http://<GPU_HOST>:8188",
  "curl http://localhost:8101/health and http://127.0.0.1:11434",
  "ssh <user>@<GPU_HOST>",
  "ssh alice@localhost or alice@127.0.0.1",
  // Public, documentation and malformed addresses, and versions
  "192.0.2.10 172.15.0.1 172.32.0.1 100.63.0.1 100.128.0.1 ip8.8.8.8",
  "210.0.0.5 10.0.0.1234 10.0.0.256 version 10.4.1",
  "2001:db8:: and 2001:db8::fe80:1 and fec0::1:2",
  "fd12:34: error, fdcc::before, fade::, sha abcdef0123456789",
  // Container paths, URLs and routes that only contain the word
  "/data/models ~/models ~/.config/argus/suite.env",
  "/data/home/x /data/mnt/models /app/home/x ./srv/x a.mnt/y",
  "https://docs.example.org/home/page https://example.org/srv/x",
  "GET /users/42 and GET /USERS/42",
  String.raw`C:\Program Files\x C:\Users\ %USERPROFILE%\models`,
  // Reserved domains, package and action versions
  "you@example.com a@b.example.org c@host.test d@x.invalid e@localhost.localhost",
  "actions/checkout@v4 pnpm@9.1.0 react@18 react@18.x create-vite@latest next@19.0.0-rc.1 npm i @types/node",
];

/** [text, options, rules found] */
export const WITH_OPTIONS: [string, OpsecOptions, OpsecRule[]][] = [
  ["at ~/proof", { refuseTilde: true }, ["home-path"]],
  [String.raw`at ~\proof`, { refuseTilde: true }, ["home-path"]],
  ["ssh alice@gpu-box", { userAtHost: false }, []],
  ["mail alice@realmail.net", { userAtHost: false }, ["email"]],
];
