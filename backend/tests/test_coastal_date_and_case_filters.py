"""Regression tests for the Coastal Feeds empty-report fault (Nov 2026).

1. Date filter: ``frame_date_filtered`` compared "2026-11-25T06:00" (text)
   against values stored as "2026-11-25 06:10:00". " " sorts before "T", so
   every batch of the start day was dropped and a 06:00-to-06:00 report kept
   only the batches between midnight and 06:00.
2. Recipe filter: the plant picked "fluto_28p" while current batches are
   logged as "FLUTO_28P"; exact matching returned nothing.
"""
from __future__ import annotations

import sqlite3

import pandas as pd

from backend.app.repositories.dataframes.sqlite_loader import SQLiteDataFrameLoader
from backend.app.services.reports.contract_adapter import ContractAdapter
from backend.app.services.reports.discovery_excel import _apply_value_filters


def _make_db(path):
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE recipes (id INTEGER PRIMARY KEY, recipe_name TEXT, start_time TEXT)")
    con.executemany(
        "INSERT INTO recipes (recipe_name, start_time) VALUES (?, ?)",
        [
            ("RAJUGARU", "2026-11-25 05:50:00"),   # before the report day
            ("RAJUGARU", "2026-11-25 10:00:00"),   # report day, before midnight
            ("FLUTO_28P", "2026-11-25 23:30:00"),  # report day, before midnight
            ("DELTA", "2026-11-26 02:00:00"),      # report day, after midnight
            ("DELTA", "2026-11-26 06:30:00"),      # after the report day
        ],
    )
    con.execute("CREATE TABLE logger (timestamp_utc TEXT, v REAL)")
    con.executemany(
        "INSERT INTO logger VALUES (?, ?)",
        [
            ("2026-11-25T05:59:50+05:30", 1),
            ("2026-11-25T06:00:08+05:30", 2),
            ("2026-11-25T23:00:00+05:30", 3),
            ("2026-11-26T05:59:56+05:30", 4),
            ("2026-11-26T06:01:10+05:30", 5),  # end bound "06:00" includes the whole minute only
        ],
    )
    con.commit()
    con.close()


def test_space_separated_dates_keep_the_whole_report_day(tmp_path):
    db = tmp_path / "recipe_log.sqlite3"
    _make_db(db)
    df = SQLiteDataFrameLoader(db).frame_date_filtered(
        "recipes", "start_time", "2026-11-25 06:00", "2026-11-26 06:00"
    )
    assert sorted(df["start_time"]) == [
        "2026-11-25 10:00:00",
        "2026-11-25 23:30:00",
        "2026-11-26 02:00:00",
    ]


def test_space_separated_dates_with_t_bounds_and_date_only_end(tmp_path):
    db = tmp_path / "recipe_log.sqlite3"
    _make_db(db)
    df = SQLiteDataFrameLoader(db).frame_date_filtered(
        "recipes", "start_time", "2026-11-25T06:00:00", "2026-11-26"
    )
    assert len(df) == 4  # date-only end includes the whole of 26 Nov


def test_t_separated_dates_still_work(tmp_path):
    db = tmp_path / "recipe_log.sqlite3"
    _make_db(db)
    df = SQLiteDataFrameLoader(db).frame_date_filtered(
        "logger", "timestamp_utc", "2026-11-25 06:00", "2026-11-26 06:00"
    )
    assert sorted(df["v"]) == [2, 3, 4]


def test_recipe_filter_ignores_letter_case(tmp_path):
    db = tmp_path / "recipe_log.sqlite3"
    _make_db(db)
    contract = {
        "mapping": {
            "row_recipe_name": "recipes.recipe_name",
            "row_no_of_batches": "recipes.__count__",
        },
        "join": {"parent_table": "recipes", "parent_key": "id", "child_table": "recipes", "child_key": "id"},
        "date_columns": {"recipes": "start_time"},
        "filters": {"optional": {"filter_recipe_code": "recipes.recipe_name"}},
        "group_aggregate": {
            "strategy": "group_by",
            "group_columns": ["recipe_name"],
            "aggregations": {"id": "min", "recipe_name": "first"},
            "count_as": "__count__",
        },
        "row_tokens": ["row_recipe_name", "row_no_of_batches"],
        "tokens": {"row_tokens": ["row_recipe_name", "row_no_of_batches"]},
    }
    df = ContractAdapter(contract).resolve_row_data(
        SQLiteDataFrameLoader(db),
        {},
        start_date="2026-11-25 06:00",
        end_date="2026-11-26 06:00",
        value_filters={"filter_recipe_code": ["fluto_28p", "rajugaru"]},
    )
    got = {r["row_recipe_name"]: int(r["row_no_of_batches"]) for r in df.to_dict("records")}
    assert got == {"FLUTO_28P": 1, "RAJUGARU": 1}


def test_first_per_run_keeps_every_batch_when_the_counter_resets():
    # Coastal SCALE_2_3: BATCH_COUNT counts 1, 2 then resets to 0 and counts 1, 2 again.
    df = pd.DataFrame(
        {
            "timestamp_utc": [f"2026-11-25T14:{m:02d}:00+05:30" for m in range(9)],
            "BATCH_COUNT": [0.0, 1.0, 1.0, 2.0, 0.0, 0.0, 1.0, 2.0, 2.0],
            "WATER_PV": [2, 45, 45, 47, 1, 1, 49, 44, 44],
        }
    )
    adapter = ContractAdapter(
        {
            "mapping": {},
            "pre_aggregate": {
                "batch_column": "BATCH_COUNT",
                "timestamp_column": "timestamp_utc",
                "strategy": "first_per_run",
                "skip_value": 0,
            },
        }
    )
    out = adapter._apply_pre_aggregate_df(df)
    assert list(out["WATER_PV"]) == [45, 47, 49, 44]  # four batches, not two
    assert list(out["end_timestamp_utc"]) == [
        "2026-11-25T14:02:00+05:30",
        "2026-11-25T14:03:00+05:30",
        "2026-11-25T14:06:00+05:30",
        "2026-11-25T14:08:00+05:30",
    ]


def test_discovery_value_filter_ignores_letter_case():
    df = pd.DataFrame({"recipe_name": ["FLUTO_28P", "fluto_28p", "DELTA"]})
    out = _apply_value_filters(df, [("recipe_name", ["Fluto_28P"])])
    assert list(out["recipe_name"]) == ["FLUTO_28P", "fluto_28p"]


def test_machine_filter_applies_after_run_intervals_are_built(tmp_path):
    # Coastal Machine Runtime: RUNHOURS has one column pair per machine; the
    # machine_name column only exists after WINDOW_DIFF builds the intervals.
    db = tmp_path / "test.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE neuract__RUNHOURS (timestamp_utc TEXT, C1A_MC_HRS REAL, C1A_MC_MIN REAL, C2A_MC_HRS REAL, C2A_MC_MIN REAL)")
    con.executemany(
        "INSERT INTO neuract__RUNHOURS VALUES (?, ?, ?, ?, ?)",
        [(f"2026-04-24T10:{m:02d}:00+05:30", 1, m, 5, m) for m in range(6)],  # both machines running
    )
    con.commit(); con.close()
    contract = {
        "mapping": {t: "COMPUTED" for t in ("machine_name", "run_date", "start_time", "end_time", "duration_sec", "shift_no", "total_time")},
        "join": {"parent_table": "neuract__RUNHOURS", "parent_key": "rowid", "child_table": "neuract__RUNHOURS", "child_key": "rowid"},
        "date_columns": {"neuract__RUNHOURS": "timestamp_utc"},
        "filters": {"optional": {"machine_name": "RUNTIME_MACHINE_FILTER"}},
        "reshape_rules": [{
            "strategy": "WINDOW_DIFF", "source_table": "neuract__RUNHOURS", "timestamp_column": "timestamp_utc",
            "column_groups": [
                {"machine_name": "C1A_MC", "columns": ["C1A_MC_HRS", "C1A_MC_MIN"]},
                {"machine_name": "C2A_MC", "columns": ["C2A_MC_HRS", "C2A_MC_MIN"]},
            ],
            "output_columns": ["machine_name", "run_date", "start_time", "end_time", "duration_sec", "shift_no", "total_time"],
        }],
        "row_tokens": ["machine_name", "run_date", "start_time", "end_time", "duration_sec", "shift_no", "total_time"],
        "tokens": {"row_tokens": ["machine_name", "run_date", "start_time", "end_time", "duration_sec", "shift_no", "total_time"]},
    }
    adapter = ContractAdapter(contract)
    loader = SQLiteDataFrameLoader(db)
    everything = adapter.resolve_row_data(loader, {}, start_date="2026-04-24 06:00", end_date="2026-04-25 06:00")
    assert set(everything["machine_name"]) == {"C1A_MC", "C2A_MC"}
    one = adapter.resolve_row_data(loader, {}, start_date="2026-04-24 06:00", end_date="2026-04-25 06:00",
                                   value_filters={"machine_name": ["c2a_mc"]})
    assert len(one) > 0 and set(one["machine_name"]) == {"C2A_MC"}


def test_batch_number_filter_keeps_every_batch_with_that_number(tmp_path):
    # Coastal SCALE_2_3, counter runs 1-2, reset, 1-2: picking "batch 2" must give
    # both batch-2s, not one merged batch (the filter has to wait for the run split).
    db = tmp_path / "recipe_log.sqlite3"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE neuract__SCALE_2_3 (timestamp_utc TEXT, BATCH_COUNT REAL, WATER_PV REAL)")
    counts = [0.0, 1.0, 1.0, 2.0, 2.0, 0.0, 1.0, 2.0, 2.0]
    pvs = [2, 45, 45, 47, 47, 1, 49, 44, 44]
    con.executemany(
        "INSERT INTO neuract__SCALE_2_3 VALUES (?, ?, ?)",
        [(f"2026-11-28T14:{m:02d}:00+05:30", c, p) for m, (c, p) in enumerate(zip(counts, pvs))],
    )
    con.commit(); con.close()
    contract = {
        "mapping": {"row_water": "neuract__SCALE_2_3.WATER_PV"},
        "date_columns": {"neuract__SCALE_2_3": "timestamp_utc"},
        "filters": {"optional": {"batch_number": "neuract__SCALE_2_3.BATCH_COUNT"}},
        "pre_aggregate": {"batch_column": "BATCH_COUNT", "timestamp_column": "timestamp_utc",
                          "strategy": "first_per_run", "skip_value": 0},
        "row_tokens": ["row_water"],
        "tokens": {"row_tokens": ["row_water"]},
    }
    adapter = ContractAdapter(contract)
    loader = SQLiteDataFrameLoader(db)
    window = dict(start_date="2026-11-28 06:00", end_date="2026-11-29 06:00")
    assert len(adapter.resolve_row_data(loader, {}, **window)) == 4
    two = adapter.resolve_row_data(loader, {}, value_filters={"batch_number": ["2"]}, **window)
    assert [float(v) for v in two["row_water"]] == [47.0, 44.0]
