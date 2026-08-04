"""probes/probe_linnworks_composite_shape.py — composite parent record shape.

Investigation follow-up: `sync_linnworks_to_square.py`'s
`Stock/GetStockItemsFull` request sends `loadCompositeParents: False`
(see `_fetch_lw_page`), which — per Linnworks' own API docs — excludes
composite parent items from the response entirely. That's why
composite-parent SKUs like `WDMX100` and `GB500_L4_BK` never reach the
sync tool's working set: they're dropped server-side, before any of
the tool's own filters (`IsVariationParent`, category, SKU-list) ever
see them.

Before flipping that flag in production code, this probe answers: what
does a composite parent record actually look like? Specifically —
is the stock/quantity field a real computed value derived from child
items, a placeholder, or something else; and are there
composite-specific fields (`IsCompositeParent`, `ChildItems`, etc.)
the sync tool would need to branch on.

Read-only — GET/search only, no writes, nothing created or deleted.

## Endpoint choice

`Stock/GetStockItemsByKeys` is keyed on `StockItemId` (see
`LINNWORKS_REFERENCE.md` §5's documented body shape:
`"KeysType": "StockItemId"`), not SKU — and we don't have the
`StockItemId` for these two SKUs without another lookup first. Rather
than guess an undocumented `KeysType` value, this probe uses
`Stock/GetStockItemsFull`'s `keyword` + `searchTypes` SKU search
(`searchTypes: [0]` = SKU) — the same endpoint the sync tool already
calls, just scoped to one SKU via keyword search instead of a full
catalog walk, with `loadCompositeParents: True` so the composite
parent isn't excluded server-side.
"""

from __future__ import annotations

import json
import sys
from typing import Any, Optional

import requests

from lib import linnworks


TARGET_SKUS = ["WDMX100", "GB500_L4_BK"]

# Every documented dataRequirements value (LINNWORKS_REFERENCE.md §5):
# 1=stock levels, 2=pricing, 4=suppliers, 8=tracking, 16=images.
# Probe context — heavier payload is fine, we want everything on the
# record so nothing composite-related is missed by under-requesting.
ALL_DATA_REQUIREMENTS = [1, 2, 4, 8, 16]

# Substring hints for flagging composite-related fields by name.
# Not exhaustive — just a pointer for the human reading the log to
# fields worth a closer look. The full record is printed regardless.
COMPOSITE_FIELD_HINTS = (
    "composite",
    "childitem",
    "children",
    "bom",
    "assembly",
    "kit",
)


def _search_by_sku(sku: str) -> list[dict[str, Any]]:
    """Stock/GetStockItemsFull, keyword search scoped to one SKU,
    loadCompositeParents=True so composite parent items aren't
    excluded server-side (the production sync tool sends False —
    that's the behaviour under investigation here).
    """
    body = {
        "keyword": sku,
        "loadCompositeParents": True,
        "loadVariationParents": True,
        "entriesPerPage": 10,
        "pageNumber": 1,
        "dataRequirements": ALL_DATA_REQUIREMENTS,
        "searchTypes": [0],  # 0 = SKU
    }
    print(f"\n--- Stock/GetStockItemsFull — keyword={sku!r}, loadCompositeParents=True ---")
    print(f"    JSON body: {json.dumps(body)}")
    try:
        result = linnworks.call("Stock/GetStockItemsFull", json_body=body)
    except requests.HTTPError as e:
        resp = e.response
        status = resp.status_code if resp is not None else 0
        text = resp.text if resp is not None else str(e)
        print(f"    HTTP {status} — full response body:")
        print(f"    {text}")
        return []
    except Exception as e:
        print(f"    REQUEST FAILED: {type(e).__name__}: {e}")
        return []

    if isinstance(result, list):
        items = result
    elif isinstance(result, dict):
        data = result.get("Data")
        items = data if isinstance(data, list) else []
    else:
        items = []
    print(f"    {len(items)} record(s) returned")
    return items


def _find_exact_match(items: list[dict[str, Any]], sku: str) -> Optional[dict[str, Any]]:
    """Keyword search can return substring matches — narrow to the
    record whose ItemNumber is an exact (case-insensitive) match.
    """
    for it in items:
        if (it.get("ItemNumber") or "").strip().upper() == sku.upper():
            return it
    return None


def _flag_composite_fields(record: dict[str, Any]) -> list[str]:
    hits = []
    for key in record.keys():
        low = key.lower()
        if any(hint in low for hint in COMPOSITE_FIELD_HINTS):
            hits.append(key)
    return hits


def _print_record(sku: str, items: list[dict[str, Any]], record: Optional[dict[str, Any]]) -> None:
    print(f"\n{'=' * 70}")
    print(f"=== {sku} ===")
    print(f"{'=' * 70}")
    if record is None:
        print(
            f"    NOT FOUND — no exact ItemNumber match for {sku!r} even with "
            f"loadCompositeParents=True. Raw search returned "
            f"{len(items)} record(s):"
        )
        print(json.dumps(items, indent=2, default=str))
        return

    print(f"    FULL RECORD (unmodified):")
    print(json.dumps(record, indent=2, default=str))

    flagged = _flag_composite_fields(record)
    print(
        f"\n    --- composite-related top-level field names "
        f"(substring match on key, not exhaustive): "
        f"{flagged or '(none found by name match)'} ---"
    )

    stock_levels = record.get("StockLevels")
    print(f"    --- StockLevels field: {json.dumps(stock_levels, default=str)} ---")

    print(
        f"    --- other fields of interest: "
        f"ItemTitle={record.get('ItemTitle')!r}  "
        f"RetailPrice={record.get('RetailPrice')!r}  "
        f"CategoryName={record.get('CategoryName')!r}  "
        f"IsVariationParent={record.get('IsVariationParent')!r}  "
        f"BarcodeNumber={record.get('BarcodeNumber')!r}  "
        f"StockItemId={record.get('StockItemId')!r} ---"
    )


def main() -> int:
    print("--- probe_linnworks_composite_shape ---")
    print(
        "Read-only. Fetches the full Stock/GetStockItemsFull record for "
        f"{TARGET_SKUS} with loadCompositeParents=True, to see what a "
        "composite parent item actually looks like before deciding how "
        "sync_linnworks_to_square.py should handle them."
    )

    any_missing = False
    for sku in TARGET_SKUS:
        items = _search_by_sku(sku)
        record = _find_exact_match(items, sku)
        if record is None:
            any_missing = True
        _print_record(sku, items, record)

    print(f"\n{'=' * 70}")
    if any_missing:
        print(
            "=== DISCOVERY: at least one target SKU was NOT found even with "
            "loadCompositeParents=True — see per-SKU output above for what "
            "the keyword search actually returned. ==="
        )
        return 1

    print(
        "=== DISCOVERY: both target SKUs found with loadCompositeParents=True. "
        "Review the FULL RECORD dumps above for stock-value semantics and "
        "composite-specific fields before deciding on a sync-tool fix. ==="
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
