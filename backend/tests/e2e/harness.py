# -*- coding: utf-8 -*-
"""
Opaque-Box E2E Test Harness for PR #2 (Multi-Month Hive Architecture).

Provides:
- IsolatedLogisticsWorkspace: stages minimal runtime files + logistics.db into an
  ephemeral TemporaryDirectory, reserves a free IPv4 port, launches server.py
  with cwd=staging_dir, and guarantees zero mutation of the live repository.
- HTTP/JSON/Multipart/OPTIONS helpers built on stdlib urllib.
- SQLite & CLI validator.py helpers scoped strictly to the staged DB copy.
- Authoritative R5 (2026-12) & 2026-11 baseline data oracles + programmatic
  Excel/CSV fixture builders (openpyxl / csv).
- Playwright Chromium auth, readiness, console/pageerror collectors, and
  offline db_data.js API interception helpers.
"""

from __future__ import annotations

import calendar
import contextlib
import csv
import importlib
import io
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, Iterable, List, Optional, Tuple

import openpyxl

BACKEND_DIR = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..")
)
REPO_ROOT = os.path.abspath(os.path.join(BACKEND_DIR, ".."))
FRONTEND_DIR = os.path.join(REPO_ROOT, "frontend")

_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))

ALLOWED_TABLES = ("schedules", "schedules_plan2", "schedules_plan3")

STANDARD_FABS_7X7 = [
    "FAB8AB",
    "FAB8CD",
    "FAB8E",
    "FAB8F",
    "FAB8S",
    "嘉晶篤行",
    "嘉晶創新",
]

INNER_FABS_6X6 = ["8AB", "8C", "8D", "8E", "8F", "8S"]

CAR_IDS = ["Car_A", "Car_B", "Car_C", "Car_D", "Car_E", "Car_U"]
REGULAR_CAR_IDS = ["Car_A", "Car_B", "Car_C", "Car_D", "Car_E"]

PLATES_2026_11 = {
    "Car_A": "KPC-6593",
    "Car_B": "KPC-6586",
    "Car_C": "KPC-6588",
    "Car_D": "KPA-7309",
    "Car_E": "KPC-6131",
    "Car_U": "RGE-2107",
}

PLATES_2026_12 = {
    "Car_A": "KPC-6586",
    "Car_B": "KPC-6588",
    "Car_C": "KPA-7309",
    "Car_D": "KPC-6593",
    "Car_E": "KPC-6131",
    "Car_U": "RGE-2107",
}

UM_DRIVERS = {"洪志成", "吳忠信", "何學禮", "陳俊宏"}
LIANCANG_DRIVERS = [
    "陳紹群",
    "黃煜程",
    "何峻哲",
    "黃朝裕",
    "李煒",
    "陳紹豐",
    "詹桂榮",
    "王顥鈞",
    "張立辰",
    "黃浩銓",
    "謝芳羽",
    "李本彬",
    "葉天誠",
    "陳盈忠",
]

# Authoritative 2026-12 R5 Format 2 (6x6 unidirectional outsourcing, lots, lot_size=22)
R5_2026_12_6X6: Dict[str, Dict[str, int]] = {
    "8AB": {"8AB": 0, "8C": 0, "8D": 0, "8E": 23, "8F": 33, "8S": 9},
    "8C": {"8AB": 0, "8C": 0, "8D": 0, "8E": 5, "8F": 10, "8S": 78},
    "8D": {"8AB": 0, "8C": 0, "8D": 0, "8E": 3, "8F": 5, "8S": 12},
    "8E": {"8AB": 328, "8C": 50, "8D": 364, "8E": 0, "8F": 7, "8S": 234},
    "8F": {"8AB": 633, "8C": 161, "8D": 400, "8E": 31, "8F": 0, "8S": 621},
    "8S": {"8AB": 40, "8C": 4, "8D": 4, "8E": 10, "8F": 18, "8S": 0},
}

R5_2026_12_OUTER_QUOTAS: Dict[str, int] = {
    "嘉晶篤行": 96,
    "嘉晶創新": 48,
}

# Symmetrized 22-corridor 24H batches (sum = 6,454)
R5_2026_12_22_CORRIDORS: Dict[Tuple[str, str], int] = {
    ("FAB8AB", "FAB8E"): 351,
    ("FAB8E", "FAB8AB"): 351,
    ("FAB8AB", "FAB8F"): 666,
    ("FAB8F", "FAB8AB"): 666,
    ("FAB8AB", "FAB8S"): 49,
    ("FAB8S", "FAB8AB"): 49,
    ("FAB8CD", "FAB8E"): 422,
    ("FAB8E", "FAB8CD"): 422,
    ("FAB8CD", "FAB8F"): 576,
    ("FAB8F", "FAB8CD"): 576,
    ("FAB8CD", "FAB8S"): 98,
    ("FAB8S", "FAB8CD"): 98,
    ("FAB8E", "FAB8F"): 38,
    ("FAB8F", "FAB8E"): 38,
    ("FAB8E", "FAB8S"): 244,
    ("FAB8S", "FAB8E"): 244,
    ("FAB8F", "FAB8S"): 639,
    ("FAB8S", "FAB8F"): 639,
    ("FAB8E", "嘉晶篤行"): 96,
    ("嘉晶篤行", "FAB8E"): 96,
    ("FAB8E", "嘉晶創新"): 48,
    ("嘉晶創新", "FAB8E"): 48,
}

# Baseline 2026-11 22-corridor 24H batches (sum = 5,742)
BASELINE_2026_11_22_CORRIDORS: Dict[Tuple[str, str], int] = {
    ("FAB8AB", "FAB8E"): 302,
    ("FAB8E", "FAB8AB"): 302,
    ("FAB8AB", "FAB8F"): 532,
    ("FAB8F", "FAB8AB"): 532,
    ("FAB8AB", "FAB8S"): 74,
    ("FAB8S", "FAB8AB"): 74,
    ("FAB8CD", "FAB8E"): 373,
    ("FAB8E", "FAB8CD"): 373,
    ("FAB8CD", "FAB8F"): 439,
    ("FAB8F", "FAB8CD"): 439,
    ("FAB8CD", "FAB8S"): 61,
    ("FAB8S", "FAB8CD"): 61,
    ("FAB8E", "FAB8F"): 45,
    ("FAB8F", "FAB8E"): 45,
    ("FAB8E", "FAB8S"): 43,
    ("FAB8S", "FAB8E"): 43,
    ("FAB8F", "FAB8S"): 858,
    ("FAB8S", "FAB8F"): 858,
    ("FAB8E", "嘉晶篤行"): 96,
    ("嘉晶篤行", "FAB8E"): 96,
    ("FAB8E", "嘉晶創新"): 48,
    ("嘉晶創新", "FAB8E"): 48,
}

R5_2026_12_SUSPEND_DATES = [
    "2026-12-07",
    "2026-12-08",
    "2026-12-09",
    "2026-12-10",
]

# Authoritative 2026-12 R5 31-day (Day, Night) roster
R5_2026_12_ROSTER: Dict[str, Dict[str, Tuple[Optional[str], Optional[str]]]] = {
    "2026-12-01": {"Car_A": ("陳紹群", "黃煜程"), "Car_B": ("何峻哲", "黃朝裕"), "Car_C": ("李煒", "陳紹豐"), "Car_D": ("詹桂榮", "王顥鈞"), "Car_E": ("張立辰", "黃浩銓"), "Car_U": (None, None)},
    "2026-12-02": {"Car_A": ("謝芳羽", "黃煜程"), "Car_B": ("李本彬", "陳紹豐"), "Car_C": ("李煒", "葉天誠"), "Car_D": ("詹桂榮", "王顥鈞"), "Car_E": ("張立辰", None), "Car_U": (None, "洪志成")},
    "2026-12-03": {"Car_A": ("陳紹群", "陳盈忠"), "Car_B": ("李本彬", "黃朝裕"), "Car_C": ("李煒", "陳紹豐"), "Car_D": ("張立辰", "黃煜程"), "Car_E": (None, None), "Car_U": ("吳忠信", "洪志成")},
    "2026-12-04": {"Car_A": ("陳紹群", "陳盈忠"), "Car_B": ("何峻哲", "黃朝裕"), "Car_C": ("李煒", "黃浩銓"), "Car_D": ("詹桂榮", "王顥鈞"), "Car_E": ("謝芳羽", None), "Car_U": (None, "何學禮")},
    "2026-12-05": {"Car_A": ("陳紹群", "陳盈忠"), "Car_B": ("何峻哲", "黃朝裕"), "Car_C": ("李本彬", "陳紹豐"), "Car_D": ("詹桂榮", "王顥鈞"), "Car_E": (None, "葉天誠"), "Car_U": ("吳忠信", None)},
    "2026-12-06": {"Car_A": ("陳紹群", "陳盈忠"), "Car_B": ("李本彬", "陳紹豐"), "Car_C": ("謝芳羽", "葉天誠"), "Car_D": ("詹桂榮", "王顥鈞"), "Car_E": ("張立辰", None), "Car_U": (None, "洪志成")},
    "2026-12-07": {"Car_A": ("李本彬", "黃浩銓"), "Car_B": ("詹桂榮", "陳紹豐"), "Car_C": (None, None), "Car_D": (None, None), "Car_E": (None, None), "Car_U": (None, None)},
    "2026-12-08": {"Car_A": ("無司機日", "無司機夜"), "Car_B": (None, None), "Car_C": (None, None), "Car_D": (None, None), "Car_E": (None, None), "Car_U": (None, None)},
    "2026-12-09": {"Car_A": ("無司機日", "黃煜程"), "Car_B": (None, None), "Car_C": (None, None), "Car_D": (None, None), "Car_E": (None, None), "Car_U": (None, None)},
    "2026-12-10": {"Car_A": ("陳紹群", "陳紹豐"), "Car_B": ("李煒", "葉天誠"), "Car_C": (None, None), "Car_D": (None, None), "Car_E": (None, None), "Car_U": (None, None)},
    "2026-12-11": {"Car_A": ("陳紹群", "陳盈忠"), "Car_B": ("李本彬", "黃朝裕"), "Car_C": ("李煒", "葉天誠"), "Car_D": ("詹桂榮", "黃煜程"), "Car_E": ("謝芳羽", None), "Car_U": (None, "洪志成")},
    "2026-12-12": {"Car_A": ("陳紹群", "陳盈忠"), "Car_B": ("何峻哲", "黃朝裕"), "Car_C": ("謝芳羽", "黃煜程"), "Car_D": ("詹桂榮", None), "Car_E": (None, None), "Car_U": ("吳忠信", "陳俊宏")},
    "2026-12-13": {"Car_A": ("陳紹群", "陳盈忠"), "Car_B": ("何峻哲", "黃朝裕"), "Car_C": ("李煒", "黃浩銓"), "Car_D": ("詹桂榮", "王顥鈞"), "Car_E": ("謝芳羽", None), "Car_U": (None, "陳俊宏")},
    "2026-12-14": {"Car_A": ("陳紹群", "陳紹豐"), "Car_B": ("何峻哲", "黃煜程"), "Car_C": ("李煒", "黃朝裕"), "Car_D": ("李本彬", "王顥鈞"), "Car_E": ("謝芳羽", None), "Car_U": (None, "洪志成")},
    "2026-12-15": {"Car_A": ("謝芳羽", "陳紹豐"), "Car_B": ("李本彬", "黃朝裕"), "Car_C": ("李煒", "黃煜程"), "Car_D": ("詹桂榮", "王顥鈞"), "Car_E": ("張立辰", None), "Car_U": (None, "洪志成")},
    "2026-12-16": {"Car_A": ("陳紹群", "陳盈忠"), "Car_B": ("謝芳羽", "黃朝裕"), "Car_C": ("李煒", "陳紹豐"), "Car_D": ("詹桂榮", "王顥鈞"), "Car_E": ("張立辰", "黃浩銓"), "Car_U": (None, None)},
    "2026-12-17": {"Car_A": ("陳紹群", "陳盈忠"), "Car_B": ("何峻哲", "黃朝裕"), "Car_C": ("李煒", "陳紹豐"), "Car_D": ("詹桂榮", "王顥鈞"), "Car_E": (None, "黃浩銓"), "Car_U": ("吳忠信", None)},
    "2026-12-18": {"Car_A": ("陳紹群", "陳盈忠"), "Car_B": ("李本彬", "黃浩銓"), "Car_C": ("謝芳羽", "葉天誠"), "Car_D": ("詹桂榮", "黃煜程"), "Car_E": ("張立辰", None), "Car_U": (None, "洪志成")},
    "2026-12-19": {"Car_A": ("謝芳羽", "陳盈忠"), "Car_B": ("李本彬", "陳紹豐"), "Car_C": ("李煒", "葉天誠"), "Car_D": ("張立辰", "黃煜程"), "Car_E": (None, None), "Car_U": ("吳忠信", "洪志成")},
    "2026-12-20": {"Car_A": ("陳紹群", "黃煜程"), "Car_B": ("何峻哲", "陳紹豐"), "Car_C": ("謝芳羽", "葉天誠"), "Car_D": ("詹桂榮", "王顥鈞"), "Car_E": (None, None), "Car_U": ("吳忠信", "洪志成")},
    "2026-12-21": {"Car_A": ("陳紹群", "陳盈忠"), "Car_B": ("何峻哲", "陳紹豐"), "Car_C": ("謝芳羽", "黃煜程"), "Car_D": ("詹桂榮", "王顥鈞"), "Car_E": ("張立辰", None), "Car_U": (None, "何學禮")},
    "2026-12-22": {"Car_A": ("陳紹群", "陳盈忠"), "Car_B": ("李本彬", "陳紹豐"), "Car_C": ("李煒", "黃浩銓"), "Car_D": ("詹桂榮", "王顥鈞"), "Car_E": ("謝芳羽", None), "Car_U": (None, "洪志成")},
    "2026-12-23": {"Car_A": ("陳紹群", "陳盈忠"), "Car_B": ("李本彬", "陳紹豐"), "Car_C": ("李煒", "葉天誠"), "Car_D": ("謝芳羽", "黃煜程"), "Car_E": ("張立辰", None), "Car_U": (None, "洪志成")},
    "2026-12-24": {"Car_A": ("陳紹群", "陳盈忠"), "Car_B": ("李本彬", "黃朝裕"), "Car_C": ("李煒", "葉天誠"), "Car_D": ("詹桂榮", "王顥鈞"), "Car_E": ("張立辰", "黃浩銓"), "Car_U": (None, None)},
    "2026-12-25": {"Car_A": ("張立辰", "陳盈忠"), "Car_B": ("何峻哲", "黃朝裕"), "Car_C": ("謝芳羽", "葉天誠"), "Car_D": ("詹桂榮", "王顥鈞"), "Car_E": (None, "黃浩銓"), "Car_U": ("吳忠信", None)},
    "2026-12-26": {"Car_A": ("陳紹群", "黃煜程"), "Car_B": ("何峻哲", "陳紹豐"), "Car_C": ("李煒", "葉天誠"), "Car_D": ("詹桂榮", "王顥鈞"), "Car_E": ("謝芳羽", None), "Car_U": (None, "洪志成")},
    "2026-12-27": {"Car_A": ("陳紹群", "黃煜程"), "Car_B": ("李本彬", "黃朝裕"), "Car_C": ("李煒", "陳紹豐"), "Car_D": ("謝芳羽", "王顥鈞"), "Car_E": ("張立辰", None), "Car_U": (None, "洪志成")},
    "2026-12-28": {"Car_A": ("陳紹群", "陳盈忠"), "Car_B": ("何峻哲", "黃朝裕"), "Car_C": ("謝芳羽", "陳紹豐"), "Car_D": ("詹桂榮", "王顥鈞"), "Car_E": ("張立辰", None), "Car_U": (None, "洪志成")},
    "2026-12-29": {"Car_A": ("張立辰", "陳盈忠"), "Car_B": ("何峻哲", "黃朝裕"), "Car_C": ("謝芳羽", "陳紹豐"), "Car_D": ("詹桂榮", "王顥鈞"), "Car_E": (None, "黃浩銓"), "Car_U": ("吳忠信", None)},
    "2026-12-30": {"Car_A": ("陳紹群", "陳盈忠"), "Car_B": ("李本彬", "陳紹豐"), "Car_C": ("李煒", "葉天誠"), "Car_D": ("謝芳羽", "黃煜程"), "Car_E": ("張立辰", None), "Car_U": (None, "洪志成")},
    "2026-12-31": {"Car_A": ("陳紹群", "陳盈忠"), "Car_B": ("李本彬", "黃朝裕"), "Car_C": ("李煒", "葉天誠"), "Car_D": ("詹桂榮", "黃煜程"), "Car_E": (None, None), "Car_U": ("吳忠信", "洪志成")},
}

EXPECTED_24_SCHEDULE_COLS = [
    "id",
    "car_id",
    "car_name",
    "stop_no",
    "shift",
    "shift_label",
    "fab_code",
    "station_raw",
    "station_location",
    "mode",
    "od_flow",
    "origin_fab",
    "dest_fab",
    "time_range",
    "arr_time",
    "dep_time",
    "arr_min",
    "dep_min",
    "dwell_mins",
    "transit_mins",
    "cargo_cmd",
    "sop_details",
    "capacity_batches",
    "is_break",
]


def find_free_ipv4_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def symmetrize_format2_6x6(
    matrix_6x6: Dict[str, Dict[str, int]],
    outer_quotas: Optional[Dict[str, int]] = None,
) -> Dict[Tuple[str, str], int]:
    """Derive 22 directed 24H corridors from 6x6 Format 2 matrix + outer quotas."""
    outer = outer_quotas if outer_quotas is not None else R5_2026_12_OUTER_QUOTAS
    alias = {"8AB": "FAB8AB", "8C": "FAB8CD", "8D": "FAB8CD", "8E": "FAB8E", "8F": "FAB8F", "8S": "FAB8S"}
    merged: Dict[Tuple[str, str], int] = {}
    for f_raw, row in matrix_6x6.items():
        f_std = alias.get(f_raw, f_raw)
        for t_raw, val in row.items():
            t_std = alias.get(t_raw, t_raw)
            if f_std == t_std:
                continue
            merged[(f_std, t_std)] = merged.get((f_std, t_std), 0) + int(val)

    corridors: Dict[Tuple[str, str], int] = {}
    inner_std = ["FAB8AB", "FAB8CD", "FAB8E", "FAB8F", "FAB8S"]
    for i, u in enumerate(inner_std):
        for v in inner_std[i + 1 :]:
            bidir = merged.get((u, v), 0) + merged.get((v, u), 0)
            if bidir > 0:
                corridors[(u, v)] = bidir
                corridors[(v, u)] = bidir

    for outer_fab in ("嘉晶篤行", "嘉晶創新"):
        q = int(outer.get(outer_fab, 0))
        if q > 0:
            corridors[("FAB8E", outer_fab)] = q
            corridors[(outer_fab, "FAB8E")] = q
    return corridors


def build_format2_demand_xlsx(
    matrix_6x6: Optional[Dict[str, Dict[str, int]]] = None,
    outer_quotas: Optional[Dict[str, int]] = None,
    lot_size: int = 22,
    output_path: Optional[str] = None,
    header_aliases: Optional[Dict[str, str]] = None,
) -> bytes:
    """Build a Format 2 (6x6 unidirectional outsourcing + outer quotas) Excel workbook."""
    mat = matrix_6x6 if matrix_6x6 is not None else R5_2026_12_6X6
    outer = outer_quotas if outer_quotas is not None else R5_2026_12_OUTER_QUOTAS
    aliases = header_aliases or {}

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Format2_Demand"

    ws.cell(1, 1, "lot size")
    ws.cell(1, 2, lot_size)
    ws.cell(1, 3, "To")

    headers = [aliases.get(f, f) for f in INNER_FABS_6X6]
    ws.cell(2, 2, "From \\ To")
    for idx, h in enumerate(headers, start=3):
        ws.cell(2, idx, h)
    ws.cell(2, 3 + len(INNER_FABS_6X6), "Sum")

    for r_offset, f_from in enumerate(INNER_FABS_6X6):
        r_idx = 3 + r_offset
        ws.cell(r_idx, 1, "From" if r_offset == 0 else None)
        ws.cell(r_idx, 2, aliases.get(f_from, f_from))
        row_total = 0
        for c_offset, f_to in enumerate(INNER_FABS_6X6):
            val = int(mat.get(f_from, {}).get(f_to, 0))
            ws.cell(r_idx, 3 + c_offset, val)
            row_total += val
        ws.cell(r_idx, 3 + len(INNER_FABS_6X6), row_total)

    # Outer-fab editable quota block
    outer_start = 3 + len(INNER_FABS_6X6) + 1
    ws.cell(outer_start, 2, "外廠配額")
    ws.cell(outer_start, 3, "單向批數")
    ws.cell(outer_start + 1, 2, aliases.get("嘉晶篤行", "嘉晶 (篤行)"))
    ws.cell(outer_start + 1, 3, int(outer.get("嘉晶篤行", 96)))
    ws.cell(outer_start + 2, 2, aliases.get("嘉晶創新", "嘉晶 (創新)"))
    ws.cell(outer_start + 2, 3, int(outer.get("嘉晶創新", 48)))

    buf = io.BytesIO()
    wb.save(buf)
    data = buf.getvalue()
    if output_path:
        with open(output_path, "wb") as f:
            f.write(data)
    return data


def build_format1_demand_xlsx(
    corridors: Optional[Dict[Tuple[str, str], int]] = None,
    output_path: Optional[str] = None,
    fab_headers: Optional[List[str]] = None,
    include_diagonal_val: int = 0,
) -> bytes:
    """Build a Format 1 (7x7 symmetric) Excel workbook with concrete numeric values."""
    corr = corridors if corridors is not None else BASELINE_2026_11_22_CORRIDORS
    default_headers = ["FAB8AB", "FAB8CD", "FAB8E", "FAB8F", "FAB8S", "嘉晶 (篤行)", "嘉晶 (創新)"]
    headers = fab_headers if fab_headers is not None else default_headers
    std_order = STANDARD_FABS_7X7

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Demand_7x7"
    ws.cell(1, 3, "To")
    for idx, h in enumerate(headers, start=3):
        ws.cell(2, idx, h)
    ws.cell(2, 3 + len(std_order), "Sum")

    for r_off, f_from in enumerate(std_order):
        r_idx = 3 + r_off
        ws.cell(r_idx, 1, "From" if r_off == 0 else None)
        ws.cell(r_idx, 2, headers[r_off])
        row_sum = 0
        for c_off, f_to in enumerate(std_order):
            if f_from == f_to:
                val = include_diagonal_val
            else:
                val = int(corr.get((f_from, f_to), 0))
            ws.cell(r_idx, 3 + c_off, val if (val != 0 or f_from == f_to and include_diagonal_val != 0) else None)
            row_sum += val
        ws.cell(r_idx, 3 + len(std_order), row_sum)

    buf = io.BytesIO()
    wb.save(buf)
    data = buf.getvalue()
    if output_path:
        with open(output_path, "wb") as f:
            f.write(data)
    return data


def build_synthetic_roster(
    year_month: str,
    num_days: Optional[int] = None,
    inject_collision: bool = False,
    inject_double_shift: bool = False,
) -> Dict[str, Dict[str, Tuple[Optional[str], Optional[str]]]]:
    """
    Generate a clean 28/29/30/31-day (or custom num_days) driver roster with 0 collisions,
    0 24H double-shifts, and max consecutive streak <= 5 days (unless fault-injected).
    """
    year, month = map(int, year_month.split("-"))
    days_count = num_days if num_days is not None else calendar.monthrange(year, month)[1]
    # 12 distinct regular drivers split into 6 Day-pool and 6 Night-pool -> guaranteed 0 24H double-shift
    day_pool = ["陳紹群", "謝芳羽", "何峻哲", "李本彬", "李煒", "詹桂榮", "張立辰"]
    night_pool = ["黃煜程", "黃朝裕", "陳紹豐", "王顥鈞", "黃浩銓", "葉天誠", "陳盈忠"]

    roster: Dict[str, Dict[str, Tuple[Optional[str], Optional[str]]]] = {}
    for d in range(1, days_count + 1):
        date_str = f"{year_month}-{d:02d}"
        day_map: Dict[str, Tuple[Optional[str], Optional[str]]] = {}
        # Rotate pools every 4 days so max consecutive streak is 4 days (< 7)
        block = (d - 1) // 4
        for idx, cid in enumerate(REGULAR_CAR_IDS):
            d_drv = day_pool[(idx + block) % len(day_pool)]
            n_drv = night_pool[(idx + block) % len(night_pool)]
            day_map[cid] = (d_drv, n_drv)
        day_map["Car_U"] = (None, "洪志成") if d % 2 == 0 else ("吳忠信", None)
        roster[date_str] = day_map

    if days_count >= 1:
        first_date = f"{year_month}-01"
        if inject_collision:
            d0, n0 = roster[first_date]["Car_A"]
            _, n1 = roster[first_date]["Car_B"]
            roster[first_date]["Car_B"] = (d0, n1)
        if inject_double_shift:
            d0, _ = roster[first_date]["Car_A"]
            roster[first_date]["Car_A"] = (d0, d0)

    return roster


def _weekday_zh_short(date_str: str) -> str:
    y, m, d = map(int, date_str.split("-"))
    wd = calendar.weekday(y, m, d)
    return ["一", "二", "三", "四", "五", "六", "日"][wd]


def _weekday_en(date_str: str) -> str:
    y, m, d = map(int, date_str.split("-"))
    return calendar.day_name[calendar.weekday(y, m, d)]


def build_horizontal_roster_xlsx(
    year_month: str,
    roster_dict: Optional[Dict[str, Dict[str, Tuple[Optional[str], Optional[str]]]]] = None,
    plates: Optional[Dict[str, str]] = None,
    output_path: Optional[str] = None,
) -> bytes:
    """Build horizontal calendar matrix workbook (`車輛全月排班矩陣`)."""
    r_map = roster_dict if roster_dict is not None else (
        R5_2026_12_ROSTER if year_month == "2026-12" else build_synthetic_roster(year_month)
    )
    plate_map = plates or (PLATES_2026_12 if year_month == "2026-12" else PLATES_2026_11)
    dates = sorted(r_map.keys())

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "車輛全月排班矩陣"

    headers = ["車輛", "車牌", "班別"] + [
        f"{int(d[5:7]):02d}/{int(d[8:10]):02d} ({_weekday_zh_short(d)})"
        for d in dates
    ]
    ws.append(headers)

    for cid in CAR_IDS:
        cname = cid.replace("_", " ")
        plate = plate_map.get(cid, "")
        for s_idx, shift_zh in ((0, "日班"), (1, "夜班")):
            row = [cname, plate, shift_zh]
            for d in dates:
                drv = r_map[d][cid][s_idx]
                row.append(drv if drv is not None else "")
            ws.append(row)

    buf = io.BytesIO()
    wb.save(buf)
    data = buf.getvalue()
    if output_path:
        with open(output_path, "wb") as f:
            f.write(data)
    return data


def _roster_to_detail_records(
    year_month: str,
    roster_dict: Dict[str, Dict[str, Tuple[Optional[str], Optional[str]]]],
    plates: Dict[str, str],
) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    for d in sorted(roster_dict.keys()):
        wd_en = _weekday_en(d)
        for s_idx, (shift_en, shift_zh) in enumerate([("Day", "日班"), ("Night", "夜班")]):
            for cid in CAR_IDS:
                drv = roster_dict[d][cid][s_idx]
                cname = cid.replace("_", " ")
                if drv and drv not in ("無司機日", "無司機夜", "無班次"):
                    status = "執勤"
                    dtype = "UM" if drv in UM_DRIVERS else "聯倉"
                    plate = plates.get(cid, "")
                    drv_val = drv
                elif drv in ("無司機日", "無司機夜"):
                    status = "無班次"
                    dtype = "無"
                    plate = ""
                    drv_val = drv
                else:
                    status = "無班次"
                    dtype = "無"
                    plate = ""
                    drv_val = "無班次"
                records.append(
                    {
                        "year_month": year_month,
                        "date": d,
                        "weekday": wd_en,
                        "shift": shift_en,
                        "shift_zh": shift_zh,
                        "car_id": cid,
                        "car_name": cname,
                        "plate": plate,
                        "status": status,
                        "driver": drv_val,
                        "driver_type": dtype,
                        "confidence": 1.0,
                    }
                )
    return records


def build_vertical_roster_xlsx(
    year_month: str,
    roster_dict: Optional[Dict[str, Dict[str, Tuple[Optional[str], Optional[str]]]]] = None,
    plates: Optional[Dict[str, str]] = None,
    output_path: Optional[str] = None,
) -> bytes:
    """Build vertical detail roster workbook (`全月排班明細表`)."""
    r_map = roster_dict if roster_dict is not None else (
        R5_2026_12_ROSTER if year_month == "2026-12" else build_synthetic_roster(year_month)
    )
    plate_map = plates or (PLATES_2026_12 if year_month == "2026-12" else PLATES_2026_11)
    records = _roster_to_detail_records(year_month, r_map, plate_map)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "全月排班明細表"
    ws.append(["日期", "星期", "班別", "車輛代碼", "車輛名稱", "執勤車牌", "排班狀態", "執勤司機", "所屬單位"])
    for r in records:
        ws.append([
            r["date"],
            f"週{_weekday_zh_short(r['date'])}",
            r["shift_zh"],
            r["car_id"],
            r["car_name"],
            r["plate"],
            r["status"],
            r["driver"],
            r["driver_type"],
        ])

    buf = io.BytesIO()
    wb.save(buf)
    data = buf.getvalue()
    if output_path:
        with open(output_path, "wb") as f:
            f.write(data)
    return data


def build_vertical_roster_csv(
    year_month: str,
    roster_dict: Optional[Dict[str, Dict[str, Tuple[Optional[str], Optional[str]]]]] = None,
    plates: Optional[Dict[str, str]] = None,
    output_path: Optional[str] = None,
) -> bytes:
    """Build vertical detail roster CSV (matching driver_roster_202611.csv)."""
    r_map = roster_dict if roster_dict is not None else (
        R5_2026_12_ROSTER if year_month == "2026-12" else build_synthetic_roster(year_month)
    )
    plate_map = plates or (PLATES_2026_12 if year_month == "2026-12" else PLATES_2026_11)
    records = _roster_to_detail_records(year_month, r_map, plate_map)

    sio = io.StringIO()
    cols = ["date", "weekday", "shift", "shift_zh", "car_id", "car_name", "plate", "status", "driver", "driver_type", "confidence"]
    writer = csv.DictWriter(sio, fieldnames=cols, extrasaction="ignore")
    writer.writeheader()
    for r in records:
        writer.writerow(r)
    data = sio.getvalue().encode("utf-8-sig")
    if output_path:
        with open(output_path, "wb") as f:
            f.write(data)
    return data


class IsolatedLogisticsWorkspace:
    """Ephemeral staging workspace + free-port server.py process manager."""

    ALLOWED_BACKEND_EXTS = {".py", ".md", ".json"}

    def __init__(self, start_server: bool = True) -> None:
        self._start_server_flag = start_server
        self._tmpdir: Optional[tempfile.TemporaryDirectory] = None
        self.staging_dir: str = ""
        self.frontend_dir: str = ""
        self.db_path: str = ""
        self.port: Optional[int] = None
        self.api_port: Optional[int] = None
        self.base_url: str = ""
        self.api_url: str = ""
        self._proc: Optional[subprocess.Popen] = None
        self._web_proc: Optional[subprocess.Popen] = None

    def stage(self) -> "IsolatedLogisticsWorkspace":
        if self._tmpdir is not None:
            return self
        self._tmpdir = tempfile.TemporaryDirectory(prefix="logistics_e2e_")
        self.staging_dir = self._tmpdir.name

        for entry in os.scandir(BACKEND_DIR):
            if entry.is_file():
                _, ext = os.path.splitext(entry.name)
                if ext.lower() in self.ALLOWED_BACKEND_EXTS:
                    shutil.copy2(entry.path, os.path.join(self.staging_dir, entry.name))

        data_src = os.path.join(BACKEND_DIR, "data")
        data_dst = os.path.join(self.staging_dir, "data")
        if os.path.isdir(data_src):
            shutil.copytree(data_src, data_dst)
        else:
            os.makedirs(data_dst, exist_ok=True)

        self.frontend_dir = os.path.join(self.staging_dir, "frontend")
        if os.path.isdir(FRONTEND_DIR):
            shutil.copytree(
                FRONTEND_DIR,
                self.frontend_dir,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )

        solved_src = os.path.join(REPO_ROOT, "scratch", "solved_states.json")
        if os.path.isfile(solved_src):
            scratch_dst = os.path.join(self.staging_dir, "scratch")
            os.makedirs(scratch_dst, exist_ok=True)
            shutil.copy2(solved_src, os.path.join(scratch_dst, "solved_states.json"))

        self.db_path = os.path.join(data_dst, "logistics.db")
        return self

    def start_server(self, timeout_s: float = 15.0) -> str:
        if not self.staging_dir:
            self.stage()
        if self._proc is not None and self._proc.poll() is None:
            return self.base_url

        self.api_port = find_free_ipv4_port()
        self.port = find_free_ipv4_port()
        while self.port == self.api_port:
            self.port = find_free_ipv4_port()
        self.api_url = f"http://127.0.0.1:{self.api_port}"
        self.base_url = f"http://127.0.0.1:{self.port}"

        env_api = os.environ.copy()
        env_api["PORT"] = str(self.api_port)
        env_api["PYTHONIOENCODING"] = "utf-8"
        env_api["LOGISTICS_DB_PATH"] = self.db_path
        env_api["LOGISTICS_DATA_DIR"] = os.path.join(self.staging_dir, "data")
        env_api["LOGISTICS_EXPORT_DIR"] = os.path.join(self.staging_dir, "exports")
        env_api["ALLOWED_ORIGINS"] = f"http://127.0.0.1:{self.port},http://localhost:{self.port}"
        env_api.pop("SERVE_FRONTEND_DIR", None)

        self._proc = subprocess.Popen(
            [sys.executable, os.path.join(self.staging_dir, "server.py")],
            cwd=self.staging_dir,
            env=env_api,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        # Dual-process Web server: serves frontend/ and proxies /api/* to api_port (mirrors nginx.conf)
        web_script = (
            "import http.server, http.client, os, socketserver, sys\n"
            f"WEB_DIR = {self.frontend_dir!r}\n"
            f"EXPORT_DIR = {os.path.join(self.staging_dir, 'exports')!r}\n"
            f"API_PORT = {self.api_port}\n"
            f"WEB_PORT = {self.port}\n"
            "class ProxyHandler(http.server.SimpleHTTPRequestHandler):\n"
            "    def __init__(self, *a, **kw): super().__init__(*a, directory=WEB_DIR, **kw)\n"
            "    def log_message(self, *a): return\n"
            "    def _proxy(self):\n"
            "        ln = int(self.headers.get('Content-Length') or 0)\n"
            "        body = self.rfile.read(ln) if ln > 0 else None\n"
            "        hdrs = {k: v for k, v in self.headers.items() if k.lower() not in ('host', 'connection')}\n"
            "        conn = http.client.HTTPConnection('127.0.0.1', API_PORT, timeout=300)\n"
            "        conn.request(self.command, self.path, body=body, headers=hdrs)\n"
            "        resp = conn.getresponse()\n"
            "        raw = resp.read()\n"
            "        self.send_response(resp.status)\n"
            "        for k, v in resp.getheaders():\n"
            "            if k.lower() not in ('transfer-encoding', 'connection'):\n"
            "                self.send_header(k, v)\n"
            "        self.end_headers()\n"
            "        self.wfile.write(raw)\n"
            "        conn.close()\n"
            "    def do_GET(self):\n"
            "        clean_p = self.path.split('?')[0]\n"
            "        if clean_p.startswith('/api/'): return self._proxy()\n"
            "        if clean_p in ('/public/snapshot/db_data.js', '/public/snapshot/db_export.json'):\n"
            "            exp_f = os.path.join(EXPORT_DIR, os.path.basename(clean_p))\n"
            "            if os.path.isfile(exp_f):\n"
            "                with open(exp_f, 'rb') as f: raw = f.read()\n"
            "                ct = 'application/javascript; charset=utf-8' if clean_p.endswith('.js') else 'application/json; charset=utf-8'\n"
            "                self.send_response(200)\n"
            "                self.send_header('Content-Type', ct)\n"
            "                self.send_header('Content-Length', str(len(raw)))\n"
            "                self.end_headers()\n"
            "                self.wfile.write(raw)\n"
            "                return\n"
            "        return super().do_GET()\n"
            "    def do_POST(self): return self._proxy()\n"
            "    def do_PUT(self): return self._proxy()\n"
            "    def do_OPTIONS(self): return self._proxy()\n"
            "srv = http.server.ThreadingHTTPServer(('127.0.0.1', WEB_PORT), ProxyHandler)\n"
            "srv.serve_forever()\n"
        )
        self._web_proc = subprocess.Popen(
            [sys.executable, "-c", web_script],
            cwd=self.frontend_dir,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        deadline = time.monotonic() + timeout_s
        last_err: Optional[Exception] = None
        while time.monotonic() < deadline:
            for proc_name, proc in (("server.py", self._proc), ("web_proxy", self._web_proc)):
                rc = proc.poll()
                if rc is not None:
                    out, err = proc.communicate(timeout=2)
                    raise RuntimeError(
                        f"Staged {proc_name} exited prematurely (rc={rc}):\n"
                        f"STDOUT:\n{out.decode('utf-8', 'replace')}\n"
                        f"STDERR:\n{err.decode('utf-8', 'replace')}"
                    )
            try:
                st_api, _, _ = self.request_raw("GET", f"{self.api_url}/api/cars", timeout=1.5)
                st_web, _, _ = self.request_raw("GET", "/index.html", timeout=1.5)
                if st_api == 200 and st_web == 200:
                    return self.base_url
            except Exception as exc:
                last_err = exc
            time.sleep(0.15)

        self.stop_server()
        raise TimeoutError(f"Dual-process servers did not become ready within {timeout_s}s: {last_err}")

    def stop_server(self) -> None:
        for attr in ("_web_proc", "_proc"):
            proc = getattr(self, attr, None)
            if proc is None:
                continue
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3)
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except Exception:
                        pass
            setattr(self, attr, None)

    def cleanup(self) -> None:
        self.stop_server()
        if self._tmpdir is not None:
            try:
                self._tmpdir.cleanup()
            except Exception:
                shutil.rmtree(self.staging_dir, ignore_errors=True)
            self._tmpdir = None

    def __enter__(self) -> "IsolatedLogisticsWorkspace":
        self.stage()
        if self._start_server_flag:
            self.start_server()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.cleanup()

    # ------------------------------------------------------------------
    # HTTP helpers
    # ------------------------------------------------------------------
    def _build_url(self, path: str) -> str:
        if path.startswith("http://") or path.startswith("https://"):
            return path
        if not path.startswith("/"):
            path = "/" + path
        return f"{self.base_url}{path}"

    def request_raw(
        self,
        method: str,
        path: str,
        body: Optional[bytes] = None,
        headers: Optional[Dict[str, str]] = None,
        timeout: float = 15.0,
    ) -> Tuple[int, Dict[str, str], bytes]:
        url = self._build_url(path)
        req = urllib.request.Request(url, data=body, method=method.upper())
        for k, v in (headers or {}).items():
            req.add_header(k, v)
        try:
            with _NO_PROXY_OPENER.open(req, timeout=timeout) as resp:
                return resp.status, {k.lower(): v for k, v in resp.headers.items()}, resp.read()
        except urllib.error.HTTPError as err:
            try:
                raw = err.read() if err.fp is not None else b""
                hdrs = {k.lower(): v for k, v in err.headers.items()} if err.headers else {}
                return err.code, hdrs, raw
            finally:
                err.close()

    def request_json(
        self,
        method: str,
        path: str,
        payload: Any = None,
        headers: Optional[Dict[str, str]] = None,
        timeout: float = 15.0,
    ) -> Tuple[int, Dict[str, str], Any]:
        hdrs = dict(headers or {})
        body: Optional[bytes] = None
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json; charset=utf-8")
        status, resp_hdrs, raw = self.request_raw(method, path, body=body, headers=hdrs, timeout=timeout)
        if not raw:
            return status, resp_hdrs, None
        try:
            return status, resp_hdrs, json.loads(raw.decode("utf-8"))
        except Exception:
            return status, resp_hdrs, raw.decode("utf-8", errors="replace")

    def options_request(self, path: str, headers: Optional[Dict[str, str]] = None) -> Tuple[int, Dict[str, str], bytes]:
        return self.request_raw("OPTIONS", path, headers=headers)

    def multipart_upload(
        self,
        path: str,
        field_name: str,
        filename: str,
        file_bytes: bytes,
        extra_fields: Optional[Dict[str, str]] = None,
        timeout: float = 20.0,
    ) -> Tuple[int, Dict[str, str], Any]:
        boundary = "----LogisticsE2EBoundary7MA4YWxkTrZu0gW"
        parts: List[bytes] = []
        for k, v in (extra_fields or {}).items():
            parts.append(
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{k}"\r\n\r\n'
                f"{v}\r\n".encode("utf-8")
            )
        parts.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n".encode("utf-8")
            + file_bytes
            + b"\r\n"
        )
        parts.append(f"--{boundary}--\r\n".encode("utf-8"))
        body = b"".join(parts)
        hdrs = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
        status, resp_hdrs, raw = self.request_raw("POST", path, body=body, headers=hdrs, timeout=timeout)
        try:
            return status, resp_hdrs, json.loads(raw.decode("utf-8"))
        except Exception:
            return status, resp_hdrs, raw.decode("utf-8", errors="replace")

    # ------------------------------------------------------------------
    # SQLite & CLI / Module helpers (strictly scoped to staging_dir)
    # ------------------------------------------------------------------
    @contextlib.contextmanager
    def connect_db(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def query_db(self, sql: str, params: Iterable[Any] = ()) -> List[Dict[str, Any]]:
        with self.connect_db() as conn:
            rows = conn.execute(sql, tuple(params)).fetchall()
            return [dict(r) for r in rows]

    def execute_db(self, sql: str, params: Iterable[Any] = ()) -> None:
        with self.connect_db() as conn:
            conn.execute(sql, tuple(params))
            conn.commit()

    def clone_db_copy(self, name: str) -> str:
        dst = os.path.join(self.staging_dir, name)
        shutil.copy2(self.db_path, dst)
        return dst

    def run_validator_cli(
        self,
        table: str = "schedules_plan3",
        month: Optional[str] = None,
        strict: bool = False,
        db_override: Optional[str] = None,
    ) -> Tuple[int, str, str, Optional[Dict[str, Any]]]:
        json_out = os.path.join(self.staging_dir, f"_val_{table}_{month or 'default'}.json")
        html_out = os.path.join(self.staging_dir, f"_val_{table}_{month or 'default'}.html")
        cmd = [
            sys.executable,
            os.path.join(self.staging_dir, "validator.py"),
            "--db",
            db_override or self.db_path,
            "--table",
            table,
            "--json",
            json_out,
            "--html",
            html_out,
        ]
        if month is not None:
            cmd.extend(["--month", month])
        if strict:
            cmd.append("--strict")
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        proc = subprocess.run(
            cmd,
            cwd=self.staging_dir,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        rep = None
        if os.path.isfile(json_out):
            with open(json_out, "r", encoding="utf-8") as f:
                rep = json.load(f)
        return proc.returncode, proc.stdout, proc.stderr, rep

    def run_staged_script(self, script_name: str, args: Optional[List[str]] = None, timeout: float = 30.0) -> subprocess.CompletedProcess:
        cmd = [sys.executable, os.path.join(self.staging_dir, script_name)] + (args or [])
        env = os.environ.copy()
        env["PYTHONIOENCODING"] = "utf-8"
        return subprocess.run(
            cmd,
            cwd=self.staging_dir,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )

    @contextlib.contextmanager
    def in_staging_env(self):
        prev_cwd = os.getcwd()
        prev_path = list(sys.path)
        os.chdir(self.staging_dir)
        if self.staging_dir not in sys.path:
            sys.path.insert(0, self.staging_dir)
        try:
            yield
        finally:
            os.chdir(prev_cwd)
            sys.path[:] = prev_path

    def import_staged_module(self, module_name: str):
        """Import a module strictly from staging_dir without polluting REPO_ROOT."""
        mod_file = os.path.join(self.staging_dir, f"{module_name}.py")
        if not os.path.isfile(mod_file):
            raise ImportError(f"Staged module not found: {mod_file}")
        with self.in_staging_env():
            if module_name in sys.modules:
                existing = sys.modules[module_name]
                existing_file = os.path.abspath(getattr(existing, "__file__", "") or "")
                if not existing_file.startswith(os.path.abspath(self.staging_dir)):
                    del sys.modules[module_name]
            mod = importlib.import_module(module_name)
            return importlib.reload(mod)


# ----------------------------------------------------------------------
# Playwright Browser Helpers
# ----------------------------------------------------------------------
class PlaywrightPageBundle:
    def __init__(self, context, page, console_errors: List[str], page_errors: List[str], dialogs: List[str]) -> None:
        self.context = context
        self.page = page
        self.console_errors = console_errors
        self.page_errors = page_errors
        self.dialogs = dialogs

    def close(self) -> None:
        try:
            self.context.close()
        except Exception:
            pass


def open_authenticated_page(
    browser,
    url: str,
    authenticate: bool = True,
    abort_api: bool = False,
    timeout_ms: int = 15000,
) -> PlaywrightPageBundle:
    context = browser.new_context(viewport={"width": 1440, "height": 900})
    page = context.new_page()
    console_errors: List[str] = []
    page_errors: List[str] = []
    dialogs: List[str] = []

    page.on("pageerror", lambda err: page_errors.append(str(err)))
    page.on(
        "console",
        lambda msg: console_errors.append(msg.text)
        if msg.type == "error" and (not abort_api or "net::ERR_FAILED" not in msg.text)
        else None,
    )
    page.on("dialog", lambda dlg: (dialogs.append(dlg.message), dlg.accept()))

    if abort_api:
        page.route("**/api/**", lambda route: route.abort())

    page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)

    if authenticate:
        login_loc = page.locator("#loginPage")
        if login_loc.count() > 0 and login_loc.is_visible():
            page.fill("#loginUsername", "adm")
            page.fill("#loginPassword", "adm")
            page.click("#btnLoginSubmit")
            login_loc.wait_for(state="hidden", timeout=timeout_ms)

    badge = page.locator("#dbStatusBadge")
    if badge.count() > 0:
        page.wait_for_function(
            """() => {
                const el = document.querySelector('#dbStatusBadge');
                return el && el.textContent && !el.textContent.includes('連線中');
            }""",
            timeout=timeout_ms,
        )

    return PlaywrightPageBundle(context, page, console_errors, page_errors, dialogs)
