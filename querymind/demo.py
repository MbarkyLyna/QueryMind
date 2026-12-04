"""Demo SQLite database with fake data.

Generation uses its own tiny PRNG (not `random`) so the data, and therefore the
gold answers of the evaluation set, are identical on every Python version.
"""

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE customers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    country TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE products (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    price REAL NOT NULL
);

CREATE TABLE orders (
    id INTEGER PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    order_date TEXT NOT NULL,
    status TEXT NOT NULL
);

CREATE TABLE order_items (
    id INTEGER PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    quantity INTEGER NOT NULL
);

CREATE TABLE employees (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    department TEXT NOT NULL,
    salary REAL NOT NULL
);
"""

FIRST = [
    "Amine",
    "Sarra",
    "Youssef",
    "Ines",
    "Karim",
    "Nour",
    "Mehdi",
    "Salma",
    "Walid",
    "Rim",
    "Omar",
    "Yasmine",
    "Hatem",
    "Lina",
    "Firas",
    "Maya",
    "Sami",
    "Dorra",
    "Anis",
    "Leila",
]
LAST = [
    "Ben Ali",
    "Trabelsi",
    "Gharbi",
    "Jlassi",
    "Mansouri",
    "Khelifi",
    "Bouazizi",
    "Haddad",
    "Sassi",
    "Mejri",
]
COUNTRIES = ["Tunisia", "France", "Germany", "Italy", "Canada", "Japan"]
CATEGORIES = {
    "Laptop": 900,
    "Phone": 600,
    "Tablet": 400,
    "Headphones": 120,
    "Keyboard": 60,
    "Monitor": 250,
    "Webcam": 80,
    "Router": 90,
}
STATUSES = ["pending", "shipped", "delivered", "cancelled"]
DEPARTMENTS = ["Sales", "Support", "Engineering", "Finance"]


class _Rng:
    """SplitMix64: small, fast, fully deterministic."""

    def __init__(self, seed: int) -> None:
        self.state = seed & 0xFFFFFFFFFFFFFFFF

    def _next(self) -> int:
        self.state = (self.state + 0x9E3779B97F4A7C15) & 0xFFFFFFFFFFFFFFFF
        z = self.state
        z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & 0xFFFFFFFFFFFFFFFF
        z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & 0xFFFFFFFFFFFFFFFF
        return z ^ (z >> 31)

    def randint(self, a: int, b: int) -> int:
        return a + self._next() % (b - a + 1)

    def choice(self, seq):
        return seq[self._next() % len(seq)]

    def uniform(self, a: float, b: float) -> float:
        return a + (b - a) * (self._next() / 2**64)


def create_demo_db(path: str | Path, seed: int = 42) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    rng = _Rng(seed)

    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)

    for i in range(1, 61):
        name = f"{rng.choice(FIRST)} {rng.choice(LAST)}"
        conn.execute(
            "INSERT INTO customers VALUES (?, ?, ?, ?, ?)",
            (
                i,
                name,
                f"user{i}@example.com",
                rng.choice(COUNTRIES),
                f"2024-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}",
            ),
        )

    for i, (category, base) in enumerate(CATEGORIES.items(), start=1):
        conn.execute(
            "INSERT INTO products VALUES (?, ?, ?, ?)",
            (i, f"{category} Pro", category, round(base * rng.uniform(0.9, 1.3), 2)),
        )

    item_id = 1
    for order_id in range(1, 301):
        conn.execute(
            "INSERT INTO orders VALUES (?, ?, ?, ?)",
            (
                order_id,
                rng.randint(1, 60),
                f"2025-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}",
                rng.choice(STATUSES),
            ),
        )
        for _ in range(rng.randint(1, 3)):
            conn.execute(
                "INSERT INTO order_items VALUES (?, ?, ?, ?)",
                (item_id, order_id, rng.randint(1, len(CATEGORIES)), rng.randint(1, 4)),
            )
            item_id += 1

    for i in range(1, 9):
        conn.execute(
            "INSERT INTO employees VALUES (?, ?, ?, ?)",
            (
                i,
                f"{rng.choice(FIRST)} {rng.choice(LAST)}",
                rng.choice(DEPARTMENTS),
                round(rng.uniform(1800, 6500), 2),
            ),
        )

    conn.commit()
    conn.close()
    return path
