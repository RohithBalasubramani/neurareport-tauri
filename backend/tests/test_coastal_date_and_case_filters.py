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


def test_report_day_end_stops_where_the_next_day_starts(tmp_path):
    # 06:00 -> 06:00 reports must not both count a batch logged at 06:00:15.
    db = tmp_path / "recipe_log.sqlite3"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE recipes (id INTEGER PRIMARY KEY, recipe_name TEXT, start_time TEXT)")
    con.executemany("INSERT INTO recipes (recipe_name, start_time) VALUES (?, ?)",
                    [("A", "2026-10-08 10:00:00"), ("B", "2026-10-09 05:59:59"),
                     ("C", "2026-10-09 06:00:00"), ("D", "2026-10-09 06:00:15")])
    con.commit(); con.close()
    loader = SQLiteDataFrameLoader(db)
    for end in ("2026-10-09 06:00", "2026-10-09 06:00:00"):
        day1 = loader.frame_date_filtered("recipes", "start_time", "2026-10-08 06:00:00", end)
        assert sorted(day1["recipe_name"]) == ["A", "B"], end
    day2 = loader.frame_date_filtered("recipes", "start_time", "2026-10-09 06:00:00", "2026-10-10 06:00:00")
    assert sorted(day2["recipe_name"]) == ["C", "D"]
    # "23:59" still means the rest of that day
    late = loader.frame_date_filtered("recipes", "start_time", "2026-10-08 00:00", "2026-10-08 23:59")
    assert list(late["recipe_name"]) == ["A"]


def test_records_logged_twice_are_counted_once(tmp_path):
    db = tmp_path / "recipe_log.sqlite3"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE recipes (id INTEGER PRIMARY KEY, recipe_name TEXT, start_time TEXT, bin1_act REAL)")
    con.executemany("INSERT INTO recipes (recipe_name, start_time, bin1_act) VALUES (?, ?, ?)",
                    [("THIRDPARTY", "2026-09-05 06:31:26", 49), ("THIRDPARTY", "2026-09-05 06:31:26", 49),
                     ("THIRDPARTY", "2026-09-05 06:40:00", 49)])
    con.commit(); con.close()
    contract = {"mapping": {"row_name": "recipes.recipe_name", "row_act": "recipes.bin1_act"},
                "date_columns": {"recipes": "start_time"},
                "row_tokens": ["row_name", "row_act"], "tokens": {"row_tokens": ["row_name", "row_act"]}}
    out = ContractAdapter(contract).resolve_row_data(SQLiteDataFrameLoader(db), {}, start_date="2026-09-05 06:00:00",
                                                     end_date="2026-09-06 06:00:00")
    assert len(out) == 2


def _runtime(tmp_path, rows, cols=("M_HRS", "M_MIN")):
    db = tmp_path / "test.db"
    con = sqlite3.connect(db)
    con.execute(f"CREATE TABLE neuract__RUNHOURS (timestamp_utc TEXT, {', '.join(c + ' REAL' for c in cols)})")
    con.executemany(f"INSERT INTO neuract__RUNHOURS VALUES ({', '.join('?' * (len(cols) + 1))})", rows)
    con.commit(); con.close()
    toks = ["machine_name", "run_date", "start_time", "end_time", "duration_sec", "shift_no", "total_time"]
    contract = {
        "mapping": {t: "COMPUTED" for t in toks},
        "join": {"parent_table": "neuract__RUNHOURS", "parent_key": "rowid", "child_table": "neuract__RUNHOURS", "child_key": "rowid"},
        "date_columns": {"neuract__RUNHOURS": "timestamp_utc"},
        "reshape_rules": [{"strategy": "WINDOW_DIFF", "source_table": "neuract__RUNHOURS", "timestamp_column": "timestamp_utc",
                           "column_groups": [{"machine_name": "M", "columns": list(cols)}], "output_columns": toks}],
        "row_tokens": toks, "tokens": {"row_tokens": toks},
    }
    return ContractAdapter(contract).resolve_row_data(SQLiteDataFrameLoader(db), {}, start_date="2026-11-28 06:00:00",
                                                      end_date="2026-11-29 06:00:00")


def _clock(sec):
    return f"2026-11-28T{6 + sec // 3600:02d}:{sec // 60 % 60:02d}:{sec % 60:02d}+05:30"


def test_runtime_minute_meter_read_every_34_s_is_one_run(tmp_path):
    # Meter counts whole minutes, logger reads every 34 s: half the readings show
    # no change although the machine runs non-stop for 30 minutes.
    rows = [(_clock(t), 100, (t // 60) % 60) for t in range(0, 1800, 34)]
    out = _runtime(tmp_path, rows)
    assert len(out) == 1
    assert abs(int(out.iloc[0]["duration_sec"]) - 29 * 60) <= 60


def test_runtime_stop_splits_runs_and_wobbling_seconds_add_nothing(tmp_path):
    rows, meter = [], 100 * 3600
    for t in range(0, 3600, 30):
        running = t < 900 or t >= 2700          # runs 15 min, stops 30 min, runs again
        if running and t:
            meter += 30
        wobble = 4 if (t // 30) % 2 else 31     # stopped: SEC flips 31 <-> 4, MIN stays
        sec = meter % 60 if running else wobble
        rows.append((_clock(t), meter // 3600, (meter // 60) % 60, sec))
    out = _runtime(tmp_path, rows, cols=("M_HRS", "M_MIN", "M_SEC"))
    assert len(out) == 2
    assert abs(sum(int(d) for d in out["duration_sec"]) - (900 + 870)) <= 90


def test_runtime_minutes_that_wrap_every_hour_keep_counting(tmp_path):
    # G5A_2_MC: HRS never moves, MIN wraps 59 -> 0 each hour.
    rows = [(_clock(t), 0, (t // 60) % 60) for t in range(0, 3 * 3600, 34)]
    out = _runtime(tmp_path, rows)
    assert len(out) == 1
    assert int(out.iloc[0]["duration_sec"]) > 3 * 3600 - 300


def test_counter_batches_start_when_the_previous_batch_finished():
    df = pd.DataFrame({
        "timestamp_utc": [f"2026-11-28T14:{m:02d}:00+05:30" for m in range(8)],
        "BATCH_COUNT": [0.0, 1.0, 1.0, 2.0, 2.0, 0.0, 1.0, 1.0],
    })
    adapter = ContractAdapter({"mapping": {}, "pre_aggregate": {
        "batch_column": "BATCH_COUNT", "timestamp_column": "timestamp_utc", "strategy": "first_per_run", "skip_value": 0}})
    out = adapter._apply_pre_aggregate_df(df)
    assert list(out["timestamp_utc"]) == ["2026-11-28T14:01:00+05:30", "2026-11-28T14:03:00+05:30", "2026-11-28T14:06:00+05:30"]
    assert list(out["prev_timestamp_utc"]) == ["", "2026-11-28T14:01:00+05:30", ""]


def test_value_labels_replace_sensor_fault_readings(tmp_path):
    db = tmp_path / "test.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE neuract__TEMPERATURES (timestamp_utc TEXT, A REAL)")
    con.executemany("INSERT INTO neuract__TEMPERATURES VALUES (?, ?)",
                    [("2026-11-28T06:00:05+05:30", 452), ("2026-11-28T06:00:11+05:30", 63011)])
    con.commit(); con.close()
    contract = {"mapping": {"row_a": "neuract__TEMPERATURES.A"},
                "row_computed": {"row_a": {"op": "divide", "left": "A", "right": 10}},
                "date_columns": {"neuract__TEMPERATURES": "timestamp_utc"},
                "value_labels": {">=1000": "Sensor fault"},
                "row_tokens": ["row_a"], "tokens": {"row_tokens": ["row_a"]}}
    out = ContractAdapter(contract).resolve_row_data(SQLiteDataFrameLoader(db), {}, start_date="2026-11-28 06:00:00",
                                                     end_date="2026-11-28 07:00:00")
    assert [str(v) for v in out["row_a"]] == ["45.2", "Sensor fault"]


def test_batch_running_when_the_report_starts_is_not_a_new_batch(tmp_path):
    # Batch 1 finished at 23:47 (counter -> 1); a report from 00:00 must not show
    # it again as a batch finishing at 00:00 - only batch 2 (00:10) is in it.
    db = tmp_path / "recipe_log.sqlite3"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE neuract__SCALE_2_3 (timestamp_utc TEXT, BATCH_COUNT REAL, WATER_PV REAL)")
    con.executemany("INSERT INTO neuract__SCALE_2_3 VALUES (?, ?, ?)", [
        ("2026-11-28T23:47:39+05:30", 1, 60), ("2026-11-28T23:59:55+05:30", 1, 60),
        ("2026-11-29T00:00:05+05:30", 1, 60), ("2026-11-29T00:10:19+05:30", 2, 61), ("2026-11-29T00:15:00+05:30", 2, 61)])
    con.commit(); con.close()
    contract = {
        "mapping": {"row_water": "neuract__SCALE_2_3.WATER_PV"},
        "date_columns": {"neuract__SCALE_2_3": "timestamp_utc"},
        "pre_aggregate": {"batch_column": "BATCH_COUNT", "timestamp_column": "timestamp_utc",
                          "strategy": "first_per_run", "skip_value": 0},
        "row_tokens": ["row_water"], "tokens": {"row_tokens": ["row_water"]},
    }
    loader = SQLiteDataFrameLoader(db)
    night = ContractAdapter(contract).resolve_row_data(loader, {}, start_date="2026-11-29 00:00:00", end_date="2026-11-29 06:00:00")
    assert [float(v) for v in night["row_water"]] == [61.0]
    both = ContractAdapter(contract).resolve_row_data(loader, {}, start_date="2026-11-28 06:00:00", end_date="2026-11-29 06:00:00")
    assert [float(v) for v in both["row_water"]] == [60.0, 61.0]


def test_shift_stock_reads_bin_weights_and_recipe_use_per_shift(tmp_path):
    db = tmp_path / "recipe_log.sqlite3"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE neuract__BIN_REMANING_WEIGHTS (timestamp_utc TEXT, BIN1 REAL)")
    con.executemany("INSERT INTO neuract__BIN_REMANING_WEIGHTS VALUES (?, ?)", [
        ("2026-11-28T05:59:58+05:30", 5), ("2026-11-28T06:00:00+05:30", 0), ("2026-11-28T14:00:01+05:30", 2364),
        ("2026-11-28T22:00:03+05:30", 2093), ("2026-11-29T06:00:03+05:30", 129)])
    con.execute("CREATE TABLE recipes (id INTEGER PRIMARY KEY, start_time TEXT, bin1_act REAL)")
    con.executemany("INSERT INTO recipes (start_time, bin1_act) VALUES (?, ?)", [
        ("2026-11-28 07:00:00", 983), ("2026-11-28 15:00:00", 4142), ("2026-11-29 01:00:00", 1964), ("2026-11-29 06:00:00", 50)])
    con.execute("CREATE TABLE neuract__OIL_STOCK (timestamp_utc TEXT, FISH_REM REAL)")
    con.executemany("INSERT INTO neuract__OIL_STOCK VALUES (?, ?)", [
        ("2026-11-28T06:00:16+05:30", 0), ("2026-11-28T06:00:17+05:30", 65428), ("2026-11-28T06:05:00+05:30", 0)])
    con.commit(); con.close()
    w = {"table": "neuract__BIN_REMANING_WEIGHTS", "column": "BIN1"}
    toks = ["item"] + [f"{s}_{k}" for s in "abc" for k in ("open", "cons", "close")] + ["a_add", "b_add", "c_add"]
    contract = {
        "mapping": {t: "COMPUTED" for t in toks},
        "join": {"parent_table": "neuract__BIN_REMANING_WEIGHTS", "parent_key": "rowid",
                 "child_table": "neuract__BIN_REMANING_WEIGHTS", "child_key": "rowid"},
        "date_columns": {"neuract__BIN_REMANING_WEIGHTS": "timestamp_utc"},
        "reshape_rules": [{"strategy": "SHIFT_STOCK", "output_columns": toks,
                           "shifts": [{"name": "a", "start": "06:00", "end": "14:00"}, {"name": "b", "start": "14:00", "end": "22:00"},
                                      {"name": "c", "start": "22:00", "end": "06:00"}],
                           "items": [{"name": "BIN-1", "opening": {"kind": "reading", "at": "start", **w}, "added": {"kind": "balance"},
                                      "consumption": {"kind": "sum", "table": "recipes", "column": "bin1_act", "time_column": "start_time"},
                                      "closing": {"kind": "reading", "at": "end", **w}},
                                     {"name": "FISH OIL", "closing": {"kind": "snapshot", "at": "start", "table": "neuract__OIL_STOCK",
                                                                      "column": "FISH_REM", "signed16": True}}]}],
        "row_tokens": toks, "tokens": {"row_tokens": toks},
    }
    out = ContractAdapter(contract).resolve_row_data(SQLiteDataFrameLoader(db), {}, start_date="2026-11-28 06:00:00",
                                                     end_date="2026-11-29 06:00:00")
    bin1 = out.iloc[0]
    assert [bin1[c] for c in toks[1:10]] == [0, 983, 2364, 2364, 4142, 2093, 2093, 1964, 129]
    assert [bin1[f"{s}_add"] for s in "abc"] == [3347, 3871, 0]   # closing - opening + discharged
    fish = out.iloc[1]
    assert fish["a_close"] == -108 and pd.isna(fish["b_close"])   # 65428 = -108; nothing logged at 14:00


def test_counter_batches_get_a_running_number_that_survives_the_batch_filter(tmp_path):
    db = tmp_path / "recipe_log.sqlite3"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE neuract__SCALE_2_3 (timestamp_utc TEXT, BATCH_COUNT REAL, WATER_PV REAL)")
    counts = [0, 1, 2, 0, 1, 2, 3]
    con.executemany("INSERT INTO neuract__SCALE_2_3 VALUES (?, ?, ?)",
                    [(f"2026-11-28T14:{m:02d}:00+05:30", c, 40 + m) for m, c in enumerate(counts)])
    con.commit(); con.close()
    contract = {
        "mapping": {"row_seq": "neuract__SCALE_2_3.batch_seq", "row_total": "neuract__SCALE_2_3.batch_total"},
        "date_columns": {"neuract__SCALE_2_3": "timestamp_utc"},
        "filters": {"optional": {"batch_number": "neuract__SCALE_2_3.BATCH_COUNT"}},
        "pre_aggregate": {"batch_column": "BATCH_COUNT", "timestamp_column": "timestamp_utc",
                          "strategy": "first_per_run", "skip_value": 0},
        "row_tokens": ["row_seq", "row_total"], "tokens": {"row_tokens": ["row_seq", "row_total"]},
    }
    loader = SQLiteDataFrameLoader(db)
    window = dict(start_date="2026-11-28 06:00:00", end_date="2026-11-29 06:00:00")
    picked = ContractAdapter(contract).resolve_row_data(loader, {}, value_filters={"batch_number": ["2"]}, **window)
    assert [int(v) for v in picked["row_seq"]] == [2, 4] and {int(v) for v in picked["row_total"]} == {5}


def test_shift_stock_hand_additions_and_scale_batches(tmp_path):
    db = tmp_path / "recipe_log.sqlite3"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE neuract__HAND2 (timestamp_utc TEXT, H2_M1_NAME TEXT, H2_M1_SP REAL, H2_M1_PV REAL, H2_M2_NAME TEXT, H2_M2_SP REAL, H2_M2_PV REAL)")
    # two batches of salt 10/10 (screen fills, then clears), one with a glitch reading in between
    con.executemany("INSERT INTO neuract__HAND2 VALUES (?, ?, ?, ?, ?, ?, ?)", [
        ("2026-10-23T09:00:00+05:30", "", 0, 0, "", 0, 0), ("2026-10-23T09:26:00+05:30", "salt", 10, 9, "", 0, 0),
        ("2026-10-23T09:27:00+05:30", "salt", 10, 10, "", 0, 0), ("2026-10-23T09:29:00+05:30", "", 0, 0, "", 0, 0),
        ("2026-10-23T09:35:00+05:30", None, 10, 10, "", 0, 0), ("2026-10-23T10:24:00+05:30", "", 0, 0, "", 0, 0)])
    con.execute("CREATE TABLE neuract__SCALE_2_3 (timestamp_utc TEXT, BATCH_COUNT REAL, SOYA_OIL_PV REAL)")
    con.executemany("INSERT INTO neuract__SCALE_2_3 VALUES (?, ?, ?)", [
        ("2026-10-23T09:00:00+05:30", 0, 5), ("2026-10-23T09:10:00+05:30", 1, 9), ("2026-10-23T09:11:00+05:30", 1, 9),
        ("2026-10-23T09:30:00+05:30", 2, 8), ("2026-10-23T15:00:00+05:30", 3, 7)])
    con.commit(); con.close()
    watch = ["H2_M1_SP", "H2_M1_PV", "H2_M2_SP", "H2_M2_PV"]
    hand = {"kind": "hand_add", "table": "neuract__HAND2", "watch": watch}
    items = [{"name": f"MIXER-1 MATERIAL {i}", "name_from": {"table": "neuract__HAND2", "column": f"H2_M{i}_NAME"},
              "name_format": "MIXER-1 {name}", "hide_empty": True,
              "parts": {"set": {**hand, "column": f"H2_M{i}_SP"}, "act": {**hand, "column": f"H2_M{i}_PV"}}} for i in (1, 2)]
    items.append({"name": "SOYA OIL", "parts": {"act": {"kind": "batch_sum", "table": "neuract__SCALE_2_3",
                                                        "column": "SOYA_OIL_PV", "counter": "BATCH_COUNT"}}})
    toks = ["item", "a_set", "a_act", "b_act"]
    contract = {
        "mapping": {t: "COMPUTED" for t in toks},
        "join": {"parent_table": "neuract__HAND2", "parent_key": "rowid", "child_table": "neuract__HAND2", "child_key": "rowid"},
        "date_columns": {"neuract__HAND2": "timestamp_utc"},
        "reshape_rules": [{"strategy": "SHIFT_STOCK", "output_columns": toks, "items": items,
                           "shifts": [{"name": "a", "start": "06:00", "end": "14:00"}, {"name": "b", "start": "14:00", "end": "22:00"}]}],
        "row_tokens": toks, "tokens": {"row_tokens": toks},
    }
    out = ContractAdapter(contract).resolve_row_data(SQLiteDataFrameLoader(db), {}, start_date="2026-10-23 06:00:00",
                                                     end_date="2026-10-24 06:00:00")
    rows = {r["item"]: r for r in out.to_dict("records")}
    assert set(rows) == {"MIXER-1 SALT", "SOYA OIL"}          # empty slot 2 hidden, name from the PLC
    assert rows["MIXER-1 SALT"]["a_set"] == 20 and rows["MIXER-1 SALT"]["a_act"] == 20
    assert rows["SOYA OIL"]["a_act"] == 17 and rows["SOYA OIL"]["b_act"] == 7   # batches 1+2 in A, 3 in B


def _seq_db(tmp_path):
    db = tmp_path / "recipe_log.sqlite3"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE neuract__SCALE_2_3 (timestamp_utc TEXT, BATCH_COUNT REAL, WATER_PV REAL)")
    counts = [0, 1, 2, 0, 1, 2, 3]   # finishes: 1 @14:01, 2 @14:02, 1 @14:04, 2 @14:05, 3 @14:06
    con.executemany("INSERT INTO neuract__SCALE_2_3 VALUES (?, ?, ?)",
                    [(f"2026-11-28T14:{m:02d}:00+05:30", c, 40 + m) for m, c in enumerate(counts)])
    con.commit(); con.close()
    contract = {
        "mapping": {"row_plc": "neuract__SCALE_2_3.BATCH_COUNT", "row_seq": "neuract__SCALE_2_3.batch_seq"},
        "date_columns": {"neuract__SCALE_2_3": "timestamp_utc"},
        "filters": {"optional": {"batch_number": "neuract__SCALE_2_3.BATCH_COUNT"}},
        "pre_aggregate": {"batch_column": "BATCH_COUNT", "timestamp_column": "timestamp_utc",
                          "strategy": "first_per_run", "skip_value": 0, "filter_by": "sequence"},
        "row_tokens": ["row_plc", "row_seq"], "tokens": {"row_tokens": ["row_plc", "row_seq"]},
    }
    return db, contract


def test_batch_filter_by_running_number_picks_that_one_batch(tmp_path):
    db, contract = _seq_db(tmp_path)
    window = dict(start_date="2026-11-28 06:00:00", end_date="2026-11-29 06:00:00")
    picked = ContractAdapter(contract).resolve_row_data(
        SQLiteDataFrameLoader(db), {}, value_filters={"batch_number": ["4"]}, **window)
    assert [int(v) for v in picked["row_seq"]] == [4] and [int(float(v)) for v in picked["row_plc"]] == [2]


def test_batch_list_numbers_every_batch_with_its_finish_time(tmp_path):
    from backend.legacy.services.mapping.key_options import _batch_number_options

    db, contract = _seq_db(tmp_path)
    batches = ContractAdapter(contract).counter_batch_list(
        SQLiteDataFrameLoader(db), "2026-11-28 06:00:00", "2026-11-29 06:00:00")
    assert [n for n, _ in batches] == [1, 2, 3, 4, 5]
    values, labels = _batch_number_options(contract, db, "neuract__SCALE_2_3", "BATCH_COUNT", "timestamp_utc",
                                           "2026-11-28 06:00:00", "2026-11-29 06:00:00")
    assert values == ["1", "2", "3", "4", "5"] and labels["4"] == "4 - 28/11 14:05"
