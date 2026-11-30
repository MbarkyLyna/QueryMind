"""Create a small demo SQLite database (fake data, fixed seed)."""
import random
import sqlite3
import sys
from pathlib import Path

DB_PATH = Path(sys.argv[1] if len(sys.argv) > 1 else "data/demo.db")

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

FIRST = ["Amine", "Sarra", "Youssef", "Ines", "Karim", "Nour", "Mehdi", "Salma", "Walid", "Rim",
         "Omar", "Yasmine", "Hatem", "Lina", "Firas", "Maya", "Sami", "Dorra", "Anis", "Leila"]
LAST = ["Ben Ali", "Trabelsi", "Gharbi", "Jlassi", "Mansouri", "Khelifi", "Bouazizi", "Haddad",
        "Sassi", "Mejri"]
COUNTRIES = ["Tunisia", "France", "Germany", "Italy", "Canada", "Japan"]
CATEGORIES = {
    "Laptop": 900, "Phone": 600, "Tablet": 400, "Headphones": 120,
    "Keyboard": 60, "Monitor": 250, "Webcam": 80, "Router": 90,
}
STATUSES = ["pending", "shipped", "delivered", "cancelled"]
DEPARTMENTS = ["Sales", "Support", "Engineering", "Finance"]


def main() -> None:
    random.seed(42)
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    if DB_PATH.exists():
        DB_PATH.unlink()

    conn = sqlite3.connect(DB_PATH)
    conn.executescript(SCHEMA)

    for i in range(1, 61):
        name = f"{random.choice(FIRST)} {random.choice(LAST)}"
        conn.execute(
            "INSERT INTO customers VALUES (?, ?, ?, ?, ?)",
            (i, name, f"user{i}@example.com", random.choice(COUNTRIES),
             f"2024-{random.randint(1, 12):02d}-{random.randint(1, 28):02d}"),
        )

    for i, (category, base) in enumerate(CATEGORIES.items(), start=1):
        conn.execute(
            "INSERT INTO products VALUES (?, ?, ?, ?)",
            (i, f"{category} Pro", category, round(base * random.uniform(0.9, 1.3), 2)),
        )

    item_id = 1
    for order_id in range(1, 301):
        conn.execute(
            "INSERT INTO orders VALUES (?, ?, ?, ?)",
            (order_id, random.randint(1, 60),
             f"2025-{random.randint(1, 12):02d}-{random.randint(1, 28):02d}",
             random.choice(STATUSES)),
        )
        for _ in range(random.randint(1, 3)):
            conn.execute(
                "INSERT INTO order_items VALUES (?, ?, ?, ?)",
                (item_id, order_id, random.randint(1, len(CATEGORIES)), random.randint(1, 4)),
            )
            item_id += 1

    for i in range(1, 9):
        conn.execute(
            "INSERT INTO employees VALUES (?, ?, ?, ?)",
            (i, f"{random.choice(FIRST)} {random.choice(LAST)}", random.choice(DEPARTMENTS),
             round(random.uniform(1800, 6500), 2)),
        )

    conn.commit()
    conn.close()
    print(f"Demo database created at {DB_PATH}")


if __name__ == "__main__":
    main()
