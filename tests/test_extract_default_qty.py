"""tests/test_extract_default_qty.py — proof test.

_extract_default_qty() (tools/sync_linnworks_to_square.py) used to read
StockLevel — the raw physical count — instead of Available (StockLevel
minus InOrders, the customer-facing "how many can I sell right now").
They coincide for a regular item with no open orders, which is why
this went unnoticed. It also blocked composite parents: they have no
physical count of their own, and Linnworks pre-computes Available from
child stock on the same field, so reading StockLevel would have
silently synced 0 for every composite once loadCompositeParents was
flipped on. This test proves the fix: Available is read, the "Default
location only, quiet 0 on missing/empty" semantics are unchanged.

Run directly: `python3 tests/test_extract_default_qty.py`
(exit 0 = pass, exit 1 = fail). No network / credentials needed — the
`lib.*` modules are stubbed in sys.modules before the tool is imported,
the same proof-test pattern used elsewhere in this repo (see
tests/test_merge_duplicate_skus.py).
"""

import sys
import types
from pathlib import Path

# Make the repo root importable so `import tools.sync_...` resolves when
# this file is run directly from anywhere.
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# --- lib stubs -------------------------------------------------------------
# The tool does `from lib import db, linnworks, square` at import time, and
# lib.db pulls in the supabase client (not installed in the test env and not
# needed here). Stub the package + submodules so the import resolves to inert
# modules. _extract_default_qty touches none of them, so empty stubs are
# sufficient.
_lib = types.ModuleType("lib")
_lib.__path__ = []  # mark as a package
sys.modules["lib"] = _lib
for _sub in ("db", "linnworks", "square"):
    _m = types.ModuleType(f"lib.{_sub}")
    sys.modules[f"lib.{_sub}"] = _m
    setattr(_lib, _sub, _m)

from tools import sync_linnworks_to_square as sync  # noqa: E402


DEFAULT_LOCATION_ID = sync.DEFAULT_LINNWORKS_LOCATION_ID
OTHER_LOCATION_ID = "11111111-1111-1111-1111-111111111111"
THIRD_LOCATION_ID = "22222222-2222-2222-2222-222222222222"


def _entry(location_id: str, *, stock_level: int, available: int) -> dict:
    return {
        "Location": {"StockLocationId": location_id, "LocationName": "n/a"},
        "StockLevel": stock_level,
        "Available": available,
    }


def test_regular_product_no_open_orders_stock_and_available_equal() -> None:
    """(a) Regular product, single Default-location entry, StockLevel=5,
    Available=5 → returns 5.
    """
    stock_levels = [_entry(DEFAULT_LOCATION_ID, stock_level=5, available=5)]
    assert sync._extract_default_qty(stock_levels) == 5


def test_regular_product_with_unshipped_order_reads_available() -> None:
    """(b) Regular product with an unshipped order: StockLevel=5,
    InOrders=2, Available=3 → returns 3. This is the behaviour change
    from before the fix (old code would have returned 5).
    """
    entry = _entry(DEFAULT_LOCATION_ID, stock_level=5, available=3)
    entry["InOrders"] = 2
    assert sync._extract_default_qty([entry]) == 3


def test_composite_parent_wdmx100_real_world_case() -> None:
    """(c) Composite parent, single Default-location entry, StockLevel=19,
    Available=19 → returns 19 (WDMX100 real-world case).
    """
    stock_levels = [_entry(DEFAULT_LOCATION_ID, stock_level=19, available=19)]
    assert sync._extract_default_qty(stock_levels) == 19


def test_multiple_locations_only_default_counted() -> None:
    """(d) Item with multiple locations, only Default has stock →
    returns Default's Available, ignores others.
    """
    stock_levels = [
        _entry(OTHER_LOCATION_ID, stock_level=0, available=0),
        _entry(DEFAULT_LOCATION_ID, stock_level=19, available=19),
        _entry(THIRD_LOCATION_ID, stock_level=0, available=0),
    ]
    assert sync._extract_default_qty(stock_levels) == 19


def test_empty_stock_levels_returns_zero() -> None:
    """(e) Empty StockLevels array → returns 0 (unchanged behaviour)."""
    assert sync._extract_default_qty([]) == 0


def test_no_default_location_entry_returns_zero() -> None:
    """(f) StockLevels present but no Default-location entry → returns 0
    (unchanged behaviour).
    """
    stock_levels = [
        _entry(OTHER_LOCATION_ID, stock_level=10, available=10),
        _entry(THIRD_LOCATION_ID, stock_level=4, available=4),
    ]
    assert sync._extract_default_qty(stock_levels) == 0


def main() -> int:
    tests = [
        test_regular_product_no_open_orders_stock_and_available_equal,
        test_regular_product_with_unshipped_order_reads_available,
        test_composite_parent_wdmx100_real_world_case,
        test_multiple_locations_only_default_counted,
        test_empty_stock_levels_returns_zero,
        test_no_default_location_entry_returns_zero,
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
