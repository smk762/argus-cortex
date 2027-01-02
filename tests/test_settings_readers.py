"""``env_flag`` and ``get_int`` read a declared Setting, old names included (argus-cortex#409)."""

from __future__ import annotations

import pytest

from argus_cortex.server import env_flag
from argus_cortex.settings import Setting, get_int

FLAG = Setting("ARGUS_MADEUP_READ_ONLY", "Refuse writes.", aliases=("MADEUP_READ_ONLY",))
NUMBER = Setting("ARGUS_MADEUP_LIMIT", "A limit.", aliases=("MADEUP_LIMIT",))


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    monkeypatch.setenv("ARGUS_ENV_FILE", "off")
    for setting in (FLAG, NUMBER):
        for var in (setting.name, *setting.aliases):
            monkeypatch.delenv(var, raising=False)


def test_env_flag_reads_the_old_name(monkeypatch):
    assert env_flag(FLAG) is False
    monkeypatch.setenv("MADEUP_READ_ONLY", "Yes")
    assert env_flag(FLAG) is True
    monkeypatch.setenv("ARGUS_MADEUP_READ_ONLY", "0")
    assert env_flag(FLAG) is False


@pytest.mark.parametrize("var", ["ARGUS_MADEUP_READ_ONLY", "MADEUP_READ_ONLY"])
def test_env_flag_refuses_a_typo_naming_the_variable_that_holds_it(monkeypatch, var):
    monkeypatch.setenv(var, "enabled")
    with pytest.raises(ValueError, match=f"env flag {var} is set"):
        env_flag(FLAG)


def test_env_flag_takes_the_declared_default():
    assert env_flag(Setting("ARGUS_MADEUP_ON", "On unless told otherwise.", default="1")) is True


def test_get_int_reads_the_old_name_and_falls_back(monkeypatch):
    assert get_int(NUMBER, 3) == 3
    monkeypatch.setenv("MADEUP_LIMIT", "7")
    assert get_int(NUMBER, 3) == 7
    monkeypatch.setenv("ARGUS_MADEUP_LIMIT", "many")
    assert get_int(NUMBER, 3) == 3
    assert get_int(Setting("ARGUS_MADEUP_UNSET", "Declares its own.", default="9"), 3) == 9


def test_get_list_splits_on_commas_and_falls_back_when_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    from argus_cortex.settings import Setting, get_list  # noqa: PLC0415

    name = "ARGUS_TEST_MADE_UP_ORIGINS"
    monkeypatch.delenv(name, raising=False)
    assert get_list(name) == []
    assert get_list(name, "http://a.test, http://b.test") == ["http://a.test", "http://b.test"]
    for blank in ("", "  "):
        monkeypatch.setenv(name, blank)
        assert get_list(name, "http://a.test") == ["http://a.test"]
    monkeypatch.setenv(name, " http://c.test ,, http://d.test,")
    assert get_list(name, "http://a.test") == ["http://c.test", "http://d.test"]
    assert get_list(Setting(name, "made up"), "http://a.test") == ["http://c.test", "http://d.test"]
    monkeypatch.setenv(name, ",")
    assert get_list(name, "http://a.test") == []
