"""``deploy/setup-host.sh`` sets a real host up, so it only ever runs here inside a throwaway container.

Never run it on the machine the tests run on: even ``--check`` reads the real ``/etc/argus``. The script has no
setting that points it elsewhere, because one would also work under sudo.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from argus_cortex import gpu, peers, settings
from argus_cortex.settings.__main__ import SETUP_SCRIPT, TEMPLATE, main

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "deploy" / "setup-host.sh"
TEXT = SCRIPT.read_text(encoding="utf-8")
IMAGE = "debian:trixie-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979"
SECRET = "made-up-value-that-must-not-show"

# alice is the person at the keyboard, bob another local user. Root has no password here, so `su` stands in for sudo.
PRELUDE = r"""
useradd -m alice; useradd -m bob; passwd -d root >/dev/null 2>&1
cat >/usr/bin/sudo <<'END'
#!/bin/sh
exec su root -s /bin/sh -c 'exec "$@"' -- sh "$@"
END
chmod 755 /usr/bin/sudo
setup() { su alice -c "sh /setup-host.sh $*" 2>&1; echo "exit=$?"; }
state() { stat -c '%n %u:%g %a' /etc/argus /etc/argus/* /run/argus-gpu 2>/dev/null; }
all() { state; find /etc/argus /home /etc/group /etc/passwd /etc/tmpfiles.d -type f -exec sha256sum {} + 2>/dev/null; }
F=/etc/argus/suite.env; OWN=/home/alice/.config/argus/suite.env
ready() { groupadd -g 8120 argus; usermod -aG argus alice; install -d /etc/argus; }
own() { su alice -c "mkdir -p -m 700 ~/.config/argus; umask 077; echo ARGUS_T_TOKEN=made-up-value-that-must-not-show >$OWN"; }
"""
READY = [f"/etc/argus 0:0 755\n{settings.SYSTEM_SUITE_FILE} 0:{settings.SUITE_GID} 640"]


def docker_works() -> bool:
    return bool(shutil.which("docker")) and subprocess.run(["docker", "info"], capture_output=True).returncode == 0


# CI has Docker, so there a missing one fails the tests instead of skipping them.
needs_docker = pytest.mark.skipif(not os.environ.get("CI") and not docker_works(), reason="needs Docker")


def host(script: str) -> list[str]:
    """Run *script* as root in a new container, and return its output split at the lines that say ``--``."""
    command = ["docker", "run", "--rm", "--network", "none", "-v", f"{SCRIPT}:/setup-host.sh:ro", IMAGE]
    done = subprocess.run(
        [*command, "bash", "-c", PRELUDE + script + "\ntrue"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return [part.strip("\n") for part in re.split(r"^--$", done.stdout, flags=re.M)]


def test_the_script_has_the_constants_and_the_template_cortex_has() -> None:
    assigned = TEXT[TEXT.index("\nGROUP=") : TEXT.index("\nDOCS=")]
    shown = subprocess.run(
        ["sh", "-c", assigned + '\nprintf "%s\\n" "$GROUP" "$GID" "$FILE" "$LOCK_DIR" "$LOCK_MODE" "$LOCK_LINE"'],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    assert shown == [
        settings.SUITE_GROUP,
        str(settings.SUITE_GID),
        settings.SYSTEM_SUITE_FILE,
        gpu.LOCK_DIR,
        f"{gpu.LOCK_DIR_MODE:o}",
        gpu.TMPFILES_LINE,
    ]
    # Only the header differs: the template's is about a user's own file.
    written = re.search(r"cat <<'END'\n(.*?)END\n", TEXT, re.S)
    assert written is not None
    assert written[1].split("\n\n", 1)[1] == TEMPLATE.split("\n\n", 1)[1]
    assert settings.parse_env(written[1]) == ({}, [])


def test_the_steps_and_the_docs_point_to_the_script(capsys: pytest.CaptureFixture[str]) -> None:
    assert SETUP_SCRIPT.endswith(f"/main/{SCRIPT.relative_to(ROOT)}")
    assert main(["--container"]) == 0
    steps = capsys.readouterr().out
    assert SETUP_SCRIPT in steps and "sudo groupadd" in steps  # the steps by hand stay
    for page in ("README.md", "docs/paved-roads.md", "docs/gpu.md"):
        assert "setup-host.sh" in (ROOT / page).read_text(encoding="utf-8"), page
    assert SETUP_SCRIPT in (ROOT / "docs/paved-roads.md").read_text(encoding="utf-8")


@pytest.mark.skipif(not shutil.which("shellcheck"), reason="needs shellcheck")
def test_shellcheck_passes() -> None:
    done = subprocess.run(["shellcheck", str(SCRIPT)], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout


@needs_docker
def test_a_clean_install_then_a_second_run_that_changes_nothing() -> None:
    check, unchanged, first, state, groups, content, before, second, after, checked = host(
        """
        all >/tmp/a; setup --check --token-for lens; echo --; all | cmp - /tmp/a && echo same; echo --
        setup --yes --token-for lens --token-for echo-xtts; echo --; state; echo --; id -nG alice; echo --
        cat $F; echo --; all; echo --; setup --yes --token-for lens --token-for echo-xtts; echo --; all; echo --
        setup --check --token-for lens
        """
    )
    assert check.endswith("exit=1") and "sudo groupadd --gid 8120 argus" in check and unchanged == "same"
    assert first.endswith("exit=0") and "log out and in again" in first
    assert [state] == READY and "argus" in groups.split()
    values, bad = settings.parse_env(content)
    assert bad == [] and set(values) == {peers.peer_token_env("lens"), peers.peer_token_env("echo-xtts")}
    assert all(re.fullmatch(r"[0-9a-f]{64}", token) for token in values.values()) and len(set(values.values())) == 2
    assert not any(token in output for token in values.values() for output in (first, second, checked))
    assert second.endswith("exit=0") and "nothing to change" in second and before == after
    assert checked.endswith("exit=0")


@needs_docker
@pytest.mark.parametrize(
    ("owner", "mode", "loses"),
    [
        ("bob:bob", "664", ["the user bob", "the group bob", "every other local user"]),
        ("bob:bob", "600", ["the user bob"]),
        ("root:bob", "640", ["the group bob"]),
        ("root:root", "600", []),
        ("root:argus", "644", ["every other local user"]),
    ],
)
def test_a_half_done_setup_is_repaired_and_the_content_stays(owner: str, mode: str, loses: list[str]) -> None:
    before, output, state, after = host(
        f"""
        ready; printf 'ARGUS_T_TOKEN={SECRET}\\r\\nodd line, no newline at the end' >$F
        chown {owner} $F; chmod {mode} $F; [ {owner} = root:argus ] || groupdel argus
        sha256sum $F; echo --; setup --yes; echo --; state; echo --; sha256sum $F
        """
    )
    assert output.endswith("exit=0") and SECRET not in output
    assert [state] == READY and before == after
    line = next((line for line in output.splitlines() if "takes access from" in line), "")
    people = ["the user bob", "the group bob", "every other local user"]
    assert [who for who in people if who in line] == loses


@needs_docker
@pytest.mark.parametrize(
    ("directory", "expected"),
    [("bob:bob 755", "0:0 755"), ("root:argus 770", "0:0 755"), ("root:argus 750", "0:8120 750")],
)
def test_a_directory_others_control_becomes_roots_and_a_closed_one_stays(directory: str, expected: str) -> None:
    owner, mode = directory.split()
    output, state = host(
        f"ready; install -g argus -m 640 /dev/null $F; chown {owner} /etc/argus; chmod {mode} /etc/argus\n"
        "setup --yes; echo --; stat -c '%u:%g %a' /etc/argus"
    )
    assert output.endswith("exit=0") and state == expected


DOCKER = "printf '#!/bin/sh\\necho \"[name=seccomp,profile=builtin %s]\"\\n' name={} >/usr/bin/docker; chmod 755 /usr/bin/docker"


@needs_docker
@pytest.mark.parametrize(
    ("broken", "options", "next_step"),
    [
        ("groupadd -g 4000 argus", "", "sudo groupmod --gid 8120 argus"),
        ("groupadd -g 8120 media", "", "use media in place of argus"),
        ("ready; touch /root/real; ln -s /root/real $F", "", "is a symbolic link to /root/real"),
        ("ready; ln -s /nowhere $F", "", "is a symbolic link to /nowhere"),
        ("ready; mkdir $F", "", "sudo rmdir /etc/argus/suite.env"),
        ("ready; mkfifo $F", "", "is not an ordinary file"),
        ("mkdir /tmp/x; ln -s /tmp/x /etc/argus", "", "Put a real directory there"),
        ("touch /etc/argus", "", "is not a directory"),
        ("install -d -m 700 /etc/argus", "", "sudo sh /setup-host.sh"),
        ("ready; touch $F; own", "--move-own", "exists already"),
        ("true", "--move-own", "there is no ordinary file at /home/alice/.config/argus/suite.env"),
        ("true", "--gpu-lock", "needs systemd-tmpfiles"),
        (f"true; echo {SECRET} >/etc/tmpfiles.d/argus-gpu.conf; cp /bin/true /usr/bin/systemd-tmpfiles", "--gpu-lock", gpu.TMPFILES_LINE),
        (DOCKER.format("rootless"), "", "env_file:"),
        (DOCKER.format("userns"), "", "env_file:"),
        ("printf '#!/bin/sh\\necho Darwin\\n' >/usr/local/bin/uname; chmod 755 /usr/local/bin/uname", "", "this is Darwin"),
        ("rm /usr/sbin/groupadd", "", "groupadd is not installed"),
        ("true", f"--token-for {SECRET.upper()}", "takes a service's name"),
        ("true", f"--token {SECRET}", "unknown option"),
    ],
)  # fmt: skip
def test_what_it_can_not_decide_stops_it_with_a_next_step(broken: str, options: str, next_step: str) -> None:
    output, same = host(
        f"mkdir -p /etc/tmpfiles.d; {broken}\nall >/tmp/a; setup --yes {options}; echo --; all | cmp - /tmp/a && echo same"
    )
    assert output.endswith("Nothing was changed.\nexit=2") and same == "same"
    assert next_step in output and "  * " not in output and SECRET not in output.lower()


@needs_docker
def test_it_asks_first_and_without_a_terminal_says_so() -> None:
    no_terminal, no, same, yes, state = host(
        """
        all >/tmp/a; setup; echo --; echo n | script -qec "su alice -c 'sh /setup-host.sh'" /dev/null; echo --
        all | cmp - /tmp/a && echo same; echo --
        echo y | script -qec "su alice -c 'sh /setup-host.sh'" /dev/null; echo --; state
        """
    )
    assert "Add --yes" in no_terminal and no_terminal.endswith("exit=2")
    assert "Go ahead?" in no and "Nothing was changed." in no and same == "same"
    assert "Done." in yes and [state] == READY


@needs_docker
def test_an_own_file_is_left_alone_or_moved_whole() -> None:
    """Moving: the copy is renamed into place complete, and the user's file goes only after that."""
    left, kept, broken, still, moved, state, gone = host(
        """
        own; sha256sum <$OWN >/tmp/sum; setup --yes; echo --; sha256sum <$OWN | cmp - /tmp/sum && echo kept; rm $F; echo --
        printf '#!/bin/sh\\nexit 1\\n' >/usr/local/bin/mv; chmod 755 /usr/local/bin/mv; setup --yes --move-own; echo --
        [ -e $F ] || sha256sum <$OWN | cmp - /tmp/sum && echo kept; rm /usr/local/bin/mv; echo --
        setup --yes --move-own; echo --; state; sha256sum <$F | cmp - /tmp/sum; echo --; [ -e $OWN ] || echo gone
        """
    )
    assert "--move-own" in left and left.endswith("exit=0") and kept == "kept"
    assert "Stopped at the error above" in broken and broken.endswith("exit=1") and still == "kept"
    assert moved.endswith("exit=0") and [state] == READY and gone == "gone"
    assert SECRET not in left + broken + moved


LINES = [
    "", "{n}=x", "{n}=", "{n}=  ", '{n}=""', "{n}=''", "{n}= # note", "{n}=#x", "export {n}=x", "export\t{n}=", "  {n} = x",
    "# {n}=x", "{n}_OLD=x", "X{n}=x", "{n}=x\n{n}=", "{n}=\n{n}=x", "{n}=x\r", "{n}=\r", "\ufeff{n}=x", "{n}", '{n}="x',
]  # fmt: skip


@needs_docker
def test_a_token_is_added_only_where_cortex_would_find_none() -> None:
    """Whatever the line looks like, the script and ``settings.parse_env`` agree on whether the name has a value."""
    name = peers.peer_token_env("lens")
    files = [line.format(n=name) for line in LINES]
    script = "ready; install -g argus -m 640 /dev/null $F\n"
    for text in files:
        octal = "".join(f"\\{byte:03o}" for byte in text.encode())
        script += f"printf '{octal}' >$F; cp $F /tmp/b; sh -x /setup-host.sh --yes --token-for lens >/tmp/out 2>&1\n"
        # what was there is still there, what was added is the token, and not even a trace of the run shows it
        script += (
            "cmp -n $(stat -c %s /tmp/b) $F /tmp/b && echo kept; added=$(tail -c +$(($(stat -c %s /tmp/b) + 1)) $F)\n"
        )
        script += 'echo $added; [ -z "$added" ] || ! grep -q ${added#*=} /tmp/out || echo SHOWN; echo --\n'
    for text, result in zip(files, host(script)[:-1], strict=True):
        value = settings.parse_env(text.removeprefix("\ufeff"))[0].get(name, "").strip()
        wanted = r"kept" if value else rf"kept\n{name}=[0-9a-f]{{64}}"
        assert re.fullmatch(wanted, result.strip()), (text, result)


@needs_docker
def test_a_service_name_is_what_peers_says_it_is() -> None:
    names = ["lens", "echo-xtts", "a1", "a-1", "1a", "-a", "a-", "a--b", "A", "a_b", "a.b", "a\nb", "", "é"]
    script = "".join(f"sh /setup-host.sh --check --token-for '{name}' 2>&1; echo --\n" for name in names)
    for name, output in zip(names, host(script)[:-1], strict=True):
        try:
            assert f"Add {peers.peer_token_env(name)} " in output
        except ValueError:
            assert "takes a service's name" in output, name


@needs_docker
def test_the_gpu_lock_directory_is_made_only_when_asked_for() -> None:
    """The stand-in for systemd-tmpfiles does what its one ``d`` line says."""
    without, lock, line, second = host(
        """
        cat >/usr/bin/systemd-tmpfiles <<'END'
#!/bin/sh
read -r _ path mode user group _ <"$2"; install -d -o "$user" -g "$group" -m "$mode" "$path"
END
        chmod 755 /usr/bin/systemd-tmpfiles; mkdir -p /etc/tmpfiles.d
        setup --yes >/dev/null; [ -e /run/argus-gpu ] || echo none; echo --
        setup --yes --gpu-lock >/dev/null; stat -c '%u:%g %a' /run/argus-gpu; echo --
        cat /etc/tmpfiles.d/argus-gpu.conf; echo --; setup --yes --gpu-lock
        """
    )
    assert without == "none" and lock == f"0:{settings.SUITE_GID} {gpu.LOCK_DIR_MODE:o}"
    assert line == gpu.TMPFILES_LINE and "nothing to change" in second
