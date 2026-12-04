"""argus_cortex.codemods: what each rewrites, what it must leave alone, and that the result runs."""

from __future__ import annotations

import re
import textwrap

import pytest

pytest.importorskip("libcst")

from argus_cortex.codemods import fullmatch, read_upload  # noqa: E402
from argus_cortex.codemods.__main__ import main  # noqa: E402


def src(code: str) -> str:
    return textwrap.dedent(code).lstrip()


# ── fullmatch ────────────────────────────────────────────────────────────────


def test_compiled_and_direct_anchored_checks_become_fullmatch() -> None:
    code = src(
        r"""
        import re
        import re as _re

        _SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
        PATTERN = r"^[a-z][a-z0-9_]{0,31}$"
        _SHA = re.compile(PATTERN)


        def ok(v):
            return _SAFE_ID.match(v) and re.match(PATTERN, v) and _re.search(r"^\d+$", v) and _SHA.match(v)
        """
    )
    new, report = fullmatch.transform(code)
    assert new.count(".fullmatch(") == 4 and ".match(" not in new and ".search(" not in new
    assert len(report.rewritten) == 4
    assert report.safe_name == ["line 10:12: ^[A-Za-z0-9][A-Za-z0-9._-]*$"]
    ns: dict = {}
    exec(new, ns)  # noqa: S102
    assert not ns["ok"]("abc\n") and not ns["ok"]("12")


def test_a_function_local_re_import_is_seen() -> None:
    code = src(
        r"""
        SLOT = r"^[a-z][a-z0-9_]{0,31}$"


        def check(slot):
            import re as _re

            if not _re.match(SLOT, slot):
                raise ValueError(slot)
        """
    )
    new, report = fullmatch.transform(code)
    assert "_re.fullmatch(SLOT, slot)" in new and report.review == []


def test_each_rewrite_says_whether_it_only_tightens() -> None:
    code = src(
        r"""
        import re

        ID = re.compile(r"^[a-z]+$")
        MODEL = re.compile(r"^(ckpt|lora)_name$")


        def f(v, key, line):
            if not ID.match(v):
                raise ValueError
            if ID.search(v) is None:
                raise ValueError
            if MODEL.match(key):
                raise ValueError("names a model file")
            return ID.match(line)
        """
    )
    new, report = fullmatch.transform(code)
    assert len(report.rewritten) == 4
    assert [r.split(":")[0] for r in report.review] == ["line 12", "line 14"]  # refuses on match; returned
    lines = fullmatch.summary(report)
    assert sum(x.startswith("tightens") for x in lines) == 2 and sum(x.startswith("REVIEW") for x in lines) == 2


@pytest.mark.parametrize(
    "code",
    [
        'import re\nX = re.compile(r"^a$", re.M)\nX.match(v)\n',  # multiline: $ means end of line
        'import re\nre.match(r"^a$", v, re.MULTILINE | re.I)\n',
        'import re\nre.match(r"(?m)^a$", v)\n',
        'import re\nre.match(r"^a|b$", v)\n',  # top-level alternation changes meaning
        'import re\nre.match(r"^a", v)\n',  # a prefix check, on purpose
        'import re\nre.match(r"^a\\Z", v)\n',  # already exact
        'import re\nX = re.compile(r"^a$")\nX.match(v, 3)\n',  # pos changes the meaning
        "import re\nre.match(pattern_from_config, v)\n",  # unknown pattern
        'import re\nre.match(r"^a$", v, flags)\n',  # unknown flags
        "X.match(v)\n",  # no re import at all
        'import re\n\ndef f():\n    X = re.compile(r"^a$")\n    return X.match(v)\n',  # local, could be rebound
    ],
)
def test_left_alone(code: str) -> None:
    assert fullmatch.transform(code)[0] == code


@pytest.mark.parametrize(
    "rebinding",
    [
        'PAT = re.compile(r"a")',  # reassigned to an unanchored pattern
        "PAT = build()",  # reassigned to something unknown
        'PAT = OTHER = re.compile(r"a")',  # one of several targets
        'PAT, X = re.compile(r"a"), 1',  # a tuple target
        'if (PAT := re.compile(r"a")):\n    pass',  # a walrus
        'def reset():\n    global PAT\n    PAT = re.compile(r"a")',  # rebound from a function
        'for PAT in (re.compile(r"a"),):\n    pass',
        "from patterns import *",  # may export another PAT
        "type PAT = str",
        "def f[PAT](x: PAT) -> PAT:\n    return x",  # a type parameter
        "class C[*PAT]:\n    pass",
        "type T[**PAT] = int",
    ],
)
@pytest.mark.parametrize("first", [True, False])
def test_a_pattern_name_bound_more_than_once_is_left_alone(rebinding: str, first: bool) -> None:
    """Whichever binding comes last, in whichever branch: the name may not hold the anchored pattern."""
    anchored = 'PAT = re.compile(r"^a$")'
    body = [rebinding, anchored] if first else [anchored, rebinding]
    code = "\n".join(["import re", *body, "def f(v):\n    return PAT.match(v)", ""])
    assert fullmatch.transform(code)[0] == code


def test_a_pattern_name_captured_by_a_match_case_is_left_alone() -> None:
    cases = [
        "case PAT:\n        pass",
        "case [1, *PAT]:\n        pass",
        "case {**PAT}:\n        pass",
        "case int() as PAT:\n        pass",
    ]
    codes = [
        f'import re\nPAT = re.compile(r"^a$")\nmatch x:\n    {case}\n\ndef f(v):\n    return PAT.match(v)\n'
        for case in cases
    ]
    assert [fullmatch.transform(code)[0] for code in codes] == codes


def test_a_rebound_pattern_string_is_left_alone() -> None:
    code = 'import re\nP = r"^a$"\nP += "|b"\nX = re.compile(P)\n\ndef f(v):\n    return re.match(P, v) or X.match(v)\n'
    assert fullmatch.transform(code)[0] == code
    branches = 'import re\nif strict:\n    P = r"a"\nelse:\n    P = r"^a$"\nX = re.compile(P)\nX.match(v)\n'
    assert fullmatch.transform(branches)[0] == branches


def test_a_parameter_or_local_that_shadows_a_pattern_is_left_alone() -> None:
    code = 'import re\nPAT = re.compile(r"^a$")\n\ndef f(PAT, v):\n    return PAT.match(v)\n'
    assert fullmatch.transform(code)[0] == code


@pytest.mark.parametrize("pattern", [r"^[a-z]+$", r"^\d{3}-\d{4}$", r"^(a|b)c$", r"^$", r"^[^/]+\.json$"])
@pytest.mark.parametrize(
    "value", ["abc", "abc\n", "123-4567", "123-4567\n", "ac", "bc\n", "", "\n", "x.json", "x.json\n"]
)
def test_fullmatch_equals_match_except_for_the_trailing_newline(pattern: str, value: str) -> None:
    assert fullmatch.anchored(pattern)
    expected = bool(re.match(pattern, value)) and not value.endswith("\n")
    assert bool(re.fullmatch(pattern, value)) == expected


# ── read-upload ──────────────────────────────────────────────────────────────


def test_upload_reads_become_read_upload() -> None:
    code = src(
        """
        from fastapi import FastAPI, File, UploadFile

        app = FastAPI()


        @app.post("/one")
        async def one(file: UploadFile = File(...)):
            data = await file.read()
            return len(data)


        @app.post("/many")
        async def many(files: list[UploadFile] = File(...), note: str | None = None):
            out = [len(await f.read()) for f in files]
            for f in files:
                out.append(len(await f.read()))
            for i, g in enumerate(files):
                out.append(len(await g.read()))
            return out
        """
    )
    new, report = read_upload.transform(code)
    assert len(report.rewritten) == 4 and report.added_cap and report.review == []
    assert "from argus_cortex.limits import read_upload" in new
    assert new.count("await read_upload(") == 4 and "MAX_UPLOAD_BYTES = 50 * 1024 * 1024" in new
    assert "[len(await read_upload(f, MAX_UPLOAD_BYTES)) for f in files]" in new  # the comprehension's f too
    assert ".read()" not in new
    compile(new, "<codemod>", "exec")


@pytest.mark.parametrize(
    "annotation",
    [
        "Union[UploadFile, None]",
        "typing.Union[None, UploadFile]",
        "Annotated[UploadFile, File(...)]",
        "Annotated[UploadFile | None, File()]",
        "t.Annotated[Optional[UploadFile], File()]",
    ],
)
def test_every_spelling_of_an_upload_parameter_is_seen(annotation: str) -> None:
    code = f"async def f(up: {annotation}):\n    return await up.read()\n"
    assert "await read_upload(up, MAX_UPLOAD_BYTES)" in read_upload.transform(code)[0]


def test_annotated_metadata_is_not_the_type() -> None:
    code = "async def f(path: Annotated[Reader, UploadFile]):\n    return await path.read()\n"
    assert read_upload.transform(code)[0] == code


@pytest.mark.parametrize(
    "comprehension",
    [
        "[await f.read() for f in files]",
        "{await f.read() for f in files}",
        "{i: await f.read() for i, f in enumerate(files)}",
        "[await f.read() for group in groups for f in files]",
    ],
)
@pytest.mark.parametrize("annotation", ["list[UploadFile]", "Annotated[list[UploadFile], File()]"])
def test_uploads_iterated_in_a_comprehension_are_capped(comprehension: str, annotation: str) -> None:
    code = f"async def f(files: {annotation}, groups):\n    return {comprehension}\n"
    new, report = read_upload.transform(code)
    assert "await read_upload(f, MAX_UPLOAD_BYTES)" in new and ".read()" not in new and len(report.rewritten) == 1


def test_a_nested_function_sees_the_enclosing_uploads() -> None:
    code = src(
        """
        async def endpoint(file: UploadFile, other: UploadFile):
            async def body():
                return await file.read()

            async def shadowed(other):
                return await other.read()

            return await body(), await shadowed(open_stream())
        """
    )
    new, report = read_upload.transform(code)
    assert "return await read_upload(file, MAX_UPLOAD_BYTES)" in new  # the closure's read is capped
    assert "return await other.read()" in new  # the inner parameter is not the upload
    assert report.rewritten == ["line 3: await file.read()"]
    assert report.review == ["line 6: await other.read() (other is not a known UploadFile)"]


@pytest.mark.parametrize(
    "rebinding",
    [
        "file = open_stream()",
        "file: Reader = open_stream()",
        "file += 1",
        "if (file := open_stream()):\n        pass",
        "for file in streams:\n        pass",
        "for i, file in enumerate(streams):\n        pass",
        "async with session.get(url) as file:\n        pass",
        "try:\n        pass\n    except Exception as file:\n        pass",
    ],
)
def test_a_rebound_upload_name_is_no_longer_an_upload(rebinding: str) -> None:
    """After the name is bound to something else, its read is not an upload read: reviewed, never rewritten."""
    code = f"async def f(file: UploadFile, streams):\n    {rebinding}\n    return await file.read()\n"
    new, report = read_upload.transform(code)
    assert (new, report.rewritten) == (code, [])
    assert [r.split(": ", 1)[1] for r in report.review] == ["await file.read() (file is not a known UploadFile)"]


@pytest.mark.parametrize(
    "loop",
    [
        "while True:\n        data = await file.read()\n        file = await next_part()",
        "for part in parts:\n        data = await file.read()\n        file = part",
        "while True:\n        data = await file.read()\n        if data:\n            file, rest = await split(data)",
        "while True:\n        data = await file.read()\n        async with opener() as file:\n            pass",
        "while True:\n        data = await file.read()\n        for file in parts:\n            pass",
        "while (data := await file.read()) and (file := await next_part()):\n        pass",
        "while True:\n        data = await file.read()\n        file = await file.read()",  # the rebinding value too
    ],
)
def test_an_upload_rebound_later_in_a_loop_is_not_rewritten_earlier_in_it(loop: str) -> None:
    """From the second pass, the read sees whatever the loop bound the name to: reviewed, never rewritten."""
    code = f"async def f(file: UploadFile, parts):\n    {loop}\n"
    new, report = read_upload.transform(code)
    assert (new, report.rewritten) == (code, [])
    assert report.review and all("file is rebound in the loop around it" in r for r in report.review)


def test_a_loop_that_rebinds_other_names_or_its_own_target_still_caps_the_upload() -> None:
    code = textwrap.dedent(
        """\
        async def f(file: UploadFile, files: list[UploadFile]):
            before = await file.read()
            while more():
                data = await file.read()
                total = len(data)
                def helper():
                    file = None
            for up in files:
                head = await up.read()
                up = head
        """
    )
    new, report = read_upload.transform(code)
    assert report.review == [] and len(report.rewritten) == 3
    assert "data = await read_upload(file, MAX_UPLOAD_BYTES)" in new
    assert "head = await read_upload(up, MAX_UPLOAD_BYTES)" in new


def test_after_the_loop_a_name_it_rebound_is_no_upload() -> None:
    code = "async def f(file: UploadFile):\n    while x:\n        file = await nxt()\n    return await file.read()\n"
    new, report = read_upload.transform(code)
    assert (new, report.rewritten) == (code, [])


@pytest.mark.parametrize(
    "loop",
    [
        "while True:\n        data = await file.read()\n        file = await next_part()",
        "while True:\n        data = await file.read()\n        with next_part() as file:\n            pass",
        "while True:\n        data = await file.read()\n        if (file := next_part()) is None:\n            break",
        "while True:\n        data = await file.read()\n        for file in parts:\n            pass",
        "while True:\n        data = await file.read()\n        try:\n            go()\n"
        "        except OSError as file:\n            pass",
        "while (data := await file.read()):\n        file = await next_part()",
        "for part in parts:\n        data = await file.read()\n        file = part",
        "for part in parts:\n        while part:\n            data = await file.read()\n        file = part",
    ],
)
def test_a_name_rebound_later_in_a_loop_is_not_an_upload_earlier_in_it(loop: str) -> None:
    # The body runs again, so the read sees the rebinding from the second iteration on.
    code = f"async def h(file: UploadFile):\n    {loop}\n"
    new, report = read_upload.transform(code)
    assert new == code and not report.rewritten
    assert len(report.review) == 1 and "file is rebound in the loop around it" in report.review[0]


def test_a_loop_that_rebinds_other_names_keeps_its_upload_reads() -> None:
    code = textwrap.dedent(
        """
        async def h(file: UploadFile, files: list[UploadFile]):
            while True:
                data = await file.read()
                n = len(data)
                def helper(file):  # its own name
                    file = None
            for f in files:
                data = await f.read()
                f = None  # the loop target is bound afresh next time round
            while True:
                for f in files:
                    data = await f.read()
        """
    )
    new, report = read_upload.transform(code)
    assert new.count("await read_upload(") == 3 and not report.review


def test_an_upload_reassigned_to_a_file_handle_is_not_rewritten() -> None:
    code = "async def f(file: UploadFile, path):\n    file = open(path, 'rb')\n    return await file.read()\n"
    new, report = read_upload.transform(code)
    assert (new, report.rewritten) == (code, [])


def test_a_read_in_the_rebinding_value_is_still_the_upload() -> None:
    code = "async def f(file: UploadFile):\n    file = await file.read()\n    return file\n"
    new, report = read_upload.transform(code)
    assert "file = await read_upload(file, MAX_UPLOAD_BYTES)" in new and report.rewritten == [
        "line 2: await file.read()"
    ]


def test_an_upload_annotated_local_is_an_upload() -> None:
    code = "async def f(form):\n    file: UploadFile = form['file']\n    return await file.read()\n"
    assert "return await read_upload(file, MAX_UPLOAD_BYTES)" in read_upload.transform(code)[0]


@pytest.mark.parametrize(
    "comprehension",
    ["[f for f in files]", "{f for f in files}", "{i: f for i, f in enumerate(files)}", "list(f for f in files)"],
)
def test_comprehension_targets_do_not_outlive_the_comprehension(comprehension: str) -> None:
    code = f"async def g(files: list[UploadFile]):\n    all_ = {comprehension}\n    f = open_stream()\n    return await f.read()\n"
    code2 = f"async def g(files: list[UploadFile], f):\n    all_ = {comprehension}\n    return await f.read()\n"
    results = [read_upload.transform(c) for c in (code, code2)]
    assert [(new, report.rewritten) for new, report in results] == [(code, []), (code2, [])]


@pytest.mark.parametrize(
    "comprehension",
    [
        "[(file := pick(x)) for x in xs]",
        "{(file := pick(x)) for x in xs}",
        "{x: (file := pick(x)) for x in xs}",
        "any((file := pick(x)) for x in xs)",
        "[x for x in xs if (file := pick(x))]",
        "[[(file := pick(y)) for y in x] for x in xs]",
    ],
)
def test_a_walrus_in_a_comprehension_rebinds_the_functions_name(comprehension: str) -> None:
    """PEP 572: it binds in the enclosing function, so the name is no longer an upload after the comprehension."""
    code = f"async def g(file: UploadFile, xs):\n    {comprehension}\n    return await file.read()\n"
    new, report = read_upload.transform(code)
    assert new == code and report.rewritten == []
    assert report.review == ["line 3: await file.read() (file is not a known UploadFile)"]


def test_a_comprehension_target_shadows_an_upload_only_inside_it() -> None:
    code = "async def g(f: UploadFile, others):\n    xs = [await f.read() for f in others]\n    return await f.read()\n"
    new, report = read_upload.transform(code)
    assert report.rewritten == ["line 3: await f.read()"]
    assert report.review == ["line 2: await f.read() (f is not a known UploadFile)"]


def test_reads_it_cannot_rewrite_are_listed_for_review(tmp_path, capsys) -> None:
    code = "async def f(files: list[UploadFile]):\n    return await asyncio.gather(*(f.read() for f in files))\n"
    new, report = read_upload.transform(code)
    assert new == code and report.review == ["line 2: f.read() is an upload read with no await of its own"]
    (tmp_path / "app.py").write_text(code)
    assert main(["read-upload", str(tmp_path)]) == 0  # nothing changed, but the summary still names the read
    assert "app.py: REVIEW, left as it was: line 2: f.read()" in capsys.readouterr().err


def test_the_cap_goes_below_the_docstring_when_there_is_no_top_level_import() -> None:
    """transform() always adds a top-level import first, so this is _with_cap's own guarantee."""
    import libcst as cst

    module = cst.parse_module('"""The upload routes."""\n\n\nasync def f(up):\n    return await up.read()\n')
    new = read_upload._with_cap(module).code
    assert new.startswith('"""The upload routes."""\n\nMAX_UPLOAD_BYTES = ')
    ns: dict = {}
    exec(new, ns)  # noqa: S102
    assert ns["__doc__"] == "The upload routes."
    bare = read_upload._with_cap(cst.parse_module("x = 1\n")).code  # no docstring, no import: first
    assert bare.startswith("\nMAX_UPLOAD_BYTES = ") and bare.endswith("x = 1\n")


@pytest.mark.parametrize(
    "code",
    [
        "async def f(path):\n    return await path.read()\n",  # not an upload
        "async def f(file: UploadFile):\n    return await file.read(1024)\n",  # already bounded
        "async def f(file: UploadFile):\n    return file.read()\n",  # not awaited (sync file API)
        "async def f(request):\n    return await request.body()\n",  # read_body needs a person
    ],
)
def test_upload_left_alone(code: str) -> None:
    assert read_upload.transform(code)[0] == code


# ── the command ──────────────────────────────────────────────────────────────


def test_check_reports_without_writing_then_rewrites(tmp_path, capsys) -> None:
    f = tmp_path / "pkg" / "ids.py"
    f.parent.mkdir()
    f.write_text('import re\n_ID = re.compile(r"^[a-z]+$")\nok = _ID.match\n\ndef g(v):\n    return _ID.match(v)\n')
    (tmp_path / ".venv").mkdir()
    (tmp_path / ".venv" / "x.py").write_text('import re\nre.match(r"^a$", v)\n')
    (tmp_path / "broken.py").write_text("def (:\n")
    before = f.read_text()

    assert main(["fullmatch", str(tmp_path), "--check"]) == 1
    out, err = capsys.readouterr()
    assert "+    return _ID.fullmatch(v)" in out and f.read_text() == before
    assert "broken.py: skipped" in err and ".venv" not in out

    assert main(["fullmatch", str(tmp_path)]) == 0
    assert "_ID.fullmatch(v)" in f.read_text() and "ok = _ID.match" in f.read_text()
    assert main(["fullmatch", str(tmp_path), "--check"]) == 0  # idempotent


_CHECK = 'import re\n\ndef g(v):\n    return re.match(r"^a$", v)\n'


def test_a_file_that_is_not_utf8_is_skipped_and_the_run_goes_on(tmp_path, capsys) -> None:
    (tmp_path / "a.py").write_text(_CHECK)
    legacy = tmp_path / "b_latin1.py"
    legacy.write_bytes('# caf\xe9\nimport re\nre.match(r"^a$", v)\n'.encode("latin-1"))
    (tmp_path / "c.py").write_text(_CHECK)
    before = legacy.read_bytes()

    assert main(["fullmatch", str(tmp_path)]) == 0
    err = capsys.readouterr().err
    assert "b_latin1.py: skipped (UnicodeDecodeError" in err and "fullmatch: 2 file(s) changed" in err
    assert "re.fullmatch" in (tmp_path / "a.py").read_text() and "re.fullmatch" in (tmp_path / "c.py").read_text()
    assert legacy.read_bytes() == before


@pytest.mark.parametrize("newline", ["\r\n", "\n"])
def test_a_rewrite_keeps_the_files_line_endings(tmp_path, capsys, newline: str) -> None:
    f = tmp_path / "ids.py"
    f.write_bytes(_CHECK.replace("\n", newline).encode())
    assert main(["fullmatch", str(f), "--check"]) == 1
    assert capsys.readouterr().out.count("\n+") == 2  # the header and the one line that changes, not every line
    assert main(["fullmatch", str(f)]) == 0
    assert f.read_bytes() == _CHECK.replace(".match(", ".fullmatch(").replace("\n", newline).encode()


@pytest.mark.parametrize(
    "comprehension",
    [
        "[await file.read() for x in xs if (file := pick(x))]",
        "[(await file.read(), (file := pick(x))) for x in xs]",
        "{x: await file.read() for x in xs if (file := pick(x))}",
        "[[await file.read() for y in x if (file := pick(y))] for x in xs]",
        "[[await file.read() for y in x] for x in xs if (file := pick(x))]",
    ],
)
def test_a_read_in_a_comprehension_whose_walrus_rebinds_the_name_is_not_rewritten(comprehension: str) -> None:
    """The element is visited before the clauses, and runs again after a walrus anywhere in the comprehension."""
    code = f"async def g(file: UploadFile, xs):\n    return {comprehension}\n"
    new, report = read_upload.transform(code)
    assert (new, report.rewritten) == (code, [])
    assert report.review == ["line 2: await file.read() (file is not a known UploadFile)"]


@pytest.mark.parametrize(
    "rebinding",
    [
        "import other as file",
        "import file.sub",
        "from parts import file",
        "from parts import other as file",
        "match nxt():\n            case Part() as file:\n                pass",
        "match nxt():\n            case [first, *file]:\n                pass",
        "match nxt():\n            case {'a': 1, **file}:\n                pass",
        "try:\n            pass\n        except* OSError as file:\n            pass",
    ],
)
def test_an_import_a_match_capture_or_an_except_star_rebinds_the_name(rebinding: str) -> None:
    looped = f"async def f(file: UploadFile):\n    while True:\n        data = await file.read()\n        {rebinding}\n"
    new, report = read_upload.transform(looped)
    assert (new, report.rewritten) == (looped, [])
    assert report.review == ["line 3: await file.read() (file is rebound in the loop around it)"]
    after = f"async def f(file: UploadFile):\n    if True:\n        {rebinding}\n    return await file.read()\n"
    new, report = read_upload.transform(after)
    assert (new, report.rewritten) == (after, [])


def test_the_loop_is_blamed_only_for_an_upload_it_rebinds() -> None:
    code = (
        "async def f(file: UploadFile, p):\n"
        "    while True:\n"
        "        fh = open(p)\n"
        "        data = await fh.read()\n"
        "        file = nxt()\n"
        "        def inner(file):\n"
        "            return file.read()\n"
        "        async def closure():\n"
        "            return await file.read()\n"
        "    return await file.read()\n"
    )
    new, report = read_upload.transform(code)
    assert (new, report.rewritten) == (code, [])
    assert report.review == [
        "line 4: await fh.read() (fh is not a known UploadFile)",
        "line 9: await file.read() (file is rebound in the loop around it)",
        "line 10: await file.read() (file is not a known UploadFile)",
    ]
