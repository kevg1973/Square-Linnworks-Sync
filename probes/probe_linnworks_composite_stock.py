"""probes/probe_linnworks_composite_stock.py — where does composite
availability actually live?

Follow-up to `probe_linnworks_composite_shape.py`. That probe confirmed
`WDMX100` (a composite parent) *is* returned by `Stock/GetStockItemsFull`
once `loadCompositeParents: True` is set, but its `StockLevels` field
came back as an empty list (`[]`) — even though the Linnworks UI shows
`Available: 19` for the same SKU. The number is computed and stored
somewhere; just not in the field the sync tool currently reads.

Tries, for each of two known composite-parent `StockItemId`s, in the
order requested:

  1. `Stock/GetItemsAvailable` — most likely per-location available
     stock, including for composites. Not found in Linnworks' current
     public endpoint index (`apidocs.linnworks.net/llms.txt` has no
     entry by this name), so several plausible wire-format guesses
     are tried and every response/error is logged in full — same
     spirit as the multi-attempt loop in `probe_linnworks_create_orders.py`.
  2. `Inventory/GetInventoryItem` — full item detail via ID lookup
     (the closest real endpoint to "GetInventoryItemById"; confirmed
     via Linnworks' public API reference to return both an `Available`
     field *and* an explicit `IsCompositeParent` flag — the strongest
     documented lead going in).
     `Stock/GetStockItemsByKeys` — the documented ID-keyed full-detail
     lookup (`KeysType: StockItemId`) as an alternative.
  3. `Stock/GetStockItemsFull` — same call the sync tool already makes,
     but with every documented `dataRequirements` value requested, in
     case stock-level detail is gated behind a flag we're not sending.
  4. Composite-specific endpoints — best-guess names. Linnworks'
     current public endpoint index has no endpoint with "Composite" in
     the name under `/api/Stock` or `/api/Inventory` (the only hit,
     `GetOrderItemComposition`, is order-line-item scoped and
     unrelated to stock items). Tried anyway and logged, since a probe
     costs nothing but a failed guess.

Bonus: `Stock/GetStockLevel` — already documented in
`LINNWORKS_REFERENCE.md` §5 with a per-location `Available` field.
Cheap to check since we already have the StockItemId in hand.

Every response is scanned for any field whose *name* looks
stock/availability-related (`stock`, `avail`, `qty`, `quantity`,
`level`) at any nesting depth, and the exact path + value is printed —
so the field that carries `19` for WDMX100 is easy to spot without
manually re-reading each full JSON dump.

Read-only — GET/search only, no writes, nothing created or deleted.
"""

from __future__ import annotations

import json
import sys
from typing import Any, Optional

import requests

from lib import linnworks


DEFAULT_LOCATION_ID = "00000000-0000-0000-0000-000000000000"

# (sku, StockItemId) — from the previous probe run + Kevin's Linnworks
# UI lookup. Both are known composite parents.
TARGETS: list[dict[str, str]] = [
    {"sku": "WDMX100", "stock_item_id": "c40c2075-407d-4e03-8469-5393d01bf35c"},
    {"sku": "GB500_L4_BK", "stock_item_id": "a7c4cc64-99ae-4326-aa50-e020772dfc57"},
]

# Every documented dataRequirements value (LINNWORKS_REFERENCE.md §5)
# plus the untested 0/3/5/6/7 slots, in case stock detail is gated
# behind a value we've never requested.
WIDE_DATA_REQUIREMENTS = [0, 1, 2, 3, 4, 5, 6, 7, 8, 16]

STOCK_FIELD_HINTS = ("stock", "avail", "qty", "quantity", "level")


# ---------- shared call/print helper (matches existing probe style) ----------


def _try_call(
    path: str,
    *,
    method: str = "POST",
    body: Optional[dict[str, Any]] = None,
    form_body: Optional[dict[str, Any]] = None,
    params: Optional[dict[str, Any]] = None,
    label: str = "",
) -> tuple[Optional[Any], int, str]:
    """One Linnworks call. Prints full request and full response — no
    truncation, so nothing is hidden by a length cutoff.
    """
    print(f"\n--- attempt: {label} ---")
    print(f"    {method} /api/{path}")
    if params is not None:
        print(f"    Query params: {params}")
    if body is not None:
        print(f"    JSON body: {json.dumps(body)}")
    if form_body is not None:
        print(f"    Form body: {form_body}")
    try:
        result = linnworks.call(
            path,
            method=method,
            json_body=body,
            form_body=form_body,
            params=params,
        )
    except requests.HTTPError as e:
        resp = e.response
        status = resp.status_code if resp is not None else 0
        text = resp.text if resp is not None else str(e)
        print(f"    HTTP {status} — full response body:")
        print(f"    {text}")
        return (None, status, text)
    except Exception as e:
        print(f"    REQUEST FAILED: {type(e).__name__}: {e}")
        return (None, 0, str(e))
    print(f"    HTTP 200 — full response body:")
    print(f"    {json.dumps(result, default=str, indent=2)}")
    return (result, 200, "")


# ---------- stock-like field scanner ----------


def _scan_for_stock_like_fields(obj: Any, path: str = "$") -> list[tuple[str, Any]]:
    """Walks the response at any depth, flagging every leaf field whose
    *key name* contains a stock/availability hint. Returns
    (dotted_path, value) pairs.
    """
    hits: list[tuple[str, Any]] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            new_path = f"{path}.{k}"
            if isinstance(v, (dict, list)):
                hits.extend(_scan_for_stock_like_fields(v, new_path))
            else:
                low = k.lower()
                if any(hint in low for hint in STOCK_FIELD_HINTS):
                    hits.append((new_path, v))
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            hits.extend(_scan_for_stock_like_fields(item, f"{path}[{i}]"))
    return hits


def _print_stock_field_scan(result: Any) -> None:
    hits = _scan_for_stock_like_fields(result)
    if not hits:
        print("    --- stock-like field scan: no matches ---")
        return
    print(f"    --- stock-like field scan ({len(hits)} match(es)) ---")
    for field_path, value in hits:
        marker = "  <<< value is 19 (matches WDMX100's UI Available figure)" if value == 19 else ""
        print(f"        {field_path} = {value!r}{marker}")


# ---------- 1. Stock/GetItemsAvailable ----------


def _probe_get_items_available(stock_item_id: str) -> None:
    print(f"\n{'#' * 70}")
    print("# 1. Stock/GetItemsAvailable")
    print(f"{'#' * 70}")
    attempts: list[tuple[str, dict[str, Any]]] = [
        ("JSON, StockItemIds array (Pascal)", {"StockItemIds": [stock_item_id]}),
        ("JSON, stockItemIds array (camel)", {"stockItemIds": [stock_item_id]}),
        (
            "JSON, StockItemIds + LocationId",
            {"StockItemIds": [stock_item_id], "LocationId": DEFAULT_LOCATION_ID},
        ),
        ("JSON, single StockItemId", {"StockItemId": stock_item_id}),
        (
            "JSON, request wrapper",
            {"request": {"StockItemIds": [stock_item_id], "LocationId": DEFAULT_LOCATION_ID}},
        ),
    ]
    for label, body in attempts:
        result, status, _ = _try_call("Stock/GetItemsAvailable", body=body, label=label)
        if status == 200:
            print(f"=== DISCOVERY: Stock/GetItemsAvailable works with shape: {label} ===")
            _print_stock_field_scan(result)
            return
    print(
        "=== DISCOVERY: no Stock/GetItemsAvailable wire format returned HTTP 200 "
        "— see attempts above for the actual error bodies. This endpoint does "
        "not appear in Linnworks' current public endpoint index either, so it "
        "may not exist (at least not at this path) on this tenant/API version. ==="
    )


# ---------- 2. full-detail-by-ID lookups ----------


def _probe_get_inventory_item(sku: str, stock_item_id: str) -> None:
    print(f"\n{'#' * 70}")
    print("# 2a. Inventory/GetInventoryItem (GET, query params)")
    print(f"{'#' * 70}")
    result, status, _ = _try_call(
        "Inventory/GetInventoryItem",
        method="GET",
        params={"stockItemId": stock_item_id},
        label="GET ?stockItemId=<uuid>",
    )
    if status != 200:
        result, status, _ = _try_call(
            "Inventory/GetInventoryItem",
            method="GET",
            params={"sKU": sku},
            label="GET ?sKU=<sku> (fallback per documented param name)",
        )
    if status == 200 and isinstance(result, dict):
        print(
            f"    --- IsCompositeParent={result.get('IsCompositeParent')!r}  "
            f"IsVariationParent={result.get('IsVariationParent')!r} ---"
        )
        print(
            f"    --- Available={result.get('Available')!r}  "
            f"Quantity={result.get('Quantity')!r}  "
            f"InOrder={result.get('InOrder')!r}  "
            f"Due={result.get('Due')!r} ---"
        )
        _print_stock_field_scan(result)


def _probe_get_stock_items_by_keys(stock_item_id: str) -> None:
    print(f"\n{'#' * 70}")
    print("# 2b. Stock/GetStockItemsByKeys (documented, KeysType: StockItemId)")
    print(f"{'#' * 70}")
    attempts: list[tuple[str, dict[str, Any]]] = [
        (
            "wrapped in 'request'",
            {
                "request": {
                    "KeysType": "StockItemId",
                    "Keys": [stock_item_id],
                    "DataRequirements": WIDE_DATA_REQUIREMENTS,
                    "LoadCompositeParents": True,
                    "LoadVariationParents": True,
                }
            },
        ),
        (
            "unwrapped",
            {
                "KeysType": "StockItemId",
                "Keys": [stock_item_id],
                "DataRequirements": WIDE_DATA_REQUIREMENTS,
                "LoadCompositeParents": True,
                "LoadVariationParents": True,
            },
        ),
    ]
    for label, body in attempts:
        result, status, _ = _try_call("Stock/GetStockItemsByKeys", body=body, label=label)
        if status == 200:
            print(f"=== DISCOVERY: Stock/GetStockItemsByKeys works with shape: {label} ===")
            _print_stock_field_scan(result)
            return
    print(
        "=== DISCOVERY: no Stock/GetStockItemsByKeys wire format returned HTTP 200 ==="
    )


# ---------- 3. Stock/GetStockItemsFull, wide dataRequirements ----------


def _probe_get_stock_items_full_wide(sku: str) -> None:
    print(f"\n{'#' * 70}")
    print("# 3. Stock/GetStockItemsFull — wide dataRequirements")
    print(f"{'#' * 70}")
    body = {
        "keyword": sku,
        "loadCompositeParents": True,
        "loadVariationParents": True,
        "entriesPerPage": 10,
        "pageNumber": 1,
        "dataRequirements": WIDE_DATA_REQUIREMENTS,
        "searchTypes": [0],  # 0 = SKU
    }
    result, status, _ = _try_call(
        "Stock/GetStockItemsFull",
        body=body,
        label=f"keyword={sku!r}, dataRequirements={WIDE_DATA_REQUIREMENTS}",
    )
    if status != 200:
        return
    if isinstance(result, list):
        items = result
    elif isinstance(result, dict):
        data = result.get("Data")
        items = data if isinstance(data, list) else []
    else:
        items = []
    record = next(
        (it for it in items if (it.get("ItemNumber") or "").strip().upper() == sku.upper()),
        None,
    )
    if record is None:
        print(f"    no exact ItemNumber match among {len(items)} returned record(s)")
        return
    _print_stock_field_scan(record)


# ---------- 4. composite-specific endpoint long shots ----------


def _probe_composite_specific_endpoints(stock_item_id: str) -> None:
    print(f"\n{'#' * 70}")
    print("# 4. Composite-specific endpoint long shots")
    print(f"{'#' * 70}")
    print(
        "    NOTE: Linnworks' current public endpoint index "
        "(apidocs.linnworks.net/llms.txt) has no endpoint with \"Composite\" "
        "in the name under /api/Stock or /api/Inventory — the only hit, "
        "GetOrderItemComposition, is order-line-item scoped and unrelated "
        "to stock items. Trying a few plausible guesses anyway; a 404 here "
        "just confirms the index was accurate."
    )
    candidates: list[tuple[str, dict[str, Any]]] = [
        ("Inventory/GetCompositeParent", {"stockItemId": stock_item_id}),
        ("Stock/GetStockCompositionInfo", {"stockItemId": stock_item_id}),
        ("Stock/GetComposition", {"stockItemId": stock_item_id}),
        ("Stock/GetCompositeChildren", {"stockItemId": stock_item_id}),
    ]
    for path, body in candidates:
        _try_call(path, body=body, label=f"guess: {path}")


# ---------- bonus: Stock/GetStockLevel ----------


def _probe_get_stock_level_bonus(stock_item_id: str) -> None:
    print(f"\n{'#' * 70}")
    print("# BONUS. Stock/GetStockLevel (documented, already has an 'Available' field)")
    print(f"{'#' * 70}")
    result, status, _ = _try_call(
        "Stock/GetStockLevel",
        body={"stockItemId": stock_item_id},
        label="documented shape",
    )
    if status == 200:
        _print_stock_field_scan(result)


# ---------- main ----------


def main() -> int:
    print("--- probe_linnworks_composite_stock ---")
    print(
        "Read-only. WDMX100's Stock/GetStockItemsFull record has "
        "StockLevels: [] but the Linnworks UI shows Available: 19. Finding "
        "where that number actually lives, for both known composite-parent "
        "StockItemIds."
    )

    for target in TARGETS:
        sku = target["sku"]
        stock_item_id = target["stock_item_id"]
        print(f"\n{'=' * 70}")
        print(f"=== {sku}  (StockItemId={stock_item_id}) ===")
        print(f"{'=' * 70}")

        _probe_get_items_available(stock_item_id)
        _probe_get_inventory_item(sku, stock_item_id)
        _probe_get_stock_items_by_keys(stock_item_id)
        _probe_get_stock_items_full_wide(sku)
        _probe_composite_specific_endpoints(stock_item_id)
        _probe_get_stock_level_bonus(stock_item_id)

    print(f"\n{'=' * 70}")
    print(
        "=== Scan the '--- stock-like field scan ---' blocks above (and any "
        "'<<< value is 19' markers) to find the field that matches the UI's "
        "WDMX100 Available: 19. Inventory/GetInventoryItem's Available field "
        "is the strongest documented lead going in. ==="
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
