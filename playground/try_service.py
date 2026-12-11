"""Try out the order service without typing anything line by line.

Run from the project folder ("Lab 1 submission"):

    python3 playground/try_service.py              # the repaired service
    python3 playground/try_service.py --baseline   # the original, broken version

Each example prints what the service returned next to what the business rules
(target-service/docs/business-rules.md) say it should return, and a ✅ or ❌.
Nothing in target-service is changed by this script.
"""

import io
import subprocess
import sys
import tarfile
import tempfile
from decimal import Decimal as D
from pathlib import Path

SERVICE_DIR = Path(__file__).resolve().parent.parent / "target-service"
BASELINE_COMMIT = "baseline"    # git tag on the first commit: the service before the repair


# ─── 1. Choose which version of the service to load ─────────────────────────────

def extract_baseline():
    """Copy the original (broken) code from git into a temporary folder."""
    tar_bytes = subprocess.run(
        ["git", "-C", str(SERVICE_DIR.parent), "archive", f"{BASELINE_COMMIT}:target-service"],
        check=True, capture_output=True,
    ).stdout
    folder = Path(tempfile.mkdtemp(prefix="baseline-"))
    with tarfile.open(fileobj=io.BytesIO(tar_bytes)) as archive:
        archive.extractall(folder)
    return folder


if "--baseline" in sys.argv:
    folder = extract_baseline()
    print(f"Using the ORIGINAL (broken) service from commit {BASELINE_COMMIT}")
else:
    folder = SERVICE_DIR
    print("Using the REPAIRED service in target-service/")
print(f"Folder: {folder}\n")

sys.path.insert(0, str(folder))     # lets Python find the "orders" package there
from orders.pricing import quote                # noqa: E402  (import after path setup)
from orders.service import place_order          # noqa: E402
from orders.storage import OrderStore           # noqa: E402


# ─── 2. Small helpers ──────────────────────────────────────────────────────────

passed = 0
failed = 0


def line(price, quantity=1):
    """One order line. Prices are written as text, so Decimal stays exact."""
    return {"unit_price": D(price), "quantity": quantity}


def check(title, got, expected):
    """Print one result and count it."""
    global passed, failed
    ok = got == expected
    if ok:
        passed += 1
    else:
        failed += 1
    mark = "✅" if ok else "❌"
    print(f"  {mark} {title}: got {got}, expected {expected}")


def price_example(title, explanation, lines, discount, subtotal, shipping, total):
    """Run quote() once and compare the three numbers with the expected ones."""
    print(f"▶ {title}")
    print(f"  ({explanation})")
    try:
        result = quote(lines, D(discount))
    except Exception as error:
        global failed
        failed += 1
        print(f"  ❌ crashed: {type(error).__name__}: {error}\n")
        return
    check("subtotal", result["subtotal"], D(subtotal))
    check("shipping", result["shipping"], D(shipping))
    check("total   ", result["total"], D(total))
    print()


def must_be_rejected(title, lines, discount):
    """Bad input must raise ValueError."""
    global passed, failed
    try:
        quote(lines, discount)
    except ValueError as error:
        passed += 1
        print(f"  ✅ {title}: rejected ({error})")
        return
    except Exception as error:
        failed += 1
        print(f"  ❌ {title}: wrong error type {type(error).__name__}: {error}")
        return
    failed += 1
    print(f"  ❌ {title}: was ACCEPTED, but should be rejected")


# ─── 3. Price calculations ─────────────────────────────────────────────────────

print("=" * 70)
print("PRICES")
print("=" * 70 + "\n")

price_example(
    "Simple order, no discount",
    "2 × 20.00 = 40.00, below 100 so shipping 5.00",
    [line("20", 2)], "0",
    subtotal="40.00", shipping="5.00", total="45.00")

price_example(
    "Shipping is never discounted",
    "50.00 − 10% = 45.00, plus full shipping 5.00",
    [line("50")], "0.10",
    subtotal="50.00", shipping="5.00", total="50.00")

price_example(
    "Free-shipping limit uses the DISCOUNTED goods",
    "100.00 − 10% = 90.00, which is below 100, so shipping is charged",
    [line("100")], "0.10",
    subtotal="100.00", shipping="5.00", total="95.00")

price_example(
    "Exactly 100.00 after discount gets free shipping",
    "125.00 − 20% = 100.00, 'at least 100' includes 100",
    [line("125")], "0.20",
    subtotal="125.00", shipping="0", total="100.00")

price_example(
    "Round half UP",
    "10.005 rounds UP to 10.01 (not to the even 10.00)",
    [line("10.005")], "0",
    subtotal="10.01", shipping="5.00", total="15.01")

price_example(
    "Round each line BEFORE adding",
    "0.335 → 0.34 twice = 0.68 (adding first would give 0.67)",
    [line("0.335"), line("0.335")], "0",
    subtotal="0.68", shipping="5.00", total="5.68")

price_example(
    "Round the discount amount before subtracting",
    "10% of 10.05 = 1.005 → 1.01; 10.05 − 1.01 = 9.04; + 5.00",
    [line("10.05")], "0.10",
    subtotal="10.05", shipping="5.00", total="14.04")

price_example(
    "The regression test example (two lines + discount)",
    "59.99 + 45.50 = 105.49; −15% (15.82) = 89.67, below 100 → + 5.00",
    [line("19.995", 3), line("45.50")], "0.15",
    subtotal="105.49", shipping="5.00", total="94.67")


# ─── 4. Input validation ───────────────────────────────────────────────────────

print("=" * 70)
print("BAD INPUT MUST BE REJECTED")
print("=" * 70)

must_be_rejected("empty order", [], D("0"))
must_be_rejected("discount above 30%", [line("10")], D("0.31"))
must_be_rejected("negative discount", [line("10")], D("-0.10"))
must_be_rejected("discount as a float", [line("10")], 0.10)
must_be_rejected("negative price", [line("-1")], D("0"))
must_be_rejected("price is NaN", [line("NaN")], D("0"))
must_be_rejected("price as a float", [{"unit_price": 9.99, "quantity": 1}], D("0"))
must_be_rejected("quantity 0", [line("10", 0)], D("0"))
must_be_rejected("quantity True", [line("10", True)], D("0"))
must_be_rejected("quantity 1.5", [line("10", 1.5)], D("0"))
print()


# ─── 5. Saving orders ──────────────────────────────────────────────────────────

print("=" * 70)
print("SAVING ORDERS")
print("=" * 70)

store = OrderStore()
saved = place_order(store, "A1", [line("20")])
check("saved order can be read back", store.get("A1"), saved)

saved["total"] = D("999")      # change our copy; the stored order must not change
check("changing our copy does not change the stored order",
      store.get("A1")["total"], D("25.00"))

try:
    place_order(store, "A1", [line("20")])
    failed += 1
    print("  ❌ the same order id was saved twice")
except ValueError as error:
    passed += 1
    print(f"  ✅ the same order id cannot be saved twice ({error})")
print()


# ─── 6. Summary ────────────────────────────────────────────────────────────────

print("=" * 70)
print(f"RESULT: {passed} checks passed, {failed} failed")
print("=" * 70)
sys.exit(1 if failed else 0)
