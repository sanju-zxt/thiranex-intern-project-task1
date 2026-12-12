"""Generate the deterministic demo dataset shipped with the dashboard.

Produces one believable Indian consumer-electronics sales history covering
2024-01-01 .. 2025-12-31 and writes it twice, with identical rows:

* ``data/sample/sales_2024_2025.csv``  - utf-8-sig, LF line endings, Excel friendly
* ``data/sample/sales_2024_2025.xlsx`` - sheet ``Sales``, styled header

Everything is driven by a single ``random.Random(42)`` instance, so re-running
the module reproduces the CSV byte for byte.  No side effects at import time.

Usage
-----
    python scripts/generate_sample_data.py
    python scripts/generate_sample_data.py --out-dir data/sample
"""

from __future__ import annotations

import random
import sys
from datetime import date, timedelta
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:  # allow `python scripts/generate_sample_data.py`
    sys.path.insert(0, str(_ROOT))

import pandas as pd  # noqa: E402  (import after the sys.path bootstrap)

from app.config import SAMPLE_DIR  # noqa: E402

SEED = 42
TOTAL_ORDERS = 26_900
START = date(2024, 1, 1)
END = date(2025, 12, 31)
CURRENCY = "INR"

# Order volume in 2025 relative to 2024.  Calibrated so the realised revenue
# growth lands on ~18% once the catalogue price drift (~-1%) and the change in
# discount mix are applied.
VOLUME_YOY = 1.167
PRICE_END_INDEX = 0.982
TREND_WITHIN_YEAR = 0.20

CSV_COLUMNS = [
    "Order Date",
    "Order ID",
    "Customer ID",
    "Customer Name",
    "Product",
    "Category",
    "Region",
    "Channel",
    "Segment",
    "Qty",
    "Unit Price",
    "Discount",
    "Revenue",
    "Cost",
    "Profit",
]

MONEY_COLUMNS = ("Unit Price", "Revenue", "Cost", "Profit")

REGION_MIX = {"South": 0.29, "West": 0.26, "North": 0.22, "East": 0.13, "Central": 0.10}

SEGMENT_MIX = {"Consumer": 0.72, "SMB": 0.19, "Enterprise": 0.09}

CHANNEL_BY_SEGMENT = {
    "Consumer": {"Online": 0.50, "Marketplace": 0.28, "Retail": 0.20, "Partner": 0.02},
    "SMB": {"Online": 0.30, "Retail": 0.22, "Partner": 0.30, "Marketplace": 0.18},
    "Enterprise": {"Partner": 0.46, "Online": 0.22, "Retail": 0.24, "Marketplace": 0.08},
}

CATEGORY_MIX = {
    "Smartphones": 0.26,
    "Audio": 0.19,
    "Accessories": 0.18,
    "Home Tech": 0.13,
    "Laptops": 0.12,
    "Wearables": 0.12,
}

# Gentle category drift so 2025 is not a carbon copy of 2024: wearables and
# smart-home grow, laptops get squeezed by phones.
CATEGORY_TREND_2025 = {
    "Smartphones": 1.00,
    "Audio": 1.04,
    "Accessories": 1.05,
    "Home Tech": 1.06,
    "Laptops": 0.97,
    "Wearables": 1.10,
}

# (low, mode, high) triangular bands, as fractions of list price.
DISCOUNT_BANDS = {
    "Laptops": (0.00, 0.06, 0.18),
    "Smartphones": (0.00, 0.07, 0.22),
    "Audio": (0.02, 0.13, 0.30),
    "Wearables": (0.02, 0.12, 0.28),
    "Accessories": (0.04, 0.16, 0.33),
    "Home Tech": (0.00, 0.10, 0.28),
}

MONTH_SEASON = {
    1: 1.04,
    2: 0.82,
    3: 0.96,
    4: 0.99,
    5: 1.03,
    6: 0.97,
    7: 0.95,
    8: 1.06,
    9: 1.14,
    10: 1.40,
    11: 1.30,
    12: 1.22,
}

WEEKDAY_SEASON = {0: 0.97, 1: 0.93, 2: 0.95, 3: 0.99, 4: 1.07, 5: 1.19, 6: 1.15}

# (start, end, volume multiplier, extra discount) - festive / sale windows.
SEASONAL_EVENTS = (
    (date(2024, 1, 20), date(2024, 1, 28), 1.45, 0.03),  # Republic Day sale
    (date(2024, 2, 10), date(2024, 2, 14), 1.16, 0.02),
    (date(2024, 8, 10), date(2024, 8, 18), 1.32, 0.03),  # Independence Day sale
    (date(2024, 9, 25), date(2024, 10, 8), 1.55, 0.06),  # festive week one
    (date(2024, 10, 9), date(2024, 10, 15), 1.62, 0.06),  # Dussehra
    (date(2024, 10, 28), date(2024, 11, 4), 1.85, 0.09),  # Diwali
    (date(2024, 11, 8), date(2024, 11, 13), 1.34, 0.05),  # 11.11 sale
    (date(2024, 11, 27), date(2024, 12, 2), 1.28, 0.04),  # Black Friday
    (date(2024, 12, 20), date(2024, 12, 27), 1.24, 0.04),  # Christmas
    (date(2025, 1, 18), date(2025, 1, 27), 1.45, 0.03),
    (date(2025, 2, 10), date(2025, 2, 14), 1.16, 0.02),
    (date(2025, 8, 9), date(2025, 8, 17), 1.32, 0.03),
    (date(2025, 9, 22), date(2025, 10, 8), 1.55, 0.06),
    (date(2025, 10, 17), date(2025, 10, 26), 1.85, 0.09),  # Diwali
    (date(2025, 11, 8), date(2025, 11, 13), 1.34, 0.05),
    (date(2025, 11, 26), date(2025, 12, 1), 1.28, 0.04),
    (date(2025, 12, 19), date(2025, 12, 26), 1.24, 0.04),
)

# Clearance behaviour: premium stock (high cost ratio) dumped at 30-35% off,
# which lands a few percent of orders on a thin or negative margin.
CLEARANCE_MIN_COST_RATIO = 0.665
CLEARANCE_RATE = 0.12

UNITS_BY_SEGMENT = {
    "Consumer": ([1, 2, 3, 4, 5, 6, 8], [0.57, 0.27, 0.10, 0.03, 0.015, 0.010, 0.005]),
    "SMB": ([1, 2, 3, 4, 5, 6, 8, 10, 12, 15], [0.20, 0.19, 0.16, 0.13, 0.10, 0.07, 0.06, 0.04, 0.03, 0.02]),
    "Enterprise": (
        [2, 3, 5, 6, 8, 10, 12, 15, 18, 20],
        [0.11, 0.14, 0.16, 0.13, 0.12, 0.11, 0.08, 0.07, 0.05, 0.03],
    ),
}


def _p(name: str, category: str, price: float, cost_ratio: float, weight: float) -> dict:
    """Describe one catalogue product (list price in INR, cost as a fraction of it)."""
    return {
        "name": name,
        "category": category,
        "price": price,
        "cost_ratio": cost_ratio,
        "weight": weight,
    }


PRODUCTS = [
    # Laptops - 42,000 .. 1,45,000
    _p("NovaBook Essential 14", "Laptops", 42990, 0.600, 1.30),
    _p("Zenith Air 14 Ultrabook", "Laptops", 68990, 0.630, 1.10),
    _p("AeroSlim 13 i5", "Laptops", 74990, 0.645, 0.80),
    _p("AeroSlim 15 Ryzen 7", "Laptops", 82990, 0.655, 0.75),
    _p("NovaBook Pro 16", "Laptops", 89990, 0.650, 0.90),
    _p("Zenith Pro 15 Creator", "Laptops", 104990, 0.660, 0.70),
    _p("Titan Gaming 15 RTX", "Laptops", 118900, 0.670, 0.55),
    _p("Titan Gaming 16 RTX", "Laptops", 144900, 0.675, 0.45),
    # Smartphones - 12,000 .. 95,000
    _p("Cobalt Neo 5G", "Smartphones", 12999, 0.660, 1.40),
    _p("Orbit Lite 5G", "Smartphones", 15499, 0.655, 1.10),
    _p("Cobalt Neo Pro 5G", "Smartphones", 17999, 0.645, 1.50),
    _p("Cobalt Note 12", "Smartphones", 22499, 0.630, 1.20),
    _p("Pulse X5 5G", "Smartphones", 26990, 0.640, 1.30),
    _p("Pulse X5 Pro 5G", "Smartphones", 34990, 0.650, 1.00),
    _p("Vertex V30 5G", "Smartphones", 45990, 0.665, 0.85),
    _p("Vertex V30 Ultra", "Smartphones", 74990, 0.675, 0.50),
    _p("Vertex Fold Mini", "Smartphones", 94990, 0.685, 0.28),
    # Audio - 1,200 .. 28,000
    _p("Wired Sport Buds", "Audio", 1249, 0.52, 1.20),
    _p("BassLine TWS 200", "Audio", 2199, 0.58, 1.50),
    _p("EchoBuds AirPro", "Audio", 4999, 0.62, 1.30),
    _p("VocalMic Podcast USB", "Audio", 6499, 0.60, 0.40),
    _p("EchoBuds ANC", "Audio", 7499, 0.64, 0.90),
    _p("AuraBoom 40W Speaker", "Audio", 8999, 0.65, 0.70),
    _p("BassLine Studio Over-Ear", "Audio", 14999, 0.67, 0.50),
    _p("SoundDeck 5.1 Soundbar", "Audio", 21999, 0.69, 0.35),
    _p("AuraBoom Party 120W", "Audio", 26999, 0.71, 0.25),
    # Wearables - 1,800 .. 32,000
    _p("KidSafe Band", "Wearables", 1899, 0.55, 0.80),
    _p("PulseFit Band 3", "Wearables", 2799, 0.57, 1.50),
    _p("PulseFit Watch S2", "Wearables", 8999, 0.63, 1.20),
    _p("SleepRing Go", "Wearables", 12999, 0.66, 0.45),
    _p("NovaWatch Sport", "Wearables", 15999, 0.68, 0.80),
    _p("NovaWatch Classic Steel", "Wearables", 24999, 0.71, 0.40),
    _p("TrekWatch GPS Pro", "Wearables", 31999, 0.73, 0.30),
    # Accessories - 450 .. 6,500
    _p("Braided USB-C Cable 1.5m", "Accessories", 499, 0.45, 1.60),
    _p("Laptop Sleeve 14-inch", "Accessories", 1299, 0.49, 1.00),
    _p("Silent Mouse Pro", "Accessories", 1499, 0.50, 1.10),
    _p("Aluminium Laptop Stand", "Accessories", 1899, 0.52, 0.80),
    _p("65W GaN Charger", "Accessories", 2199, 0.53, 1.30),
    _p("15,000mAh Power Bank", "Accessories", 2499, 0.55, 1.20),
    _p("7-in-1 USB-C Hub", "Accessories", 3299, 0.57, 0.70),
    _p("Mechanical Keyboard TKL", "Accessories", 5499, 0.61, 0.50),
    # Home Tech - 2,500 .. 45,000
    _p("SmartBulb Wi-Fi 9W 2-pack", "Home Tech", 2599, 0.54, 1.10),
    _p("SmartPlug 16A 2-pack", "Home Tech", 2899, 0.56, 1.00),
    _p("SmartCam 2K Indoor", "Home Tech", 4499, 0.60, 0.90),
    _p("SmartCam 2K Outdoor", "Home Tech", 6999, 0.63, 0.60),
    _p("SmartLock Touch Pro", "Home Tech", 12999, 0.67, 0.40),
    _p("AirPurify 320", "Home Tech", 18999, 0.70, 0.35),
    _p("RoboVac M3 Sweep", "Home Tech", 24999, 0.72, 0.45),
    _p("RoboVac M3 Sweep+Mop", "Home Tech", 32999, 0.735, 0.30),
    _p("InverterCool 1.5T Split AC", "Home Tech", 44999, 0.755, 0.25),
]

FIRST_NAMES = (
    "Aarav", "Vivaan", "Aditya", "Vihaan", "Arjun", "Sai", "Reyansh", "Krishna",
    "Ishaan", "Rohan", "Kabir", "Ananya", "Diya", "Aadhya", "Meera", "Saanvi",
    "Anika", "Riya", "Isha", "Nisha", "Pooja", "Sneha", "Kavya", "Priya",
    "Rahul", "Karthik", "Nikhil", "Vikram", "Siddharth", "Manish", "Rohit", "Amit",
    "Suresh", "Ramesh", "Anil", "Deepak", "Sandeep", "Rakesh", "Vijay", "Ajay",
    "Harish", "Sathish", "Prakash", "Ganesh", "Mohan", "Naveen", "Praveen", "Dinesh",
    "Fatima", "Ayesha", "Zoya", "Imran", "Sana", "Rehan", "Tanvi", "Aditi",
    "Shreya", "Neha", "Divya", "Lakshmi", "Asha", "Bhavna", "Chirag", "Yash",
    "Tanya", "Simran", "Gaurav", "Nitin",
)

LAST_NAMES = (
    "Sharma", "Verma", "Gupta", "Iyer", "Reddy", "Nair", "Menon", "Pillai",
    "Rao", "Naidu", "Chowdhury", "Banerjee", "Mukherjee", "Das", "Bose", "Sen",
    "Patel", "Shah", "Mehta", "Desai", "Joshi", "Kulkarni", "Deshpande", "Kulkarni",
    "Singh", "Kaur", "Gill", "Sandhu", "Bhatia", "Chopra", "Malhotra", "Kapoor",
    "Khan", "Ansari", "Sheikh", "Syed", "Yadav", "Pandey", "Tiwari", "Mishra",
    "Agarwal", "Jain", "Bansal", "Gowda", "Hegde", "Kamath", "Shetty", "Prabhu",
)


def _weighted(rng: random.Random, weights: dict) -> str:
    """Draw one key from a ``{label: probability}`` mapping."""
    return rng.choices(list(weights), weights=list(weights.values()), k=1)[0]


def _date_range(start: date, end: date):
    """Yield every calendar day from ``start`` to ``end`` inclusive."""
    day = start
    while day <= end:
        yield day
        day += timedelta(days=1)


def _is_festive(day: date) -> float:
    """Extra discount fraction for a day inside a sale / festive window."""
    for start, end, _mult, disc in SEASONAL_EVENTS:
        if start <= day <= end:
            return disc
    return 0.0


def _event_multiplier(day: date) -> float:
    """Order-volume multiplier for a day inside a sale / festive window."""
    for start, end, mult, _disc in SEASONAL_EVENTS:
        if start <= day <= end:
            return mult
    return 1.0


def _price_index(day: date) -> float:
    """Slow catalogue price drift: 1.0 on 2024-01-01 down to ~0.982 at the end."""
    span = (END - START).days
    return 1.0 - (1.0 - PRICE_END_INDEX) * ((day - START).days / span)


def _base_weight(day: date) -> float:
    """Unnormalised order volume for one calendar day."""
    weight = MONTH_SEASON[day.month] * WEEKDAY_SEASON[day.weekday()]
    weight *= 1.0 + TREND_WITHIN_YEAR * ((day.timetuple().tm_yday - 1) / 365.0)
    weight *= _event_multiplier(day)
    if day.month == 1 and day.day <= 3:  # the dead week after New Year
        weight *= 0.85
    if day.month == 2 and day.day >= 27:  # month-end lull before Q4 push
        weight *= 0.92
    return weight


def _day_weights() -> tuple[list[date], list[float]]:
    """Return every day plus its weight, normalised so 2025 volume = ``VOLUME_YOY``."""
    days = list(_date_range(START, END))
    raw = {day: _base_weight(day) for day in days}
    total_2024 = sum(v for d, v in raw.items() if d.year == 2024)
    total_2025 = sum(v for d, v in raw.items() if d.year == 2025)
    scale_2025 = VOLUME_YOY * total_2024 / total_2025
    weights = [raw[d] * (scale_2025 if d.year == 2025 else 1.0) for d in days]
    return days, weights


def _build_customers(rng: random.Random) -> list[dict]:
    """Create 900 named customers with a home region and a habitual segment."""
    combos = [(f"{first} {last}",) for first in FIRST_NAMES for last in LAST_NAMES]
    names = rng.sample([c[0] for c in combos], 900)
    customers = []
    for index, name in enumerate(names, start=1):
        customers.append(
            {
                "id": f"C-{index:04d}",
                "name": name,
                "region": _weighted(rng, REGION_MIX),
                "segment": _weighted(rng, SEGMENT_MIX),
            }
        )
    return customers


def _order_counts(rng: random.Random, n_customers: int, total_orders: int) -> list[int]:
    """Split ``total_orders`` across customers on a power law (a few whales, many light)."""
    raw = [min(rng.paretovariate(1.18) - 1.0, 48.0) for _ in range(n_customers)]
    raw_sum = sum(raw) or 1.0
    counts = [max(1, int(round(total_orders * value / raw_sum))) for value in raw]
    delta = total_orders - sum(counts)
    heaviest = sorted(range(n_customers), key=lambda i: raw[i], reverse=True)
    cursor = 0
    while delta != 0:
        idx = heaviest[cursor % n_customers]
        step = 1 if delta > 0 else -1
        if counts[idx] + step >= 1:
            counts[idx] += step
            delta -= step
        cursor += 1
    return counts


def _product_weights(year: int) -> list[tuple[dict, float]]:
    """Per-product popularity weight for ``year``, blended with the category trend."""
    weighted = []
    for product in PRODUCTS:
        category_weight = CATEGORY_MIX[product["category"]]
        if year == 2025:
            category_weight *= CATEGORY_TREND_2025[product["category"]]
        weighted.append((product, category_weight * product["weight"]))
    return weighted


def _quota_products(rng: random.Random, n_orders: int, year: int) -> list[dict]:
    """Hand out exactly ``n_orders`` product picks for one year.

    Independent draws look organic but let a handful of expensive SKUs swing the
    average order value by several percent, which turns the year-over-year story
    into a coin flip.  Largest-remainder apportionment holds the yearly mix on
    target while the shuffled result keeps the timeline looking random.
    """
    weighted = _product_weights(year)
    total = sum(weight for _, weight in weighted)
    exact = [n_orders * weight / total for _, weight in weighted]
    counts = [int(value) for value in exact]
    remainder = n_orders - sum(counts)
    ranking = sorted(range(len(exact)), key=lambda i: exact[i] - counts[i], reverse=True)
    for index in ranking[:remainder]:
        counts[index] += 1
    picks = [product for (product, _), count in zip(weighted, counts) for _ in range(count)]
    rng.shuffle(picks)
    return picks


def _build_frame(seed: int = SEED) -> pd.DataFrame:
    """Build the full sample dataset as a DataFrame in ``CSV_COLUMNS`` order."""
    rng = random.Random(seed)
    days, day_weights = _day_weights()
    order_days = sorted(rng.choices(days, weights=day_weights, k=TOTAL_ORDERS))

    customers = _build_customers(rng)
    counts = _order_counts(rng, len(customers), TOTAL_ORDERS)
    customer_pool = [idx for idx, count in enumerate(counts) for _ in range(count)]
    rng.shuffle(customer_pool)
    assert len(customer_pool) == TOTAL_ORDERS

    dated_products = []
    for year in (2024, 2025):
        year_days = [day for day in order_days if day.year == year]
        dated_products.extend(zip(year_days, _quota_products(rng, len(year_days), year)))
    assert len(dated_products) == TOTAL_ORDERS

    rows: list[dict] = []
    sequence = {2024: 0, 2025: 0}

    for (day, product), customer_index in zip(dated_products, customer_pool):
        customer = customers[customer_index]
        segment = customer["segment"] if rng.random() < 0.86 else _weighted(rng, SEGMENT_MIX)

        category = product["category"]
        unit_price = round(product["price"] * _price_index(day), 2)

        channel = _weighted(rng, CHANNEL_BY_SEGMENT[segment])

        unit_choices, unit_weights = UNITS_BY_SEGMENT[segment]
        quantity = rng.choices(unit_choices, weights=unit_weights, k=1)[0]

        festive = _is_festive(day) + (0.03 if day.month in (10, 11, 12) else 0.0)
        if product["cost_ratio"] >= CLEARANCE_MIN_COST_RATIO and rng.random() < CLEARANCE_RATE:
            discount = rng.uniform(0.30, 0.35)  # clearance: premium stock, thin margin
        elif rng.random() < 0.07:  # orders that close at full price
            discount = 0.0
        else:
            low, mode, high = DISCOUNT_BANDS[category]
            discount = rng.triangular(low, mode, high) + festive
        discount = round(min(discount, 0.35), 2)

        cost_ratio = min(max(product["cost_ratio"] + rng.gauss(0.0, 0.012), 0.42), 0.82)
        unit_cost = round(product["price"] * cost_ratio, 2)

        revenue = round(quantity * unit_price * (1.0 - discount), 2)
        cost = round(quantity * unit_cost, 2)
        profit = round(revenue - cost, 2)

        sequence[day.year] += 1
        rows.append(
            {
                "Order Date": day.isoformat(),
                "Order ID": f"ORD-{day.year}-{sequence[day.year]:05d}",
                "Customer ID": customer["id"],
                "Customer Name": "" if rng.random() < 0.015 else customer["name"],
                "Product": product["name"],
                "Category": category,
                "Region": (
                    customer["region"] if rng.random() < 0.78 else _weighted(rng, REGION_MIX)
                ),
                "Channel": channel,
                "Segment": "" if rng.random() < 0.010 else segment,
                "Qty": quantity,
                "Unit Price": unit_price,
                "Discount": discount,
                "Revenue": revenue,
                "Cost": cost,
                "Profit": profit,
            }
        )

    return pd.DataFrame(rows, columns=CSV_COLUMNS)


def _style_workbook(path: Path) -> None:
    """Bold + frozen header, sane column widths and Indian-rupee number formats."""
    from openpyxl import load_workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    workbook = load_workbook(path)
    sheet = workbook["Sales"]

    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill("solid", fgColor="1F3A5F")
    for cell in sheet[1]:
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center", vertical="center")

    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions

    widths = {
        "Order Date": 12,
        "Order ID": 15,
        "Customer ID": 13,
        "Customer Name": 21,
        "Product": 28,
        "Category": 13,
        "Region": 10,
        "Channel": 12,
        "Segment": 12,
        "Qty": 6,
        "Unit Price": 13,
        "Discount": 10,
        "Revenue": 15,
        "Cost": 14,
        "Profit": 14,
    }
    formats = {
        "Unit Price": '"₹"#,##0.00',
        "Revenue": '"₹"#,##0.00',
        "Cost": '"₹"#,##0.00',
        "Profit": '"₹"#,##0.00',
        "Discount": "0.0%",
        "Qty": "0",
    }
    letters = {}
    for index, name in enumerate(CSV_COLUMNS, start=1):
        letters[name] = get_column_letter(index)
        sheet.column_dimensions[letters[name]].width = widths[name]

    for name, number_format in formats.items():
        column = letters[name]
        for (cell,) in sheet[f"{column}2:{column}{sheet.max_row}"]:
            cell.number_format = number_format

    workbook.save(path)


def _summarise(frame: pd.DataFrame) -> dict:
    """Headline numbers the orchestrator can sanity-check at a glance."""
    revenue = float(frame["Revenue"].sum())
    profit = float(frame["Profit"].sum())
    by_year = frame.groupby(frame["Order Date"].str[:4])["Revenue"].sum()
    top = (
        frame.groupby("Product")["Revenue"]
        .sum()
        .sort_values(ascending=False)
        .head(5)
        .round(2)
    )
    return {
        "rows": int(len(frame)),
        "date_min": str(frame["Order Date"].min()),
        "date_max": str(frame["Order Date"].max()),
        "revenue": round(revenue, 2),
        "profit": round(profit, 2),
        "margin": round(profit / revenue, 4) if revenue else 0.0,
        "units": int(frame["Qty"].sum()),
        "orders": int(frame["Order ID"].nunique()),
        "customers": int(frame["Customer ID"].nunique()),
        "products": int(frame["Product"].nunique()),
        "avg_order_value": round(revenue / len(frame), 2),
        "revenue_2024": round(float(by_year.get("2024", 0.0)), 2),
        "revenue_2025": round(float(by_year.get("2025", 0.0)), 2),
        "yoy_pct": round((float(by_year.get("2025", 0.0)) / float(by_year.get("2024", 1.0)) - 1.0) * 100, 2),
        "top_products": [(product, float(value)) for product, value in top.items()],
    }


def generate(out_dir: Path | None = None) -> dict:
    """Write the CSV + XLSX pair into ``out_dir`` and return a summary dict."""
    target = Path(out_dir) if out_dir is not None else SAMPLE_DIR
    target.mkdir(parents=True, exist_ok=True)
    csv_path = target / "sales_2024_2025.csv"
    xlsx_path = target / "sales_2024_2025.xlsx"

    frame = _build_frame()

    frame.to_csv(
        csv_path,
        index=False,
        encoding="utf-8-sig",
        lineterminator="\n",
        float_format="%.2f",
    )
    frame.to_excel(xlsx_path, sheet_name="Sales", index=False)
    _style_workbook(xlsx_path)

    summary = _summarise(frame)
    summary["csv_path"] = str(csv_path)
    summary["xlsx_path"] = str(xlsx_path)
    summary["csv_bytes"] = csv_path.stat().st_size
    summary["xlsx_bytes"] = xlsx_path.stat().st_size
    return summary


def main() -> None:
    """Generate the dataset into ``data/sample`` and print a readable summary."""
    summary = generate()
    print(f"Wrote {summary['csv_path']} ({summary['csv_bytes'] / 1024:.0f} KB)")
    print(f"Wrote {summary['xlsx_path']} ({summary['xlsx_bytes'] / 1024:.0f} KB)")
    print(f"  rows        : {summary['rows']:,}")
    print(f"  date range  : {summary['date_min']} .. {summary['date_max']}")
    print(f"  customers   : {summary['customers']:,} across {summary['products']} products")
    print(f"  units       : {summary['units']:,}")
    print(f"  revenue     : {CURRENCY} {summary['revenue']:,.2f}")
    print(f"  profit      : {CURRENCY} {summary['profit']:,.2f}")
    print(f"  margin      : {summary['margin'] * 100:.2f}%")
    print(f"  avg order   : {CURRENCY} {summary['avg_order_value']:,.2f}")
    print(
        "  YoY         : "
        f"2024 {CURRENCY} {summary['revenue_2024']:,.0f} -> "
        f"2025 {CURRENCY} {summary['revenue_2025']:,.0f} "
        f"({summary['yoy_pct']:+.2f}%)"
    )
    print("  top products by revenue:")
    for rank, (product, value) in enumerate(summary["top_products"], start=1):
        print(f"    {rank}. {product:<28} {CURRENCY} {value:,.2f}")


if __name__ == "__main__":
    main()
