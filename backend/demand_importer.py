#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
多月份需求矩陣匯入器 (Demand Importer)
支援雙格式自動偵測與無損換算：
1. format1_7x7：既有 7x7 對稱總表（含 嘉晶篤行 / 嘉晶創新）
2. format2_6x6：單向委工 6x6 原表（自動合併 8C+8D -> FAB8CD、雙向加總 X_ij + X_ji 換算往返批數、支援可編輯嘉晶外廠配額與 lot size 紀錄）
"""

import io
import json
import math
import os
import re
import sqlite3
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

import openpyxl

STANDARD_FABS: List[str] = [
    'FAB8AB',
    'FAB8CD',
    'FAB8E',
    'FAB8F',
    'FAB8S',
    '嘉晶篤行',
    '嘉晶創新',
]

INNER_STD_FABS: List[str] = ['FAB8AB', 'FAB8CD', 'FAB8E', 'FAB8F', 'FAB8S']
INNER_6X6_FABS: List[str] = ['8AB', '8C', '8D', '8E', '8F', '8S']
OUTER_FABS: List[str] = ['嘉晶篤行', '嘉晶創新']
DEFAULT_OUTER_QUOTAS: Dict[str, int] = {'嘉晶篤行': 96, '嘉晶創新': 48}

INNER_6TO5_ALIAS: Dict[str, str] = {
    '8AB': 'FAB8AB',
    '8C': 'FAB8CD',
    '8D': 'FAB8CD',
    '8E': 'FAB8E',
    '8F': 'FAB8F',
    '8S': 'FAB8S',
}

FAB_ALIAS: Dict[str, str] = {
    '8AB': 'FAB8AB',
    'FAB8AB': 'FAB8AB',
    '8AB廠': 'FAB8AB',
    'FAB8AB廠': 'FAB8AB',
    '8CD': 'FAB8CD',
    'FAB8CD': 'FAB8CD',
    '8CD廠': 'FAB8CD',
    'FAB8CD廠': 'FAB8CD',
    '8E': 'FAB8E',
    'FAB8E': 'FAB8E',
    '8E廠': 'FAB8E',
    'FAB8E廠': 'FAB8E',
    '8F': 'FAB8F',
    'FAB8F': 'FAB8F',
    '8F廠': 'FAB8F',
    'FAB8F廠': 'FAB8F',
    '8S': 'FAB8S',
    'FAB8S': 'FAB8S',
    '8S廠': 'FAB8S',
    'FAB8S廠': 'FAB8S',
    '嘉晶(篤行)': '嘉晶篤行',
    '嘉晶（篤行）': '嘉晶篤行',
    '嘉晶篤行': '嘉晶篤行',
    '篤行': '嘉晶篤行',
    '嘉晶(創新)': '嘉晶創新',
    '嘉晶（創新）': '嘉晶創新',
    '嘉晶創新': '嘉晶創新',
    '創新': '嘉晶創新',
}

RAW_6X6_ALIAS: Dict[str, str] = {
    '8AB': '8AB',
    'FAB8AB': '8AB',
    '8AB廠': '8AB',
    'FAB8AB廠': '8AB',
    '8C': '8C',
    'FAB8C': '8C',
    '8C廠': '8C',
    'FAB8C廠': '8C',
    '8D': '8D',
    'FAB8D': '8D',
    '8D廠': '8D',
    'FAB8D廠': '8D',
    '8E': '8E',
    'FAB8E': '8E',
    '8E廠': '8E',
    'FAB8E廠': '8E',
    '8F': '8F',
    'FAB8F': '8F',
    '8F廠': '8F',
    'FAB8F廠': '8F',
    '8S': '8S',
    'FAB8S': '8S',
    '8S廠': '8S',
    'FAB8S廠': '8S',
}


def _clean_token(name: Any) -> str:
    if name is None:
        return ''
    s = str(name).strip()
    s = re.sub(r'\s+', '', s)
    s = s.replace('(', '（').replace(')', '）')
    return s


def norm_fab(name: Any) -> str:
    """正規化為標準 7 廠代碼（格式 1 與通用走廊鍵）。"""
    if not name:
        return ''
    s = str(name).strip()
    compact = re.sub(r'\s+', '', s)
    upper = compact.upper()
    for candidate in (compact, upper, _clean_token(s), _clean_token(s).upper()):
        if candidate in FAB_ALIAS:
            return FAB_ALIAS[candidate]
    if '篤行' in compact:
        return '嘉晶篤行'
    if '創新' in compact:
        return '嘉晶創新'
    if '8AB' in upper:
        return 'FAB8AB'
    if '8CD' in upper:
        return 'FAB8CD'
    if '8E' in upper:
        return 'FAB8E'
    if '8F' in upper:
        return 'FAB8F'
    if '8S' in upper:
        return 'FAB8S'
    return s


def norm_raw_6x6_fab(name: Any) -> str:
    """正規化為格式 2 之 6x6 原始廠代碼 ('8AB','8C','8D','8E','8F','8S')。"""
    if not name:
        return ''
    s = str(name).strip()
    compact = re.sub(r'\s+', '', s).upper()
    if compact in RAW_6X6_ALIAS:
        return RAW_6X6_ALIAS[compact]
    if '8AB' in compact:
        return '8AB'
    if '8CD' not in compact:
        if '8C' in compact:
            return '8C'
        if '8D' in compact:
            return '8D'
    if '8E' in compact:
        return '8E'
    if '8F' in compact:
        return '8F'
    if '8S' in compact:
        return '8S'
    return ''


def _parse_nonneg_int(val: Any, context: str = 'cell') -> int:
    if val is None or (isinstance(val, str) and val.strip() == ''):
        return 0
    if isinstance(val, bool):
        raise ValueError(f"{context}: 數值欄位不可為布林值 ({val!r})")
    if isinstance(val, int):
        num = val
    elif isinstance(val, float):
        if math.isnan(val) or math.isinf(val) or not val.is_integer():
            raise ValueError(f"{context}: 批數必須為整數 ({val!r})")
        num = int(val)
    elif isinstance(val, str):
        txt = val.strip().replace(',', '')
        if not re.fullmatch(r'[+-]?\d+(?:\.0+)?', txt):
            raise ValueError(f"{context}: 需求矩陣包含非數字欄位 ({val!r})")
        num = int(float(txt))
    else:
        raise ValueError(f"{context}: 不支援的數值型別 ({val!r})")

    if num < 0:
        raise ValueError(f"{context}: 需求批數不可為負數 ({num})")
    return num


def _build_workbook_from_source(file_source: Union[str, os.PathLike, bytes, bytearray, io.IOBase]):
    if isinstance(file_source, (bytes, bytearray)):
        stream = io.BytesIO(file_source)
        return openpyxl.load_workbook(stream, data_only=True)
    if isinstance(file_source, (str, os.PathLike)):
        return openpyxl.load_workbook(str(file_source), data_only=True)
    if hasattr(file_source, 'read'):
        raw = file_source.read()
        if isinstance(raw, (bytes, bytearray)):
            return openpyxl.load_workbook(io.BytesIO(raw), data_only=True)
    raise ValueError("無法讀取 Excel 檔案來源")


def symmetrize_format2_6x6(
    matrix_6x6: Dict[str, Dict[str, Any]],
    outer_quotas: Optional[Dict[str, Any]] = None,
) -> Dict[Tuple[str, str], int]:
    """
    格式 2（6×6 單向委工）換算標準 24H 雙向走廊：
    - 8C 與 8D 合併為 FAB8CD
    - 對所有內廠對 {u, v}，計算 bidir = X_uv + X_vu，寫入雙向 (u,v) 與 (v,u)
    - 嘉晶外廠配額以雙向對等寫入 (FAB8E, outer) 與 (outer, FAB8E)
    """
    outer_src = outer_quotas if outer_quotas is not None else DEFAULT_OUTER_QUOTAS
    merged: Dict[Tuple[str, str], int] = {}

    for f_raw_key, row in (matrix_6x6 or {}).items():
        f_6 = norm_raw_6x6_fab(f_raw_key) or str(f_raw_key).strip().upper()
        f_std = INNER_6TO5_ALIAS.get(f_6, norm_fab(f_raw_key))
        if not isinstance(row, dict):
            raise ValueError(f"格式 2 矩陣列結構錯誤: {f_raw_key!r}")
        for t_raw_key, raw_val in row.items():
            t_6 = norm_raw_6x6_fab(t_raw_key) or str(t_raw_key).strip().upper()
            t_std = INNER_6TO5_ALIAS.get(t_6, norm_fab(t_raw_key))
            val = _parse_nonneg_int(raw_val, f"{f_raw_key}->{t_raw_key}")
            if f_6 and t_6 and f_6 == t_6 and val != 0:
                raise ValueError(f"對角線不可有自我運輸需求: {f_6}->{t_6} = {val}")
            if f_std == t_std:
                continue
            merged[(f_std, t_std)] = merged.get((f_std, t_std), 0) + val

    corridors: Dict[Tuple[str, str], int] = {}
    for i, u in enumerate(INNER_STD_FABS):
        for v in INNER_STD_FABS[i + 1:]:
            bidir = merged.get((u, v), 0) + merged.get((v, u), 0)
            if bidir > 0:
                corridors[(u, v)] = bidir
                corridors[(v, u)] = bidir

    for outer_fab in OUTER_FABS:
        q = _parse_nonneg_int(outer_src.get(outer_fab, 0), f"外廠配額 {outer_fab}")
        if q > 0:
            corridors[('FAB8E', outer_fab)] = q
            corridors[(outer_fab, 'FAB8E')] = q

    return corridors


def _build_grid_data(matrix: Dict[Tuple[str, str], int]) -> List[Dict[str, Any]]:
    grid_data: List[Dict[str, Any]] = []
    for f in STANDARD_FABS:
        row_obj: Dict[str, Any] = {'from_fab': f, 'sum': 0}
        for t in STANDARD_FABS:
            val = int(matrix.get((f, t), 0))
            row_obj[t] = val
            row_obj['sum'] += val
        grid_data.append(row_obj)
    return grid_data


def _package_parsed_result(
    input_format: str,
    lot_size: int,
    raw_matrix: Dict[str, Any],
    outer_quotas: Dict[str, int],
    matrix: Dict[Tuple[str, str], int],
    total_raw_lots: int,
) -> Dict[str, Any]:
    total_24h = sum(matrix.values())
    if total_24h <= 0:
        raise ValueError("總運輸需求不可為 0")

    return {
        'input_format': input_format,
        'lot_size': lot_size,
        'raw_matrix': raw_matrix,
        'outer_quotas': outer_quotas,
        'total_raw_lots': total_raw_lots,
        'total_24h_batches': total_24h,
        'total_demand_24h': total_24h,
        'active_corridors_count': sum(1 for v in matrix.values() if v > 0),
        'matrix': matrix,
        'grid_data': _build_grid_data(matrix),
    }


def parse_demand_excel(
    file_source: Union[str, os.PathLike, bytes, bytearray, io.IOBase],
) -> Dict[str, Any]:
    """
    自動偵測格式 1 (7x7 對稱) 或格式 2 (6x6 單向委工 + 嘉晶外廠配額) Excel 檔案並解析。
    驗證：負數、非數字字串、對角線非零、總和為 0 均直接拋出 ValueError。
    """
    wb = _build_workbook_from_source(file_source)
    ws = wb.active

    max_row = ws.max_row or 0
    max_col = ws.max_column or 0

    # 1. 掃描 lot size 與矩陣標頭列
    lot_size = 22
    header_row_idx: Optional[int] = None
    col_headers: Dict[int, str] = {}

    for r in range(1, min(15, max_row + 1)):
        row_vals = [ws.cell(r, c).value for c in range(1, max_col + 1)]
        for idx, cell_v in enumerate(row_vals):
            if cell_v is None:
                continue
            s = str(cell_v).strip().lower()
            if s in ('lot size', 'lot_size', 'lotsize'):
                for nc in range(idx + 1, len(row_vals)):
                    cand = row_vals[nc]
                    if cand is not None and str(cand).strip() != '':
                        lot_size = _parse_nonneg_int(cand, 'lot_size')
                        if lot_size <= 0:
                            raise ValueError(f"lot_size 必須大於 0 ({lot_size})")
                        break

        matched_cols: Dict[int, str] = {}
        for c_idx, cell_v in enumerate(row_vals, start=1):
            if cell_v is None:
                continue
            token = str(cell_v).strip()
            if token.lower() in ('from', 'to', 'sum', 'from \\ to', 'from\\to', 'total'):
                continue
            if norm_raw_6x6_fab(token) or norm_fab(token) in STANDARD_FABS:
                matched_cols[c_idx] = token
        if len(matched_cols) >= 5:
            header_row_idx = r
            col_headers = matched_cols
            break

    if header_row_idx is None:
        raise ValueError("無法在 Excel 中定位需求矩陣標題列")

    # 2. 自動判斷 format2_6x6 vs format1_7x7
    has_8c_8d = any(norm_raw_6x6_fab(tok) in ('8C', '8D') for tok in col_headers.values())
    has_outer_in_cols = any(norm_fab(tok) in OUTER_FABS for tok in col_headers.values())
    has_8cd_in_cols = any(norm_fab(tok) == 'FAB8CD' for tok in col_headers.values())

    # 也檢查列標籤是否出現 8C / 8D 或「外廠配額」
    has_outer_quota_block = False
    for r in range(header_row_idx + 1, max_row + 1):
        row_strs = [str(ws.cell(r, c).value or '').strip() for c in range(1, min(6, max_col + 1))]
        for rs in row_strs:
            if '外廠配額' in rs or '外廠' in rs and '配額' in rs:
                has_outer_quota_block = True
            if norm_raw_6x6_fab(rs) in ('8C', '8D'):
                has_8c_8d = True

    is_format2 = has_8c_8d or (has_outer_quota_block and not has_8cd_in_cols and not has_outer_in_cols)

    if is_format2:
        col_map_6: Dict[int, str] = {}
        for c_idx, tok in col_headers.items():
            f6 = norm_raw_6x6_fab(tok)
            if f6:
                col_map_6[c_idx] = f6
        if not col_map_6:
            raise ValueError("格式 2 (6x6) 找不到有效的內廠欄位標頭")

        matrix_6x6: Dict[str, Dict[str, int]] = {
            f: {t: 0 for t in INNER_6X6_FABS} for f in INNER_6X6_FABS
        }
        outer_quotas: Dict[str, int] = dict(DEFAULT_OUTER_QUOTAS)
        outer_found: Dict[str, bool] = {'嘉晶篤行': False, '嘉晶創新': False}

        for r in range(header_row_idx + 1, max_row + 1):
            # 找出本列廠區標籤（欄 1 或欄 2）
            row_label_raw = None
            for label_col in (2, 1):
                cand = ws.cell(r, label_col).value
                if cand is not None and str(cand).strip() != '':
                    cand_s = str(cand).strip()
                    if cand_s.lower() in ('from', 'sum', 'total'):
                        continue
                    row_label_raw = cand_s
                    break
            if not row_label_raw:
                continue

            f6 = norm_raw_6x6_fab(row_label_raw)
            if f6:
                for c_idx, t6 in col_map_6.items():
                    cell_val = ws.cell(r, c_idx).value
                    val = _parse_nonneg_int(cell_val, f"{f6}->{t6}")
                    if f6 == t6 and val != 0:
                        raise ValueError(f"對角線不可有自我運輸需求: {f6}->{t6} = {val}")
                    matrix_6x6[f6][t6] = val
                continue

            f_std = norm_fab(row_label_raw)
            if f_std in OUTER_FABS:
                # 讀取該列第一個數值儲存格作為單向配額
                for c_idx in range(3, max_col + 1):
                    cand = ws.cell(r, c_idx).value
                    if cand is not None and str(cand).strip() != '':
                        outer_quotas[f_std] = _parse_nonneg_int(cand, f"外廠配額 {f_std}")
                        outer_found[f_std] = True
                        break

        total_inner_raw = sum(
            matrix_6x6[u][v] for u in INNER_6X6_FABS for v in INNER_6X6_FABS
        )
        total_raw_lots = total_inner_raw
        corridors = symmetrize_format2_6x6(matrix_6x6, outer_quotas)
        raw_matrix_obj = {'fabs': list(INNER_6X6_FABS), 'matrix': matrix_6x6}
        return _package_parsed_result(
            input_format='format2_6x6',
            lot_size=lot_size,
            raw_matrix=raw_matrix_obj,
            outer_quotas=outer_quotas,
            matrix=corridors,
            total_raw_lots=total_raw_lots,
        )

    # 格式 1 (7x7 對稱矩陣)
    col_map_7: Dict[int, str] = {}
    for c_idx, tok in col_headers.items():
        f_std = norm_fab(tok)
        if f_std in STANDARD_FABS:
            col_map_7[c_idx] = f_std

    if not col_map_7:
        raise ValueError("格式 1 (7x7) 找不到有效的廠區欄位標頭")

    raw_7x7: Dict[str, Dict[str, int]] = {
        f: {t: 0 for t in STANDARD_FABS} for f in STANDARD_FABS
    }
    matrix_7x7: Dict[Tuple[str, str], int] = {}

    for r in range(header_row_idx + 1, max_row + 1):
        row_label_raw = None
        for label_col in (2, 1):
            cand = ws.cell(r, label_col).value
            if cand is not None and str(cand).strip() != '':
                cand_s = str(cand).strip()
                if cand_s.lower() in ('from', 'sum', 'total'):
                    continue
                row_label_raw = cand_s
                break
        if not row_label_raw:
            continue

        f_std = norm_fab(row_label_raw)
        if f_std not in STANDARD_FABS:
            continue

        for c_idx, t_std in col_map_7.items():
            val = _parse_nonneg_int(ws.cell(r, c_idx).value, f"{f_std}->{t_std}")
            if f_std == t_std and val != 0:
                raise ValueError(f"對角線不可有自我運輸需求: {f_std}->{t_std} = {val}")
            raw_7x7[f_std][t_std] = val
            if f_std != t_std and val > 0:
                matrix_7x7[(f_std, t_std)] = val

    outer_quotas_f1 = {
        '嘉晶篤行': matrix_7x7.get(('FAB8E', '嘉晶篤行'), matrix_7x7.get(('嘉晶篤行', 'FAB8E'), 0)),
        '嘉晶創新': matrix_7x7.get(('FAB8E', '嘉晶創新'), matrix_7x7.get(('嘉晶創新', 'FAB8E'), 0)),
    }
    total_24h = sum(matrix_7x7.values())
    raw_matrix_obj = {'fabs': list(STANDARD_FABS), 'matrix': raw_7x7}
    return _package_parsed_result(
        input_format='format1_7x7',
        lot_size=lot_size,
        raw_matrix=raw_matrix_obj,
        outer_quotas=outer_quotas_f1,
        matrix=matrix_7x7,
        total_raw_lots=total_24h,
    )


def parse_demand_payload(payload: Dict[str, Any]) -> Dict[str, Any]:
    """解析線上編輯 PUT / JSON POST 傳入之需求酬載，並回傳標準化結構。"""
    if not isinstance(payload, dict):
        raise ValueError("需求酬載必須為 JSON 物件")

    lot_size = _parse_nonneg_int(payload.get('lot_size', 22), 'lot_size')
    if lot_size <= 0:
        raise ValueError(f"lot_size 必須大於 0 ({lot_size})")

    raw_input = payload.get('raw_matrix')
    if isinstance(raw_input, dict) and 'matrix' in raw_input and isinstance(raw_input['matrix'], dict):
        mat_dict = raw_input['matrix']
        fabs_hint = raw_input.get('fabs', [])
    elif isinstance(raw_input, dict):
        mat_dict = raw_input
        fabs_hint = list(mat_dict.keys())
    else:
        raise ValueError("缺少有效的 raw_matrix 資料")

    in_fmt = payload.get('input_format')
    if not in_fmt:
        has_6x6_key = any(norm_raw_6x6_fab(k) in ('8C', '8D') for k in list(mat_dict.keys()) + list(fabs_hint))
        in_fmt = 'format2_6x6' if has_6x6_key else 'format1_7x7'

    if in_fmt == 'format2_6x6':
        matrix_6x6: Dict[str, Dict[str, int]] = {
            f: {t: 0 for t in INNER_6X6_FABS} for f in INNER_6X6_FABS
        }
        for fk, row in mat_dict.items():
            f6 = norm_raw_6x6_fab(fk)
            if not f6:
                raise ValueError(f"格式 2 存在無效列廠別: {fk!r}")
            if not isinstance(row, dict):
                raise ValueError(f"格式 2 矩陣列必須為 dict: {fk!r}")
            for tk, rv in row.items():
                t6 = norm_raw_6x6_fab(tk)
                if not t6:
                    raise ValueError(f"格式 2 存在無效欄廠別: {tk!r}")
                val = _parse_nonneg_int(rv, f"{f6}->{t6}")
                if f6 == t6 and val != 0:
                    raise ValueError(f"對角線不可有自我運輸需求: {f6}->{t6} = {val}")
                matrix_6x6[f6][t6] = val

        outer_raw = payload.get('outer_quotas')
        if outer_raw is None:
            outer_raw = DEFAULT_OUTER_QUOTAS
        outer_quotas = {
            '嘉晶篤行': _parse_nonneg_int(outer_raw.get('嘉晶篤行', 0), '外廠配額 嘉晶篤行'),
            '嘉晶創新': _parse_nonneg_int(outer_raw.get('嘉晶創新', 0), '外廠配額 嘉晶創新'),
        }
        corridors = symmetrize_format2_6x6(matrix_6x6, outer_quotas)
        total_raw_lots = sum(matrix_6x6[u][v] for u in INNER_6X6_FABS for v in INNER_6X6_FABS)
        return _package_parsed_result(
            input_format='format2_6x6',
            lot_size=lot_size,
            raw_matrix={'fabs': list(INNER_6X6_FABS), 'matrix': matrix_6x6},
            outer_quotas=outer_quotas,
            matrix=corridors,
            total_raw_lots=total_raw_lots,
        )

    if in_fmt == 'format1_7x7':
        raw_7x7: Dict[str, Dict[str, int]] = {
            f: {t: 0 for t in STANDARD_FABS} for f in STANDARD_FABS
        }
        corridors_7: Dict[Tuple[str, str], int] = {}
        for fk, row in mat_dict.items():
            fs = norm_fab(fk)
            if fs not in STANDARD_FABS:
                raise ValueError(f"格式 1 存在無效列廠別: {fk!r}")
            if not isinstance(row, dict):
                raise ValueError(f"格式 1 矩陣列必須為 dict: {fk!r}")
            for tk, rv in row.items():
                ts = norm_fab(tk)
                if ts not in STANDARD_FABS:
                    raise ValueError(f"格式 1 存在無效欄廠別: {tk!r}")
                val = _parse_nonneg_int(rv, f"{fs}->{ts}")
                if fs == ts and val != 0:
                    raise ValueError(f"對角線不可有自我運輸需求: {fs}->{ts} = {val}")
                raw_7x7[fs][ts] = val
                if fs != ts and val > 0:
                    corridors_7[(fs, ts)] = val

        outer_raw = payload.get('outer_quotas')
        if outer_raw is not None:
            for ok, ov in outer_raw.items():
                os_fab = norm_fab(ok)
                if os_fab in OUTER_FABS:
                    q = _parse_nonneg_int(ov, f"外廠配額 {os_fab}")
                    raw_7x7['FAB8E'][os_fab] = q
                    raw_7x7[os_fab]['FAB8E'] = q
                    if q > 0:
                        corridors_7[('FAB8E', os_fab)] = q
                        corridors_7[(os_fab, 'FAB8E')] = q
                    else:
                        corridors_7.pop(('FAB8E', os_fab), None)
                        corridors_7.pop((os_fab, 'FAB8E'), None)

        outer_quotas_f1 = {
            '嘉晶篤行': corridors_7.get(('FAB8E', '嘉晶篤行'), corridors_7.get(('嘉晶篤行', 'FAB8E'), 0)),
            '嘉晶創新': corridors_7.get(('FAB8E', '嘉晶創新'), corridors_7.get(('嘉晶創新', 'FAB8E'), 0)),
        }
        total_24h = sum(corridors_7.values())
        return _package_parsed_result(
            input_format='format1_7x7',
            lot_size=lot_size,
            raw_matrix={'fabs': list(STANDARD_FABS), 'matrix': raw_7x7},
            outer_quotas=outer_quotas_f1,
            matrix=corridors_7,
            total_raw_lots=total_24h,
        )

    raise ValueError(f"不支援的需求格式: {in_fmt!r}")


def import_demand_to_db(
    parsed_or_matrix: Dict[str, Any],
    db_path: str = 'logistics.db',
    year_month: str = '2026-11',
    source_file: Optional[str] = None,
    dry_run: bool = False,
) -> Dict[str, Any]:
    """
    將解析後之需求矩陣寫入指定月份 (year_month) 的 demand_matrix 與 demand_raw_inputs。
    - 嚴格不異動靜態主檔 fabs。
    - 採用 BEGIN IMMEDIATE 單一交易原子寫入。
    - dry_run=True 時僅回傳差額預檢結果，不寫入資料庫。
    """
    if 'matrix' in parsed_or_matrix and isinstance(parsed_or_matrix['matrix'], dict):
        parsed = parsed_or_matrix
        corridors = parsed['matrix']
        input_format = parsed.get('input_format', 'format1_7x7')
        lot_size = int(parsed.get('lot_size', 22))
        raw_matrix = parsed.get('raw_matrix')
        outer_quotas = parsed.get('outer_quotas', dict(DEFAULT_OUTER_QUOTAS))
        total_raw_lots = int(parsed.get('total_raw_lots', sum(corridors.values())))
    else:
        # 舊版呼叫相容：直接傳入 {(from_fab, to_fab): int}
        corridors = {
            (norm_fab(k[0]), norm_fab(k[1])): _parse_nonneg_int(v, f"{k[0]}->{k[1]}")
            for k, v in parsed_or_matrix.items()
            if norm_fab(k[0]) != norm_fab(k[1]) and _parse_nonneg_int(v) > 0
        }
        if sum(corridors.values()) <= 0:
            raise ValueError("總運輸需求不可為 0")
        input_format = 'format1_7x7'
        lot_size = 22
        raw_matrix = {
            'fabs': list(STANDARD_FABS),
            'matrix': {
                f: {t: corridors.get((f, t), 0) for t in STANDARD_FABS}
                for f in STANDARD_FABS
            },
        }
        outer_quotas = {
            '嘉晶篤行': corridors.get(('FAB8E', '嘉晶篤行'), 0),
            '嘉晶創新': corridors.get(('FAB8E', '嘉晶創新'), 0),
        }
        total_raw_lots = sum(corridors.values())

    sorted_pairs = sorted(
        [(pair, int(batches)) for pair, batches in corridors.items() if int(batches) > 0],
        key=lambda x: (-x[1], x[0][0], x[0][1]),
    )
    total_24h_batches = sum(b for _, b in sorted_pairs)

    conn = sqlite3.connect(db_path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        # 取得既有月份需求作為 Diff 預檢
        has_ym_col = any(
            r[1] == 'year_month' for r in conn.execute("PRAGMA table_info(demand_matrix)")
        )
        if has_ym_col:
            old_rows = conn.execute(
                "SELECT from_fab, to_fab, demand_batches FROM demand_matrix WHERE year_month = ?",
                (year_month,),
            ).fetchall()
        else:
            old_rows = conn.execute(
                "SELECT from_fab, to_fab, demand_batches FROM demand_matrix"
            ).fetchall()

        old_map = {(r['from_fab'], r['to_fab']): int(r['demand_batches']) for r in old_rows}
        old_total = sum(old_map.values())
        new_map = dict(sorted_pairs)

        all_keys = sorted(set(old_map.keys()) | set(new_map.keys()))
        diff_items = []
        for k in all_keys:
            ov = old_map.get(k, 0)
            nv = new_map.get(k, 0)
            if ov != nv:
                diff_items.append({
                    'from_fab': k[0],
                    'to_fab': k[1],
                    'old_batches': ov,
                    'new_batches': nv,
                    'delta': nv - ov,
                })

        diff_summary = {
            'old_total_24h_batches': old_total,
            'new_total_24h_batches': total_24h_batches,
            'delta_batches': total_24h_batches - old_total,
            'changed_corridors': diff_items,
        }

        if not dry_run:
            conn.execute("BEGIN IMMEDIATE")
            try:
                if has_ym_col:
                    conn.execute("DELETE FROM demand_matrix WHERE year_month = ?", (year_month,))
                    for (from_fab, to_fab), dem24 in sorted_pairs:
                        dem_shift = math.ceil(dem24 / 2.0)
                        conn.execute(
                            """
                            INSERT INTO demand_matrix
                            (year_month, from_fab, to_fab, demand_batches, demand_shift_batches)
                            VALUES (?, ?, ?, ?, ?)
                            """,
                            (year_month, from_fab, to_fab, dem24, dem_shift),
                        )
                else:
                    conn.execute("DELETE FROM demand_matrix")
                    for (from_fab, to_fab), dem24 in sorted_pairs:
                        dem_shift = math.ceil(dem24 / 2.0)
                        conn.execute(
                            """
                            INSERT INTO demand_matrix
                            (from_fab, to_fab, demand_batches, demand_shift_batches)
                            VALUES (?, ?, ?, ?)
                            """,
                            (from_fab, to_fab, dem24, dem_shift),
                        )

                has_raw_tbl = conn.execute(
                    "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='demand_raw_inputs'"
                ).fetchone()[0] > 0
                if has_raw_tbl:
                    conn.execute("DELETE FROM demand_raw_inputs WHERE year_month = ?", (year_month,))
                    conn.execute(
                        """
                        INSERT INTO demand_raw_inputs
                        (year_month, input_format, lot_size, raw_matrix_json, outer_quotas_json,
                         total_raw_lots, total_24h_batches, source_file, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))
                        """,
                        (
                            year_month,
                            input_format,
                            lot_size,
                            json.dumps(raw_matrix, ensure_ascii=False),
                            json.dumps(outer_quotas, ensure_ascii=False),
                            total_raw_lots,
                            total_24h_batches,
                            source_file or '',
                        ),
                    )

                has_mp_tbl = conn.execute(
                    "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='monthly_plans'"
                ).fetchone()[0] > 0
                if has_mp_tbl:
                    conn.execute(
                        """
                        UPDATE monthly_plans
                        SET lot_size = ?, updated_at = datetime('now')
                        WHERE year_month = ?
                        """,
                        (lot_size, year_month),
                    )

                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

        return {
            'status': 'success',
            'year_month': year_month,
            'dry_run': dry_run,
            'input_format': input_format,
            'lot_size': lot_size,
            'total_raw_lots': total_raw_lots,
            'total_24h_batches': total_24h_batches,
            'active_corridors_count': len(sorted_pairs),
            'corridors_written': 0 if dry_run else len(sorted_pairs),
            'diff': diff_summary,
        }
    finally:
        conn.close()


if __name__ == '__main__':
    test_file = 'Demand_from_to.xlsx'
    print(f"測試讀取: {test_file}")
    res = parse_demand_excel(test_file)
    print(
        f"格式={res['input_format']}, lot_size={res['lot_size']}, "
        f"總需求={res['total_24h_batches']} 批, 活躍走廊={res['active_corridors_count']}"
    )
