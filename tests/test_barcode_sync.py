"""tests/test_barcode_sync.py — proof test.

Barcode sync gap: the sync always wrote Linnworks BarcodeNumber → Square
item_variation_data.upc on CREATE/UPDATE payloads, but _classify() never
compared barcodes, so an item already in Square (NO_OP / STOCK_ONLY)
never got a barcode added to Linnworks later (live case: EM-500-SOLID,
Linnworks barcode 090125219463, Square GTIN empty). Fix: the Square walk
captures current_upc, _classify() routes any barcode difference to
UPDATE with "barcode" in the reason. Linnworks is source of truth — an
empty Linnworks barcode clears Square's.

Clearing mechanism: Square's catalog/batch-upsert has full-replacement
semantics ("any field absent from the request is interpreted as an
intentional clear"), so an empty barcode OMITS upc from the variation
payload rather than sending "" / null (both undocumented). Tests (f)
assert that omission.

Run directly: `python3 tests/test_barcode_sync.py`
(exit 0 = pass, exit 1 = fail). No network / credentials needed — the
`lib.*` modules are stubbed in sys.modules before the tool is imported,
the same proof-test pattern as tests/test_extract_default_qty.py.
"""

import sys
import types
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# --- lib stubs -------------------------------------------------------------
# _classify / _build_variation_data / _normalise_barcode touch none of the
# lib modules, so empty stubs are sufficient.
_lib = types.ModuleType("lib")
_lib.__path__ = []  # mark as a package
sys.modules["lib"] = _lib
for _sub in ("db", "linnworks", "square"):
    _m = types.ModuleType(f"lib.{_sub}")
    sys.modules[f"lib.{_sub}"] = _m
    setattr(_lib, _sub, _m)

from tools import sync_linnworks_to_square as sync  # noqa: E402


SKU = "EM-500-SOLID"
NAME = "Ernie Ball EM-500 Solid"
PRICE = 1402
QTY = 8


def _lw(barcode, *, qty=QTY) -> dict:
    """A Linnworks item as _pull_linnworks_items() produces it."""
    return {
        "sku": SKU,
        "name": NAME,
        "price_pence": PRICE,
        "barcode": sync._normalise_barcode(barcode),
        "qty": qty,
        "linnworks_item_id": None,
    }


def _sq(upc, *, qty=QTY) -> dict:
    """A square_map entry as _walk_square_catalog() + inventory fetch
    produce it (name/price matching the Linnworks side)."""
    return {
        SKU: {
            "item_id": "ITEM1",
            "item_version": 1,
            "variation_id": "VAR1",
            "variation_version": 1,
            "current_name": NAME,
            "current_price_pence": PRICE,
            "current_upc": sync._normalise_barcode(upc),
            "current_qty": qty,
        }
    }


def _classify_one(lw_item, square_map):
    creates, updates, stock_only, no_op = sync._classify([lw_item], square_map)
    return {
        "create": creates, "update": updates,
        "stock_only": stock_only, "no_op": no_op,
    }


def test_a_lw_barcode_square_empty_is_update() -> None:
    """(a) Linnworks has barcode, Square empty → UPDATE, reason barcode."""
    r = _classify_one(_lw("090125219463"), _sq(None))
    assert len(r["update"]) == 1, r
    assert r["update"][0]["_reason"] == "barcode", r["update"][0]["_reason"]


def test_b_same_barcode_is_no_op_or_stock_only() -> None:
    """(b) Same barcode both sides → NO_OP; STOCK_ONLY if stock differs."""
    r = _classify_one(_lw("090125219463"), _sq("090125219463"))
    assert len(r["no_op"]) == 1, r
    r = _classify_one(_lw("090125219463", qty=3), _sq("090125219463", qty=8))
    assert len(r["stock_only"]) == 1, r
    assert not r["update"], r


def test_c_different_barcode_is_update() -> None:
    """(c) Different barcode → UPDATE, reason barcode."""
    r = _classify_one(_lw("090125219463"), _sq("000000000000"))
    assert len(r["update"]) == 1, r
    assert r["update"][0]["_reason"] == "barcode", r["update"][0]["_reason"]


def test_d_lw_empty_square_has_barcode_is_update_clear() -> None:
    """(d) Linnworks empty, Square has one → UPDATE (clearing case)."""
    r = _classify_one(_lw(None), _sq("090125219463"))
    assert len(r["update"]) == 1, r
    assert r["update"][0]["_reason"] == "barcode", r["update"][0]["_reason"]


def test_e_both_empty_is_no_op() -> None:
    """(e) Neither side has a barcode → NO_OP. Also checks blank/whitespace
    normalisation: Linnworks "  " vs Square "" must not count as a diff."""
    r = _classify_one(_lw(None), _sq(None))
    assert len(r["no_op"]) == 1, r
    r = _classify_one(_lw("   "), _sq(""))
    assert len(r["no_op"]) == 1, r


def test_reason_combines_with_name_and_price() -> None:
    """Barcode diff alongside name/price drift → all named in the reason."""
    lw = _lw("090125219463")
    lw["name"] = "Renamed"
    lw["price_pence"] = 1500
    r = _classify_one(lw, _sq(None))
    assert r["update"][0]["_reason"] == "name price barcode", r["update"][0]["_reason"]


def test_f_build_variation_data_no_barcode_omits_upc() -> None:
    """(f) barcode=None → upc OMITTED. Square batch-upsert is
    full-replacement: an absent field is an intentional clear, so on
    UPDATE this clears Square's GTIN."""
    var_data = sync._build_variation_data(_lw(None))
    assert "upc" not in var_data, var_data


def test_g_build_variation_data_with_barcode_writes_upc() -> None:
    """(g) barcode="12345" → upc="12345"."""
    var_data = sync._build_variation_data(_lw("12345"))
    assert var_data["upc"] == "12345", var_data


def test_update_object_carries_clear_through() -> None:
    """The UPDATE object for the clearing case has a variation with no
    upc key — i.e. the clear actually reaches the upsert payload."""
    r = _classify_one(_lw(None), _sq("090125219463"))
    obj = sync._build_update_object(r["update"][0])
    var = obj["item_data"]["variations"][0]["item_variation_data"]
    assert "upc" not in var, var
    assert obj["item_data"]["variations"][0]["id"] == "VAR1"


def test_normalise_barcode() -> None:
    assert sync._normalise_barcode(None) is None
    assert sync._normalise_barcode("") is None
    assert sync._normalise_barcode("   ") is None
    assert sync._normalise_barcode(" 090125219463 ") == "090125219463"


def main() -> int:
    tests = [
        test_a_lw_barcode_square_empty_is_update,
        test_b_same_barcode_is_no_op_or_stock_only,
        test_c_different_barcode_is_update,
        test_d_lw_empty_square_has_barcode_is_update_clear,
        test_e_both_empty_is_no_op,
        test_reason_combines_with_name_and_price,
        test_f_build_variation_data_no_barcode_omits_upc,
        test_g_build_variation_data_with_barcode_writes_upc,
        test_update_object_carries_clear_through,
        test_normalise_barcode,
    ]
    failures = 0
    for t in tests:
        try:
            t()
            print(f"  PASS  {t.__name__}")
        except AssertionError as e:
            failures += 1
            print(f"  FAIL  {t.__name__}: {e}")
        except Exception as e:  # noqa: BLE001
            failures += 1
            print(f"  ERROR {t.__name__}: {type(e).__name__}: {e}")
    print(f"\n{'PASS' if not failures else 'FAIL'}: "
          f"{len(tests) - failures}/{len(tests)} passed")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
