"""Side-by-side comparison: sign agreement, monotonicity bar, formatting."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from research.data import SnapshotInfo
from research.rerun import (
    comparison_rows,
    export_named_snapshot,
    main,
    render_comparison,
    snapshot_name,
)


def _add_industry(path: Path, codes: list[str]) -> None:
    con = sqlite3.connect(path)
    try:
        con.execute("CREATE TABLE stock_industry (code TEXT, sector_code TEXT)")
        con.executemany(
            "INSERT INTO stock_industry VALUES (?, ?)",
            [(code, "S001") for code in codes],
        )
        con.commit()
    finally:
        con.close()


def _report(codes: int, factors: dict[str, tuple[float, float, float, float]]) -> dict:
    return {
        "market": {"codes": codes},
        "snapshot": {"end": "2026-12-04", "sha256": "abc123def456"},
        "factors": {
            name: {
                "test": {
                    "ic": {"ic_mean": ic, "icir": icir},
                    "groups": {"monotonicity": mono},
                    "long_short": {"ann_return": ls},
                }
            }
            for name, (ic, icir, mono, ls) in factors.items()
        },
    }


def test_sign_agreement_and_mono_bar():
    base = _report(928, {"A": (0.05, 0.46, 0.30, 0.22), "B": (-0.02, -0.17, -0.30, -0.06)})
    new = _report(5327, {"A": (0.04, 0.40, 0.42, 0.18), "B": (0.01, 0.05, 0.10, 0.02)})
    rows = {r["name"]: r for r in comparison_rows(base, new)}
    assert rows["A"]["sign_agrees"] is True
    assert rows["A"]["mono_holds"] is True
    assert rows["B"]["sign_agrees"] is False
    assert rows["B"]["mono_holds"] is False
    assert rows["A"]["ic_delta"] == pytest.approx(-0.01)


def test_monotonicity_tolerance_matches_conclusion_rule():
    base = _report(100, {"A": (0.05, 0.4, 0.4, 0.1)})
    new = _report(200, {"A": (0.05, 0.4, 0.39999999999999997, 0.1)})
    rows = {r["name"]: r for r in comparison_rows(base, new)}
    assert rows["A"]["mono_holds"] is True


def test_rendered_table_names_flips_and_failures():
    base = _report(928, {"A": (0.05, 0.46, 0.30, 0.22), "B": (-0.02, -0.17, -0.30, -0.06)})
    new = _report(5327, {"A": (0.04, 0.40, 0.42, 0.18), "B": (0.01, 0.05, 0.10, 0.02)})
    text = "\n".join(render_comparison(base, new))
    assert "928 只" in text and "5327 只" in text
    assert "| A |" in text and "| B |" in text
    assert "符号翻转：B" in text
    assert "不是因子有效性证据" in text


def test_factor_missing_on_one_side_is_not_counted_as_flip():
    base = _report(100, {"A": (0.05, 0.4, 0.5, 0.1)})
    new = _report(200, {"B": (0.05, 0.4, 0.5, 0.1)})
    rows = {r["name"]: r for r in comparison_rows(base, new)}
    assert rows["A"]["sign_agrees"] is None
    assert rows["B"]["sign_agrees"] is None
    text = "\n".join(render_comparison(base, new))
    assert "符号翻转：无" in text


def test_main_rejects_missing_baseline(tmp_path: Path):
    assert main(["--src", str(tmp_path / "nope.db"), "--baseline", str(tmp_path / "x.json")]) == 1


def test_main_runs_end_to_end_on_synthetic_db(tmp_path: Path):
    from tests.research.conftest import make_panel, write_sqlite

    import pandas as pd

    src = write_sqlite(
        tmp_path / "src.db",
        make_panel(pd.bdate_range("2022-01-03", periods=300), ["000001.SZ", "000002.SZ"]),
    )
    _add_industry(src, ["000001.SZ", "000002.SZ"])
    baseline = _report(2, {"REV_5": (0.01, 0.1, 0.2, 0.01)})
    baseline_path = tmp_path / "baseline.json"
    baseline_path.write_text(json.dumps(baseline), encoding="utf-8")
    out = tmp_path / "report.md"
    code = main(
        [
            "--src",
            str(src),
            "--baseline",
            str(baseline_path),
            "--snapshot",
            str(tmp_path / "snap.db"),
            "--out",
            str(out),
        ]
    )
    assert code == 0
    assert out.exists()
    assert out.with_suffix(".json").exists()


def test_snapshot_name_carries_date_codes_and_short_sha():
    info = _info(codes=5327, sha256="a1b2c3d4e5f6a7b8")
    assert snapshot_name(info, "20261207") == "quant-20261207-5327-a1b2c3d4.db"


def _info(codes: int, sha256: str) -> SnapshotInfo:
    return SnapshotInfo(
        path="/tmp/x.db",
        rows=1,
        codes=codes,
        start="2020-09-30",
        end="2026-12-04",
        mtime="2026-12-05T00:00:00",
        sha256=sha256,
        size_bytes=1024,
    )


def test_export_named_snapshot_renames_after_hashing(tmp_path: Path):
    from tests.research.conftest import make_panel, write_sqlite

    import pandas as pd

    src = write_sqlite(
        tmp_path / "src.db",
        make_panel(pd.bdate_range("2022-01-03", periods=10), ["000001.SZ", "000002.SZ"]),
    )
    dest = tmp_path / "archive"
    path, info = export_named_snapshot(src, dest, "20261207")
    assert path.parent == dest
    assert path.name == f"quant-20261207-2-{info.sha256[:8]}.db"
    assert path.is_file()
    assert info.size_bytes == path.stat().st_size
    assert not list(dest.glob("*.partial.db"))


def test_export_named_snapshot_refuses_to_clobber_archive(tmp_path: Path, monkeypatch):
    from tests.research.conftest import make_panel, write_sqlite

    import pandas as pd

    src = write_sqlite(
        tmp_path / "src.db",
        make_panel(pd.bdate_range("2022-01-03", periods=5), ["000001.SZ"]),
    )
    dest = tmp_path / "archive"
    first, info = export_named_snapshot(src, dest, "20261207")
    original = first.read_bytes()
    with pytest.raises(FileExistsError):
        export_named_snapshot(src, dest, "20261207")
    assert first.read_bytes() == original
    assert not list(dest.glob("*.partial.db"))


def test_export_named_snapshot_cleans_temp_on_failure(tmp_path: Path):
    dest = tmp_path / "archive"
    with pytest.raises(FileNotFoundError):
        export_named_snapshot(tmp_path / "missing.db", dest, "20261207")
    assert not list(dest.glob("*.partial.db"))
