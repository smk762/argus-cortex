"""argus_cortex.net: the SSRF policy. DNS and the network are faked: the resolver plays the
attacker's DNS, and an httpx MockTransport records where each request really went."""

from __future__ import annotations

import asyncio
import contextlib
import gzip
import ipaddress
import tracemalloc
import zlib

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st

from argus_cortex import net as net_mod
from argus_cortex.net import FetchFailed, UrlRefused, afetch, check_url, fetch, is_public_ip

PUBLIC = "93.184.216.34"
PUBLIC6 = "2606:2800:220:1:248:1893:25c8:1946"


def dns(table: dict[str, list[str]]):
    def resolve(host: str, port: int) -> list[str]:
        if host not in table:
            raise OSError("NXDOMAIN")
        return table[host]

    return resolve


class Net:
    """A fake internet: routes by the IP actually connected to, records every request."""

    def __init__(self, routes: dict[str, httpx.Response | list[httpx.Response]]):
        self.routes, self.seen = routes, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        r = self.routes[request.url.host]
        return r.pop(0) if isinstance(r, list) else r

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self)


# ── which addresses are public ───────────────────────────────────────────────

INSIDE = [
    "127.0.0.1",
    "10.1.2.3",
    "172.16.0.1",
    "192.168.1.1",
    "169.254.169.254",
    "100.64.0.1",
    "0.0.0.0",
    "224.0.0.1",
    "255.255.255.255",
    "198.18.0.1",
    "::1",
    "::",
    "fe80::1",
    "fc00::1",
    "ff02::1",
    "::ffff:127.0.0.1",
    "::ffff:169.254.169.254",
    "::127.0.0.1",
    "2002:7f00:1::",
    "2002:a9fe:a9fe::",
    "64:ff9b::a9fe:a9fe",
    "64:ff9b::7f00:1",
    "64:ff9b:1::808:808",  # RFC 8215 local-use: low 32 bits look like 8.8.8.8 but must still be refused
    "2001:0:4136:e378:8000:63bf:80ff:fffe",
    "2002:808:808::",  # 6to4 is a legacy transition range: refused even around a public v4
]


def test_nat64_local_use_prefix_is_not_decoded_with_the_well_known_layout() -> None:
    """RFC 8215 local-use is not 64:ff9b::/96; do not pull IPv4 from the low 32 bits."""
    crafted = ipaddress.IPv6Address("64:ff9b:1::0808:0808")
    assert int(crafted) & 0xFFFFFFFF == int(ipaddress.IPv4Address("8.8.8.8"))
    assert net_mod._embedded_v4(crafted) is None  # was wrongly 8.8.8.8 under the /96 layout
    assert not is_public_ip(crafted)


@pytest.mark.parametrize("ip", INSIDE)
def test_inside_addresses_are_not_public(ip: str) -> None:
    assert not is_public_ip(ip)


@pytest.mark.parametrize("ip", [PUBLIC, PUBLIC6, "8.8.8.8", "::ffff:8.8.8.8"])
def test_public_addresses(ip: str) -> None:
    assert is_public_ip(ip)


PRIVATE_NETS = [
    ipaddress.ip_network(n)
    for n in ("10.0.0.0/8", "127.0.0.0/8", "169.254.0.0/16", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10")
]


@given(
    st.sampled_from(PRIVATE_NETS).flatmap(lambda n: st.integers(0, n.num_addresses - 1).map(lambda i: n[i])),
    st.sampled_from(["mapped", "compat", "6to4", "nat64", "plain"]),
)
def test_no_wrapping_makes_an_inside_v4_address_public(v4: ipaddress.IPv4Address, wrap: str) -> None:
    n = int(v4)
    ip = {
        "plain": v4,
        "mapped": ipaddress.IPv6Address((0xFFFF << 32) | n),
        "compat": ipaddress.IPv6Address(n),
        "6to4": ipaddress.IPv6Address((0x2002 << 112) | (n << 80)),
        "nat64": ipaddress.IPv6Address((0x64FF9B << 96) | n),
    }[wrap]
    assert not is_public_ip(ip)


@given(st.ip_addresses())
def test_public_means_global(ip) -> None:
    if is_public_ip(ip):
        assert ip.is_global and not ip.is_multicast


# ── check_url ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("url", "why"),
    [
        ("file:///etc/passwd", "only http"),
        ("gopher://x/", "only http"),
        ("ftp://example.com/", "only http"),
        ("//example.com/x", "only http"),
        ("http://user:pw@example.com/", "credentials"),
        ("http://example.com@127.0.0.1/", "credentials"),
        ("http:///nohost", "no host"),
        ("http://example.com:99999/", "invalid port"),
        ("http://[::1/", "malformed"),
        ("http://[::1]extra/", "malformed"),
        ("", "no URL"),
    ],
)
def test_malformed_urls_are_refused(url: str, why: str) -> None:
    with pytest.raises(UrlRefused, match=why):
        check_url(url, resolve=dns({"example.com": [PUBLIC]}))


def test_is_loopback_host_strips_trailing_dot_outside_brackets() -> None:
    from argus_cortex.net import is_loopback_host

    assert is_loopback_host("[::1].") is True
    assert is_loopback_host("[localhost].") is True
    assert is_loopback_host("[::].") is False


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        # Curator guard_judge oracle cases:
        ("127.0.0.1", True),
        ("127.1", True),  # inet_aton shorthand for loopback
        ("10.1", True),  # shorthand for 10.0.0.1
        ("0x7f.0.0.1", True),
        ("0177.0.0.1", True),
        ("192.168.1.39", True),
        ("100.64.0.7", True),  # CGNAT (Tailscale)
        ("169.254.1.1", True),  # link-local
        ("ollama", True),  # a compose service (bare name)
        ("ollama.", True),
        ("gpu.lan", True),
        ("box.local", True),
        ("svc.internal", True),
        ("router.home.arpa", True),
        ("localhost", True),
        ("LOCALHOST.", True),
        ("api.example.com", False),
        ("8.8.8.8", False),
        ("1.2.3", False),  # inet_aton -> 1.2.0.3, a public address
        ("", False),
        ("   ", False),
        (".", False),
        # IPv6 & bracketed forms:
        ("::1", True),
        ("[::1]", True),
        ("[::1].", True),
        ("fe80::1", True),
        ("fc00::1", True),
        ("fd00::1", True),
        ("::ffff:127.0.0.1", True),
        ("[::ffff:10.0.0.1]", True),
        ("::ffff:8.8.8.8", False),
        # Unspecified (accepted, matching curator's `not address.is_global`):
        ("0.0.0.0", True),
        ("::", True),
        ("[::]", True),
        # Multicast & NAT64 / IPv4-compatible (refused, matching curator's `not address.is_global`):
        ("224.0.0.1", False),
        ("239.255.255.255", False),
        ("ff02::1", False),
        ("64:ff9b::a00:1", False),
        ("64:ff9b::808:808", False),
        ("::10.0.0.1", False),
        # Malformed hosts must not pass as bare names:
        ("[::1", False),
        ("127.0.0.1:11434", False),
        ("http://localhost", False),
        ("999.999.999.999", False),
        # Numbers past 32 bits, which a client may wrap to a public address (8.8.8.8 + 2**32):
        ("4303874312", False),
        ("0x108080808", False),
        ("134744072", False),  # 8.8.8.8 itself
        ("167772161", True),  # 10.0.0.1
        # A client decodes or IDNA-maps these to another host:
        ("evil%2ecom", False),
        ("8%2e8%2e8%2e8", False),
        ("evil.com%2f.lan", False),
        ("evil\u3002com", False),  # ideographic full stop
        ("evil\uff0ecom", False),  # fullwidth full stop
        ("evil\uff61com", False),  # halfwidth ideographic full stop
        ("8\u30028\u30028\u30028", False),
        ("\uff11\uff13\uff14\uff17\uff14\uff14\uff10\uff17\uff12", False),  # fullwidth 134744072, 8.8.8.8
        ("m\u00fcnchen.lan", False),
        ("evil\ncom", False),
        # Plain names and scoped addresses still pass:
        ("xn--mnchen-3ya.lan", True),
        ("my_ollama-1", True),
        ("fe80::1%eth0", True),
    ],
)
def test_is_self_hosted_host(host: str, expected: bool) -> None:
    from argus_cortex.net import is_self_hosted_host

    assert is_self_hosted_host(host) is expected


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1/",
        "http://localhost:8765/admin",
        "http://[::1]/",
        "http://2130706433/",
        "http://0x7f.1/",
        "http://127.1/",
        "http://0/",
        "http://[::ffff:127.0.0.1]/",
        "http://169.254.169.254/latest/meta-data/",
    ],
)
def test_numeric_and_loopback_tricks_resolve_inside_and_are_refused(url: str) -> None:
    """The system resolver turns decimal, hex and short forms into real addresses; no DNS is used."""
    with pytest.raises(UrlRefused):
        check_url(url)


def test_any_inside_record_refuses_the_host() -> None:
    mixed = dns({"rebind.example": [PUBLIC, "10.0.0.5"]})
    with pytest.raises(UrlRefused, match="non-public") as e:
        check_url("https://rebind.example/", resolve=mixed)
    assert "10.0.0.5" not in str(e.value)  # the message doesn't map the network


def test_unresolvable_host_is_refused() -> None:
    with pytest.raises(UrlRefused, match="cannot resolve"):
        check_url("https://nope.example/", resolve=dns({}))


def test_allow_list_by_host_and_port() -> None:
    inside = dns({"inference": ["10.0.0.9"]})
    assert check_url("http://inference:8000/x", resolve=inside, allow_hosts=["inference"]).addresses == ("10.0.0.9",)
    assert check_url("http://inference:8000/x", resolve=inside, allow_hosts=["INFERENCE:8000"]).port == 8000
    with pytest.raises(UrlRefused):
        check_url("http://inference:9000/x", resolve=inside, allow_hosts=["inference:8000"])
    with pytest.raises(UrlRefused):
        check_url("http://inference.evil/x", resolve=dns({"inference.evil": ["10.0.0.9"]}), allow_hosts=["inference"])


def _lan_redirect(allow: list[str], status: int = 200):
    """http://status.lan:9093/ redirects to https://status.lan:9093/ on the same private address."""
    hop = httpx.Response(302, headers={"location": "https://status.lan:9093/"})
    net = Net({"10.0.0.7": [hop, httpx.Response(status, content=b"ok")]})
    return fetch(
        "http://status.lan:9093/", allow_hosts=allow, resolve=dns({"status.lan": ["10.0.0.7"]}), transport=net.transport
    )


def test_a_scheme_entry_refuses_a_redirect_that_changes_the_scheme() -> None:
    with pytest.raises(UrlRefused, match="non-public"):
        _lan_redirect(["http://status.lan:9093"])


def test_a_host_port_entry_still_lets_a_redirect_change_the_scheme() -> None:
    """Plain ``host:port`` keeps today's meaning: either scheme on that port."""
    assert _lan_redirect(["status.lan:9093"]).body == b"ok"
    assert _lan_redirect(["http://status.lan:9093", "https://status.lan:9093"]).body == b"ok"


@pytest.mark.parametrize(
    ("url", "entry"),
    [
        ("http://inference/x", "http://inference"),
        ("http://inference:80/x", "http://inference"),
        ("https://inference/x", "https://inference"),
        ("https://inference/x", "https://inference:443"),
        ("http://inference:8000/x", "HTTP://INFERENCE:8000"),
        ("http://inference:8000/x", " http://Inference.:8000 "),
        ("http://[fd00::9]:8000/x", "http://[FD00::9]:8000"),
        ("https://[fd00::9]/x", "https://[fd00::9]"),
    ],
)
def test_a_scheme_entry_admits_its_own_origin(url: str, entry: str) -> None:
    resolve = dns({"inference": ["10.0.0.9"], "fd00::9": ["fd00::9"]})
    assert check_url(url, resolve=resolve, allow_hosts=[entry]).addresses


@pytest.mark.parametrize(
    ("url", "entry"),
    [
        ("https://inference/x", "http://inference"),  # another scheme
        ("http://inference:443/x", "https://inference"),  # https's port, but not https
        ("http://inference:8000/x", "http://inference"),  # the default port is 80, not "any"
        ("https://inference:80/x", "https://inference"),
        ("http://inference:8001/x", "http://inference:8000"),
        ("http://inference.evil/x", "http://inference"),
        ("https://[fd00::9]:8000/x", "http://[fd00::9]:8000"),
        ("http://[fd00::9]:80/x", "http://[fd00::9]:8000"),
    ],
)
def test_a_scheme_entry_admits_nothing_else(url: str, entry: str) -> None:
    resolve = dns({"inference": ["10.0.0.9"], "inference.evil": ["10.0.0.9"], "fd00::9": ["fd00::9"]})
    with pytest.raises(UrlRefused, match="non-public"):
        check_url(url, resolve=resolve, allow_hosts=[entry])


@pytest.mark.parametrize(
    "entry",
    [
        "ftp://inference:8000",
        "gopher://inference",
        "://inference:8000",
        "http://inference:8000/",
        "http://inference:8000/x",
        "http://inference:8000?q",
        "http://inference:8000#f",
        "http://user@inference:8000",
        "http://user:pw@inference:8000",
        "http://inference:",
        "http://inference:0",
        "http://inference:65536",
        "http://inference:80x",
        "http://inference:+80",
        "http://inference: 8000",
        "http://inference:٨٠٠٠",
        "http://",
        "http://:8000",
        "http://inference:8000:9",
        "http://fd00::9",
        "http://[fd00::9",
        "http://[fd00::9]x",
        "http://[not-v6]:8000",
        "http://inference\\@evil:8000",
    ],
)
def test_a_malformed_scheme_entry_matches_nothing(entry: str) -> None:
    resolve = dns({"inference": ["10.0.0.9"], "fd00::9": ["fd00::9"]})
    for url in ("http://inference:8000/", "https://inference:8000/", "http://inference/", "http://[fd00::9]:8000/"):
        with pytest.raises(UrlRefused, match="non-public"):
            check_url(url, resolve=resolve, allow_hosts=[entry])


@pytest.mark.parametrize("entry", ["inference:80x", "inference/x", "user@inference", "[fd00::9"])
def test_a_malformed_plain_entry_matches_nothing(entry: str) -> None:
    """The existing behaviour the scheme form matches: a bad entry never widens the allow-list."""
    with pytest.raises(UrlRefused, match="non-public"):
        check_url("http://inference:8000/", resolve=dns({"inference": ["10.0.0.9"]}), allow_hosts=[entry])


_SCHEMES = st.sampled_from(["http", "https"])
_HOSTS = st.sampled_from(["inference", "status.lan", "fd00::9", "10.0.0.9"])
_PORTNUMS = st.integers(min_value=1, max_value=65535)


@given(_SCHEMES, st.text(max_size=40), _SCHEMES, _HOSTS, _PORTNUMS)
def test_a_scheme_entry_never_admits_another_scheme(
    entry_scheme: str, rest: str, scheme: str, host: str, port: int
) -> None:
    if entry_scheme != scheme:
        assert not net_mod._allowed(scheme, host, port, [f"{entry_scheme}://{rest}"])


@given(st.text(max_size=60), _SCHEMES, _HOSTS, _PORTNUMS)
def test_any_allow_list_entry_is_judged_without_raising(entry: str, scheme: str, host: str, port: int) -> None:
    assert net_mod._allowed(scheme, host, port, [entry]) in (True, False)


@given(_SCHEMES, _HOSTS, _PORTNUMS)
def test_a_scheme_entry_admits_exactly_its_origin(scheme: str, host: str, port: int) -> None:
    literal = f"[{host}]" if ":" in host else host
    entry = f"{scheme}://{literal}:{port}"
    assert net_mod._allowed(scheme, host, port, [entry])
    assert not net_mod._allowed(scheme, host, port % 65535 + 1, [entry])
    assert not net_mod._allowed({"http": "https", "https": "http"}[scheme], host, port, [entry])


def test_trailing_dot_and_case_are_normalised() -> None:
    c = check_url("HTTPS://Example.COM./a?b=1", resolve=dns({"example.com": [PUBLIC]}))
    assert (c.scheme, c.host, c.port) == ("https", "example.com", 443)
    assert c.pinned(PUBLIC) == f"https://{PUBLIC}:443/a?b=1" and c.host_header == "example.com"


# ── fetch ────────────────────────────────────────────────────────────────────


def test_connection_is_pinned_to_the_checked_address() -> None:
    net = Net({PUBLIC: httpx.Response(200, content=b"img")})
    r = fetch("https://example.com/a.png", resolve=dns({"example.com": [PUBLIC]}), transport=net.transport)
    assert r.ok and r.body == b"img"
    req = net.seen[0]
    assert req.url.host == PUBLIC and req.headers["host"] == "example.com"
    assert req.extensions["sni_hostname"] == "example.com"


def test_an_allow_listed_host_is_still_pinned() -> None:
    """The allow-list skips the public-address rule, never the pinning."""
    answers = [["10.0.0.9"], ["10.6.6.6"]]
    net = Net({"10.0.0.9": httpx.Response(200, content=b"ok")})
    fetch(
        "http://inference:8000/x",
        allow_hosts=["inference"],
        resolve=lambda h, p: answers.pop(0),
        transport=net.transport,
    )
    req = net.seen[0]
    assert (req.url.host, req.headers["host"]) == ("10.0.0.9", "inference:8000")


def test_dns_rebinding_after_the_check_changes_nothing() -> None:
    """The resolver answers public first and inside afterwards; only the first answer is used."""
    answers = [[PUBLIC], ["127.0.0.1"]]
    net = Net({PUBLIC: httpx.Response(200, content=b"ok")})
    fetch("https://flip.example/", resolve=lambda h, p: answers.pop(0), transport=net.transport)
    assert [r.url.host for r in net.seen] == [PUBLIC]


def test_redirects_are_rechecked_and_capped() -> None:
    hop = httpx.Response(302, headers={"location": "http://metadata.example/latest"})
    table = dns({"example.com": [PUBLIC], "metadata.example": ["169.254.169.254"]})
    with pytest.raises(UrlRefused, match="non-public"):
        fetch("https://example.com/", resolve=table, transport=Net({PUBLIC: hop}).transport)

    loop = Net({PUBLIC: [httpx.Response(302, headers={"location": "/again"}) for _ in range(10)]})
    with pytest.raises(UrlRefused, match="more than 2 redirects"):
        fetch("https://example.com/", resolve=dns({"example.com": [PUBLIC]}), max_redirects=2, transport=loop.transport)


def test_good_redirects_are_followed_and_recorded() -> None:
    net = Net({PUBLIC: [httpx.Response(301, headers={"location": "/b"}), httpx.Response(200, content=b"b")]})
    r = fetch("https://example.com/a", resolve=dns({"example.com": [PUBLIC]}), transport=net.transport)
    assert r.body == b"b" and r.url == "https://example.com/b" and r.redirects == ["https://example.com/a"]


def test_a_post_is_never_redirected() -> None:
    net = Net({PUBLIC: httpx.Response(307, headers={"location": "http://10.0.0.1/"})})
    r = fetch(
        "https://example.com/hook",
        method="POST",
        content=b"{}",
        resolve=dns({"example.com": [PUBLIC]}),
        transport=net.transport,
    )
    assert r.status == 307 and len(net.seen) == 1 and net.seen[0].content == b"{}"


def test_body_cap_declared_and_streamed() -> None:
    table = dns({"example.com": [PUBLIC]})
    declared = Net({PUBLIC: httpx.Response(200, headers={"content-length": "999"}, content=b"x")})
    with pytest.raises(UrlRefused, match="larger than 10"):
        fetch("https://example.com/", resolve=table, max_bytes=10, transport=declared.transport)
    streamed = Net({PUBLIC: httpx.Response(200, content=iter([b"12345", b"67890", b"1"]))})
    with pytest.raises(UrlRefused, match="larger than 10"):
        fetch("https://example.com/", resolve=table, max_bytes=10, transport=streamed.transport)


def test_error_status_is_returned_then_raised_on_request() -> None:
    net = Net({PUBLIC: httpx.Response(404, content=b"no")})
    r = fetch("https://example.com/", resolve=dns({"example.com": [PUBLIC]}), transport=net.transport)
    assert r.status == 404 and not r.ok
    with pytest.raises(FetchFailed) as e:
        r.raise_for_status()
    assert e.value.status == 404


def test_falls_back_to_the_next_checked_address() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == PUBLIC6:
            raise httpx.ConnectError("no v6 route")
        return httpx.Response(200, content=b"v4")

    r = fetch(
        "https://dual.example/",
        resolve=dns({"dual.example": [PUBLIC6, PUBLIC]}),
        transport=httpx.MockTransport(handler),
    )
    assert r.body == b"v4"


def test_deadline_covers_every_hop(monkeypatch) -> None:
    clock = [1000.0]
    monkeypatch.setattr(net_mod.time, "monotonic", lambda: clock[0])

    chain = {"/": "/x", "/x": "/y"}

    def every_hop_takes_3s(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        clock[0] += 3  # each hop alone is within the 5s deadline; two together are not
        nxt = chain.get(request.url.path)
        return httpx.Response(302, headers={"location": nxt}) if nxt else httpx.Response(200)

    seen: list[str] = []
    with pytest.raises(UrlRefused, match="longer than 5s"):
        fetch(
            "https://example.com/",
            resolve=dns({"example.com": [PUBLIC]}),
            deadline=5,
            transport=httpx.MockTransport(every_hop_takes_3s),
        )
    # Two hops were fetched (3s, then 6s in all) and the third was refused before it was sent. A deadline that
    # started again at each redirect would have fetched /y too.
    assert seen == ["/", "/x"]


def test_a_truncated_compressed_body_is_refused() -> None:
    raw = gzip.compress(b"hello " * 100)[:-12]  # the gzip trailer (CRC, length) and some data are gone
    net = Net({PUBLIC: httpx.Response(200, headers={"content-encoding": "gzip"}, content=iter([raw]))})
    with pytest.raises(UrlRefused, match="could not be decoded"):
        fetch("https://example.com/", resolve=dns({"example.com": [PUBLIC]}), transport=net.transport)


def test_a_compressed_response_with_no_body_is_fine() -> None:
    net = Net({PUBLIC: httpx.Response(200, headers={"content-encoding": "gzip"}, content=iter([]))})
    r = fetch("https://example.com/", method="HEAD", resolve=dns({"example.com": [PUBLIC]}), transport=net.transport)
    assert r.status == 200 and r.body == b""


def _dropped_mid_body():
    yield b"partial"
    raise httpx.ReadError("connection reset")


def test_a_connection_dropped_mid_body_is_a_refusal_not_a_raw_httpx_error() -> None:
    table = dns({"example.com": [PUBLIC]})
    net = Net({PUBLIC: httpx.Response(200, content=_dropped_mid_body())})
    with pytest.raises(UrlRefused, match="could not fetch from example.com"):
        fetch("https://example.com/", resolve=table, transport=net.transport)

    async def body():
        yield b"partial"
        raise httpx.ReadTimeout("stalled")

    anet = Net({PUBLIC: httpx.Response(200, content=body())})
    with pytest.raises(UrlRefused, match="could not fetch from example.com"):
        asyncio.run(afetch("https://example.com/", resolve=table, transport=anet.transport))


def test_async_fetch_has_the_same_policy() -> None:
    net = Net({PUBLIC: [httpx.Response(302, headers={"location": "http://inside.example/"})]})
    table = dns({"example.com": [PUBLIC], "inside.example": ["10.9.9.9"]})
    with pytest.raises(UrlRefused):
        asyncio.run(afetch("https://example.com/", resolve=table, transport=net.transport))
    ok = Net({PUBLIC: httpx.Response(200, content=b"a")})
    r = asyncio.run(afetch("https://example.com/", resolve=table, transport=ok.transport))
    assert r.body == b"a" and ok.seen[0].url.host == PUBLIC


@given(st.text(max_size=60))
def test_check_url_never_raises_anything_else(url: str) -> None:
    with contextlib.suppress(UrlRefused):  # refusing is fine; any other exception fails the test
        check_url(url, resolve=dns({}))


def test_credentials_are_not_forwarded_to_another_origin() -> None:
    net = Net(
        {
            PUBLIC: [
                httpx.Response(302, headers={"location": "/same"}),
                httpx.Response(302, headers={"location": "https://other.example/"}),
            ],
            "93.184.216.35": httpx.Response(200, content=b"ok"),
        }
    )
    table = dns({"example.com": [PUBLIC], "other.example": ["93.184.216.35"]})
    secret = {"Authorization": "Bearer s3cret", "Cookie": "sid=1", "X-Trace": "t"}
    fetch("https://example.com/", headers=secret, resolve=table, transport=net.transport)
    first, same, other = net.seen
    assert same.headers["authorization"] == "Bearer s3cret" and same.headers["cookie"] == "sid=1"
    assert "authorization" not in other.headers and "cookie" not in other.headers
    assert other.headers["x-trace"] == "t" and other.headers["host"] == "other.example"


def test_a_caller_host_header_cannot_override_the_checked_host() -> None:
    net = Net({PUBLIC: httpx.Response(200)})
    fetch(
        "https://example.com/",
        headers={"host": "inside"},
        resolve=dns({"example.com": [PUBLIC]}),
        transport=net.transport,
    )
    assert net.seen[0].headers.get_list("host") == ["example.com"]


def test_a_compression_bomb_is_never_inflated_past_the_cap() -> None:
    bomb = gzip.compress(b"\0" * (64 * 1024 * 1024))
    net = Net({PUBLIC: httpx.Response(200, headers={"content-encoding": "gzip"}, content=iter([bomb]))})
    tracemalloc.start()
    try:
        with pytest.raises(UrlRefused, match="larger than 1024"):
            fetch(
                "https://example.com/", max_bytes=1024, resolve=dns({"example.com": [PUBLIC]}), transport=net.transport
            )
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 8 * 1024 * 1024


@pytest.mark.parametrize("encoding", ["gzip", "deflate"])
def test_compressed_bodies_within_the_cap_are_decoded(encoding: str) -> None:
    data = b"hello " * 100
    raw = gzip.compress(data) if encoding == "gzip" else zlib.compress(data)
    net = Net({PUBLIC: httpx.Response(200, headers={"content-encoding": encoding}, content=iter([raw]))})
    r = fetch(
        "https://example.com/", max_bytes=len(data), resolve=dns({"example.com": [PUBLIC]}), transport=net.transport
    )
    assert r.body == data


def test_a_raw_deflate_body_is_decoded() -> None:
    """Some servers send Content-Encoding: deflate as RFC 1951 with no zlib wrapper."""
    data = b"hello " * 100
    compressor = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    raw = compressor.compress(data) + compressor.flush()
    net = Net({PUBLIC: httpx.Response(200, headers={"content-encoding": "deflate"}, content=iter([raw]))})
    r = fetch(
        "https://example.com/", max_bytes=len(data), resolve=dns({"example.com": [PUBLIC]}), transport=net.transport
    )
    assert r.body == data


def test_deflate_that_never_produces_output_is_cut_off_at_the_cap() -> None:
    """A zlib header then endless empty stored blocks inflates to nothing, so the output cap never fires; the
    encoded bytes kept for the raw-deflate retry must be capped too, or they grow with whatever the server sends."""
    empty_block = b"\x00\x00\x00\xff\xff"  # a non-final stored block of length 0
    sent = 0

    def body():
        nonlocal sent
        yield b"\x78\x9c"  # a zlib header
        for _ in range(2000):
            sent += 1
            yield empty_block * 200  # 1000 bytes

    net = Net({PUBLIC: httpx.Response(200, headers={"content-encoding": "deflate"}, content=body())})
    with pytest.raises(UrlRefused, match="larger than 4096 bytes"):
        fetch("https://example.com/", max_bytes=4096, resolve=dns({"example.com": [PUBLIC]}), transport=net.transport)
    assert sent < 10  # refused as it crossed the cap, not after reading the whole stream


def test_an_unknown_content_encoding_is_refused() -> None:
    net = Net({PUBLIC: httpx.Response(200, headers={"content-encoding": "br"}, content=iter([b"x"]))})
    with pytest.raises(UrlRefused, match="encoding"):
        fetch("https://example.com/", resolve=dns({"example.com": [PUBLIC]}), transport=net.transport)


@pytest.mark.parametrize("bad", ["²", "-1", "1e3", "ten", "", "1, 2", "9" * 20])
def test_a_malformed_content_length_is_refused(bad: str) -> None:
    """Absent Content-Length is capped while streaming; a present garbage value must not fail open."""
    if bad == "²":
        net = Net({PUBLIC: httpx.Response(200, headers=[(b"content-length", "²".encode())], content=b"x")})
    else:
        net = Net({PUBLIC: httpx.Response(200, headers={"content-length": bad}, content=b"x")})
    with pytest.raises(UrlRefused, match="Content-Length"):
        fetch("https://example.com/", resolve=dns({"example.com": [PUBLIC]}), transport=net.transport)


def test_a_connect_timeout_falls_back_to_the_next_address() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == PUBLIC6:
            raise httpx.ConnectTimeout("blackholed")
        return httpx.Response(200, content=b"v4")

    r = fetch(
        "https://dual.example/",
        resolve=dns({"dual.example": [PUBLIC6, PUBLIC]}),
        transport=httpx.MockTransport(handler),
    )
    assert r.body == b"v4"


def test_an_idn_host_is_fetched_by_its_ascii_name() -> None:
    net = Net({PUBLIC: httpx.Response(200, content=b"ok")})
    seen: list[str] = []

    def resolve(host: str, port: int) -> list[str]:
        seen.append(host)
        return [PUBLIC]

    r = fetch("https://bücher.example/", resolve=resolve, transport=net.transport)
    assert r.body == b"ok" and seen == ["xn--bcher-kva.example"]
    assert net.seen[0].headers["host"] == "xn--bcher-kva.example"


@pytest.mark.parametrize(
    ("url", "refused"),
    [
        ("http://localhost:11434", None),
        ("http://LOCALHOST.:1", None),
        ("http://127.0.0.1:1", None),
        ("http://[::1]:1", None),
        ("http://[::ffff:127.0.0.1]:1", None),  # a local IPv4 client as a dual-stack listener names it
        ("http://[::ffff:10.0.0.1]:1", "[::ffff:10.0.0.1]:1"),
        ("http://a.localhost", "a.localhost:80"),
        ("http://evil.localhost:8080", "evil.localhost:8080"),
        ("https://a.localhost", None),
    ],
)
def test_only_localhost_itself_counts_as_loopback_for_a_plain_http_key(
    url: str, refused: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Nothing is resolved, and a resolver may send "*.localhost" to DNS: such a name needs the allow-list.
    from argus_cortex.net import PLAIN_HTTP_KEY_HOSTS_VAR, plaintext_credential_host

    monkeypatch.setenv(PLAIN_HTTP_KEY_HOSTS_VAR, "other.test")
    assert plaintext_credential_host(url) == refused
    monkeypatch.setenv(PLAIN_HTTP_KEY_HOSTS_VAR, "a.localhost")
    assert plaintext_credential_host("http://a.localhost") is None


@pytest.mark.parametrize(
    ("entry", "refused"),
    [
        ("http://ollama.lan:11434", None),
        ("HTTP://OLLAMA.LAN:11434", None),
        ("https://ollama.lan:11434", "ollama.lan:11434"),  # https never needs listing, so it can't admit http
        ("http://ollama.lan", "ollama.lan:11434"),  # the default port, 80
        ("http://ollama.lan:11434/", "ollama.lan:11434"),  # malformed: matches nothing
        ("ollama.lan:11434", None),  # the plain form keeps its meaning
    ],
)
def test_a_scheme_entry_in_the_plain_http_key_list(
    entry: str, refused: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    from argus_cortex.net import PLAIN_HTTP_KEY_HOSTS_VAR, plaintext_credential_host

    monkeypatch.setenv(PLAIN_HTTP_KEY_HOSTS_VAR, f"other.test,{entry}")
    assert plaintext_credential_host("http://ollama.lan:11434/api") == refused


def test_an_explicit_port_zero_is_not_the_default_port() -> None:
    from argus_cortex.net import plaintext_credential_host

    assert plaintext_credential_host("http://example.test:0/") == "example.test:0"
    checked = check_url("http://example.test:0/x", resolve=dns({"example.test": [PUBLIC]}))
    assert checked.port == 0


def test_pinned_keeps_an_ipv6_zone_id_as_the_socket_needs_it() -> None:
    """httpx hands the literal to the resolver unchanged: ``%25eth0`` would be an interface named ``25eth0``."""
    checked = check_url(
        "http://link.lan/x",
        resolve=dns({"link.lan": ["fe80::1%eth0"]}),
        allow_hosts=["link.lan"],
    )
    pinned = checked.pinned("fe80::1%eth0")
    assert pinned == "http://[fe80::1%eth0]:80/x"
    assert httpx.URL(pinned).host == "fe80::1%eth0"


def _fetch_encoded(encoding: str, *chunks: bytes) -> bytes:
    net = Net({PUBLIC: httpx.Response(200, headers={"content-encoding": encoding}, content=iter(chunks))})
    return fetch("https://example.com/", resolve=dns({"example.com": [PUBLIC]}), transport=net.transport).body


def test_every_member_of_a_gzip_body_is_decoded() -> None:
    a, b = gzip.compress(b"one "), gzip.compress(b"two")
    assert _fetch_encoded("gzip", a + b) == b"one two"
    assert _fetch_encoded("gzip", a, b) == b"one two"


def test_zero_padding_after_a_gzip_member_is_skipped() -> None:
    a, b, pad = gzip.compress(b"one "), gzip.compress(b"two"), bytes(8)
    assert _fetch_encoded("gzip", a + pad) == b"one "
    assert _fetch_encoded("gzip", a, pad[:1], pad) == b"one "
    assert _fetch_encoded("gzip", a + pad, pad + b) == b"one two"
    with pytest.raises(UrlRefused, match="could not be decoded"):
        _fetch_encoded("gzip", a + pad + b"junk")


# mtime=0: the bytes are in the test's name, and a timestamp there gives each pytest-xdist worker a different one.
@pytest.mark.parametrize(
    ("encoding", "raw"),
    [("gzip", gzip.compress(b"one", mtime=0) + b"junk after it"), ("deflate", zlib.compress(b"one") + b"junk")],
)
def test_data_after_a_compressed_body_is_refused(encoding: str, raw: bytes) -> None:
    with pytest.raises(UrlRefused, match="could not be decoded"):
        _fetch_encoded(encoding, raw)


def test_system_resolve_lists_each_address_once_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    """What a caller's own *resolve* hook ends with, after it has vetted the host (argus-puppet's allow-list)."""
    import socket  # noqa: PLC0415

    from argus_cortex.net import system_resolve  # noqa: PLC0415

    asked = []

    def getaddrinfo(host: str, port: int, *, type: int) -> list[tuple]:  # noqa: A002 - socket's own name
        asked.append((host, port, type))
        return [(0, 0, 0, "", (ip, port)) for ip in ("192.0.2.7", "2001:db8::7", "192.0.2.7")]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    assert system_resolve("models.test", 443) == ["192.0.2.7", "2001:db8::7"]
    assert asked == [("models.test", 443, socket.SOCK_STREAM)]
