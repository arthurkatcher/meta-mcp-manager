from pathlib import Path

from meta_manager.runtime.envfile import load_env_file, merge_stdio_env


def test_load_env_file(tmp_path: Path):
    p = tmp_path / ".env"
    p.write_text(
        """
# comment
FOO=bar
export BAZ="qux"
QUOTED='hello'
EMPTY=
        """.strip()
        + "\n",
        encoding="utf-8",
    )
    env = load_env_file(p)
    assert env["FOO"] == "bar"
    assert env["BAZ"] == "qux"
    assert env["QUOTED"] == "hello"


def test_merge_explicit_wins(tmp_path: Path):
    p = tmp_path / "e.env"
    p.write_text("A=1\nB=2\n", encoding="utf-8")
    merged = merge_stdio_env({"B": "override"}, str(p))
    assert merged == {"A": "1", "B": "override"}
