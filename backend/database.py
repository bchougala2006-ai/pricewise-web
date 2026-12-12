import base64
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

DATABASE_PATH = Path(
    os.environ.get(
        "PRICEWISE_DATABASE_PATH",
        str(Path(__file__).with_name("price_cache.db")),
    )
).expanduser()
PRODUCT_IMAGE_CACHE_VERSION = "2"
CATEGORY_PRODUCT_CACHE_VERSION = "1"
PASSWORD_HASH_ITERATIONS = 600_000


def normalize_search_query(query: str) -> str:
    return " ".join(query.split()).casefold()


def _connect() -> sqlite3.Connection:
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(DATABASE_PATH), timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


@contextmanager
def _connection() -> Iterator[sqlite3.Connection]:
    connection = _connect()
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def _column_names(connection: sqlite3.Connection, table: str) -> set:
    return {
        row["name"] for row in connection.execute("PRAGMA table_info({})".format(table))
    }


def _create_tracked_deals_table(
    connection: sqlite3.Connection, table: str = "tracked_deals"
) -> None:
    connection.execute(
        """
        CREATE TABLE {} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
            query TEXT NOT NULL,
            title TEXT NOT NULL,
            price REAL NOT NULL CHECK (price > 0),
            target_price REAL NOT NULL CHECK (target_price > 0),
            store TEXT NOT NULL,
            link TEXT NOT NULL DEFAULT '',
            image TEXT NOT NULL DEFAULT '',
            rating REAL,
            tracked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """.format(table)
    )


def _create_recent_searches_table(
    connection: sqlite3.Connection, table: str = "recent_searches"
) -> None:
    connection.execute(
        """
        CREATE TABLE {} (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
            query_key TEXT NOT NULL,
            query TEXT NOT NULL,
            category TEXT NOT NULL,
            title TEXT,
            image TEXT,
            lowest_price REAL,
            store TEXT,
            searched_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
        """.format(table)
    )


def initialize_database() -> None:
    with _connection() as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT NOT NULL COLLATE NOCASE UNIQUE,
                password_hash TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS auth_sessions (
                token_hash TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                created_at REAL NOT NULL,
                expires_at REAL NOT NULL
            )
            """
        )
        connection.execute("CREATE INDEX IF NOT EXISTS auth_sessions_expiry ON auth_sessions (expires_at)")
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS tracked_deals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
                query TEXT NOT NULL,
                title TEXT NOT NULL,
                price REAL NOT NULL CHECK (price > 0),
                target_price REAL NOT NULL CHECK (target_price > 0),
                store TEXT NOT NULL,
                link TEXT NOT NULL DEFAULT '',
                image TEXT NOT NULL DEFAULT '',
                rating REAL,
                tracked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        tracked_columns = _column_names(connection, "tracked_deals")
        if "user_id" not in tracked_columns or "target_price" not in tracked_columns:
            connection.execute("ALTER TABLE tracked_deals RENAME TO tracked_deals_legacy")
            _create_tracked_deals_table(connection)
            legacy_columns = _column_names(connection, "tracked_deals_legacy")
            user_id_expr = "user_id" if "user_id" in legacy_columns else "NULL"
            target_price_expr = (
                "target_price" if "target_price" in legacy_columns else "price * 0.9"
            )
            connection.execute(
                """
                INSERT INTO tracked_deals (
                    id, user_id, query, title, price, target_price, store, link,
                    image, rating, tracked_at
                )
                SELECT id, {}, query, title, price, {}, store, link, image, rating, tracked_at
                FROM tracked_deals_legacy
                """.format(user_id_expr, target_price_expr)
            )
            connection.execute("DROP TABLE tracked_deals_legacy")
        connection.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS tracked_deals_owner_identity
            ON tracked_deals (
                COALESCE(user_id, 0), query, title, store, link
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS recent_searches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
                query_key TEXT NOT NULL,
                query TEXT NOT NULL,
                category TEXT NOT NULL,
                title TEXT,
                image TEXT,
                lowest_price REAL,
                store TEXT,
                searched_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        recent_columns = _column_names(connection, "recent_searches")
        if "user_id" not in recent_columns or "id" not in recent_columns:
            connection.execute("ALTER TABLE recent_searches RENAME TO recent_searches_legacy")
            _create_recent_searches_table(connection)
            legacy_columns = _column_names(connection, "recent_searches_legacy")
            optional_columns = ("title", "image", "lowest_price", "store")
            selected_columns = [
                column if column in legacy_columns else "NULL"
                for column in optional_columns
            ]
            searched_at_expr = (
                "searched_at" if "searched_at" in legacy_columns else "CURRENT_TIMESTAMP"
            )
            connection.execute(
                """
                INSERT INTO recent_searches (
                    query_key, query, category, title, image, lowest_price, store, searched_at
                )
                SELECT query_key, query, category, {}, {}, {}, {}, {}
                FROM recent_searches_legacy
                """.format(*(selected_columns + [searched_at_expr]))
            )
            connection.execute("DROP TABLE recent_searches_legacy")
        connection.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS recent_searches_owner_query
            ON recent_searches (COALESCE(user_id, 0), query_key)
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS price_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                query_key TEXT NOT NULL,
                query TEXT NOT NULL,
                price REAL NOT NULL CHECK (price > 0),
                recorded_date TEXT NOT NULL,
                observed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (query_key, recorded_date)
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS category_product_cache (
                category TEXT PRIMARY KEY,
                query TEXT NOT NULL,
                products_json TEXT NOT NULL,
                source TEXT NOT NULL,
                fetched_at REAL NOT NULL,
                attempted_at REAL NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS search_results_cache (
                query_key TEXT NOT NULL,
                category TEXT NOT NULL,
                results_json TEXT NOT NULL,
                fallback INTEGER NOT NULL DEFAULT 0,
                fetched_at REAL NOT NULL,
                PRIMARY KEY (query_key, category)
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS product_images (
                product_name_key TEXT PRIMARY KEY,
                product_name TEXT NOT NULL,
                image_url TEXT,
                matched_title TEXT,
                source TEXT NOT NULL,
                resolved_at REAL NOT NULL
            )
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS cache_metadata (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        image_cache_version = connection.execute(
            "SELECT value FROM cache_metadata WHERE key = 'product_image_cache_version'"
        ).fetchone()
        if image_cache_version is None or image_cache_version["value"] != PRODUCT_IMAGE_CACHE_VERSION:
            connection.execute("DELETE FROM product_images")
            connection.execute(
                """
                INSERT INTO cache_metadata (key, value)
                VALUES ('product_image_cache_version', ?)
                ON CONFLICT (key) DO UPDATE SET value = excluded.value
                """,
                (PRODUCT_IMAGE_CACHE_VERSION,),
            )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS discovered_products (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                product_title TEXT NOT NULL,
                normalized_query TEXT NOT NULL,
                category TEXT NOT NULL,
                lowest_price REAL NOT NULL CHECK (lowest_price > 0),
                store_name TEXT NOT NULL,
                image_url TEXT NOT NULL DEFAULT '',
                product_url TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                UNIQUE (
                    category,
                    normalized_query,
                    product_title,
                    store_name,
                    product_url
                )
            )
            """
        )
        connection.execute(
            """
            CREATE INDEX IF NOT EXISTS discovered_products_category_updated
            ON discovered_products (category, updated_at DESC)
            """
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS category_fetch_state (
                category TEXT PRIMARY KEY,
                next_page INTEGER NOT NULL DEFAULT 1,
                exhausted INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        category_cache_version = connection.execute(
            "SELECT value FROM cache_metadata WHERE key = 'category_product_cache_version'"
        ).fetchone()
        if (
            category_cache_version is None
            or category_cache_version["value"] != CATEGORY_PRODUCT_CACHE_VERSION
        ):
            connection.execute("DELETE FROM discovered_products")
            connection.execute("DELETE FROM category_product_cache")
            connection.execute("DELETE FROM category_fetch_state")
            connection.execute(
                """
                INSERT INTO cache_metadata (key, value)
                VALUES ('category_product_cache_version', ?)
                ON CONFLICT (key) DO UPDATE SET value = excluded.value
                """,
                (CATEGORY_PRODUCT_CACHE_VERSION,),
            )


def upsert_discovered_products(
    query: str, category: str, products: List[Dict[str, Any]]
) -> None:
    query_key = normalize_search_query(query)
    category_key = normalize_search_query(category)
    if not query_key or not category_key:
        return

    rows = []
    for product in products:
        title = str(product.get("title", "")).strip()
        store = str(product.get("store", "")).strip()
        image = str(product.get("image", "")).strip()
        link = str(product.get("link", "")).strip()
        try:
            price = float(product.get("price"))
        except (TypeError, ValueError):
            continue
        if not title or not store or price <= 0 or not math.isfinite(price):
            continue
        rows.append((title, query_key, category_key, price, store, image, link))

    if not rows:
        return

    initialize_database()
    with _connection() as connection:
        connection.executemany(
            """
            INSERT INTO discovered_products (
                product_title,
                normalized_query,
                category,
                lowest_price,
                store_name,
                image_url,
                product_url
            )
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (
                category,
                normalized_query,
                product_title,
                store_name,
                product_url
            ) DO UPDATE SET
                lowest_price = excluded.lowest_price,
                image_url = excluded.image_url,
                updated_at = CURRENT_TIMESTAMP
            """,
            rows,
        )


def list_discovered_products(
    category: str, limit: int = 8, offset: int = 0
) -> List[Dict[str, Any]]:
    category_key = normalize_search_query(category)
    bounded_limit = max(1, min(limit, 100))
    bounded_offset = max(0, offset)
    initialize_database()
    with _connection() as connection:
        rows = connection.execute(
            """
            WITH ranked_products AS (
                SELECT
                    product_title,
                    lowest_price,
                    store_name,
                    image_url,
                    product_url,
                    ROW_NUMBER() OVER (
                        PARTITION BY LOWER(product_title)
                        ORDER BY lowest_price ASC, updated_at DESC, id DESC
                    ) AS product_rank
                FROM discovered_products
                WHERE category = ?
            )
            SELECT product_title, lowest_price, store_name, image_url, product_url
            FROM ranked_products
            WHERE product_rank = 1
            ORDER BY lowest_price ASC, product_title COLLATE NOCASE
            LIMIT ? OFFSET ?
            """,
            (category_key, bounded_limit, bounded_offset),
        ).fetchall()

    products = []
    for row in rows:
        price = float(row["lowest_price"])
        products.append(
            {
                "title": row["product_title"],
                "price": price,
                "formatted_price": (
                    "₹{:,.0f}".format(price)
                    if price.is_integer()
                    else "₹{:,.2f}".format(price)
                ),
                "store": row["store_name"],
                "image": row["image_url"],
                "link": row["product_url"],
                "category": category_key,
            }
        )
    return products


def count_discovered_products(category: str) -> int:
    category_key = normalize_search_query(category)
    initialize_database()
    with _connection() as connection:
        row = connection.execute(
            """
            SELECT COUNT(DISTINCT LOWER(product_title)) AS product_count
            FROM discovered_products
            WHERE category = ?
            """,
            (category_key,),
        ).fetchone()
    return int(row["product_count"])


def search_discovered_products(
    query: str, category: str = "all", limit: int = 50
) -> List[Dict[str, Any]]:
    query_key = normalize_search_query(query)
    tokens = list(dict.fromkeys(re.findall(r"[a-z0-9]+", query_key)))
    if not tokens:
        return []

    match_conditions = []
    parameters = []
    for token in tokens:
        pattern = "%{}%".format(token)
        match_conditions.append(
            "(LOWER(product_title) LIKE ? OR normalized_query LIKE ? OR category LIKE ?)"
        )
        parameters.extend((pattern, pattern, pattern))

    category_key = normalize_search_query(category)
    bounded_limit = max(1, min(limit, 100))
    initialize_database()
    with _connection() as connection:
        rows = connection.execute(
            """
            SELECT product_title, lowest_price, store_name, image_url, product_url, category
            FROM discovered_products
            WHERE {}
            ORDER BY
                CASE WHEN normalized_query = ? THEN 0 ELSE 1 END,
                CASE WHEN category = ? THEN 0 ELSE 1 END,
                updated_at DESC,
                lowest_price ASC,
                id DESC
            LIMIT ?
            """.format(" OR ".join(match_conditions)),
            (*parameters, query_key, category_key, bounded_limit),
        ).fetchall()

    products = []
    for row in rows:
        price = float(row["lowest_price"])
        products.append(
            {
                "title": row["product_title"],
                "price": price,
                "formatted_price": (
                    "₹{:,.0f}".format(price)
                    if price.is_integer()
                    else "₹{:,.2f}".format(price)
                ),
                "store": row["store_name"],
                "image": row["image_url"],
                "link": row["product_url"],
                "category": row["category"],
            }
        )
    return products


def get_product_image(product_name: str) -> Optional[Dict[str, Any]]:
    product_key = normalize_search_query(product_name)
    if not product_key:
        return None

    initialize_database()
    with _connection() as connection:
        row = connection.execute(
            """
            SELECT product_name, image_url, matched_title, source, resolved_at
            FROM product_images
            WHERE product_name_key = ?
            """,
            (product_key,),
        ).fetchone()
    return dict(row) if row is not None else None


def cache_product_image(
    product_name: str,
    image_url: Optional[str],
    matched_title: Optional[str],
    source: str,
    resolved_at: Optional[float] = None,
) -> None:
    product_key = normalize_search_query(product_name)
    if not product_key:
        raise ValueError("Product name cannot be empty.")
    if image_url is not None and not image_url.strip():
        image_url = None

    cache_time = time.time() if resolved_at is None else resolved_at
    initialize_database()
    with _connection() as connection:
        connection.execute(
            """
            INSERT INTO product_images
                (product_name_key, product_name, image_url, matched_title, source, resolved_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT (product_name_key) DO UPDATE SET
                product_name = excluded.product_name,
                image_url = COALESCE(product_images.image_url, excluded.image_url),
                matched_title = COALESCE(product_images.matched_title, excluded.matched_title),
                source = CASE
                    WHEN product_images.image_url IS NULL THEN excluded.source
                    ELSE product_images.source
                END,
                resolved_at = CASE
                    WHEN product_images.image_url IS NULL THEN excluded.resolved_at
                    ELSE product_images.resolved_at
                END
            """,
            (
                product_key,
                product_name.strip(),
                image_url,
                matched_title.strip() if matched_title else None,
                source,
                cache_time,
            ),
        )


def get_search_results_cache(query: str, category: str) -> Optional[Dict[str, Any]]:
    initialize_database()
    with _connection() as connection:
        row = connection.execute(
            """
            SELECT results_json, fallback, fetched_at
            FROM search_results_cache
            WHERE query_key = ? AND category = ?
            """,
            (normalize_search_query(query), normalize_search_query(category)),
        ).fetchone()
    if row is None:
        return None

    results = json.loads(row["results_json"])
    if not isinstance(results, list) or not all(isinstance(item, dict) for item in results):
        raise RuntimeError("The cached search result data is malformed.")
    if not results:
        with _connection() as connection:
            connection.execute(
                """
                DELETE FROM search_results_cache
                WHERE query_key = ? AND category = ?
                """,
                (normalize_search_query(query), normalize_search_query(category)),
            )
        return None
    return {
        "results": results,
        "fallback": bool(row["fallback"]),
        "fetched_at": float(row["fetched_at"]),
    }


def purge_empty_search_results_cache() -> int:
    initialize_database()
    with _connection() as connection:
        rows = connection.execute(
            "SELECT query_key, category, results_json FROM search_results_cache"
        ).fetchall()
        empty_keys = []
        for row in rows:
            try:
                results = json.loads(row["results_json"])
            except (TypeError, ValueError):
                continue
            if isinstance(results, list) and not results:
                empty_keys.append((row["query_key"], row["category"]))
        if empty_keys:
            connection.executemany(
                """
                DELETE FROM search_results_cache
                WHERE query_key = ? AND category = ?
                """,
                empty_keys,
            )
    return len(empty_keys)


def cache_search_results(
    query: str,
    category: str,
    results: List[Dict[str, Any]],
    fallback: bool,
    fetched_at: Optional[float] = None,
) -> None:
    initialize_database()
    query_key = normalize_search_query(query)
    category_key = normalize_search_query(category)
    if not results:
        with _connection() as connection:
            connection.execute(
                """
                DELETE FROM search_results_cache
                WHERE query_key = ? AND category = ?
                """,
                (query_key, category_key),
            )
        return

    serialized_results = json.dumps(results, ensure_ascii=False, allow_nan=False)
    cache_time = time.time() if fetched_at is None else fetched_at
    with _connection() as connection:
        connection.execute(
            """
            INSERT INTO search_results_cache (query_key, category, results_json, fallback, fetched_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT (query_key, category) DO UPDATE SET
                results_json = excluded.results_json,
                fallback = excluded.fallback,
                fetched_at = excluded.fetched_at
            """,
            (
                query_key,
                category_key,
                serialized_results,
                int(fallback),
                cache_time,
            ),
        )


def get_category_product_cache(category: str) -> Optional[Dict[str, Any]]:
    initialize_database()
    with _connection() as connection:
        row = connection.execute(
            """
            SELECT category, query, products_json, source, fetched_at, attempted_at
            FROM category_product_cache
            WHERE category = ?
            """,
            (category,),
        ).fetchone()
    if row is None:
        return None

    products = json.loads(row["products_json"])
    if not isinstance(products, list) or not all(isinstance(item, dict) for item in products):
        raise RuntimeError("The cached category product data is malformed.")
    return {
        "category": row["category"],
        "query": row["query"],
        "products": products,
        "source": row["source"],
        "fetched_at": float(row["fetched_at"]),
        "attempted_at": float(row["attempted_at"]),
    }


def cache_category_products(
    category: str,
    query: str,
    products: List[Dict[str, Any]],
    source: str,
    fetched_at: Optional[float] = None,
    attempted_at: Optional[float] = None,
) -> None:
    if not products:
        raise ValueError("Category cache cannot be saved without products.")
    serialized_products = json.dumps(products, ensure_ascii=False, allow_nan=False)
    cache_time = time.time() if fetched_at is None else fetched_at
    attempt_time = cache_time if attempted_at is None else attempted_at
    initialize_database()
    with _connection() as connection:
        connection.execute(
            """
            INSERT INTO category_product_cache
                (category, query, products_json, source, fetched_at, attempted_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT (category) DO UPDATE SET
                query = excluded.query,
                products_json = excluded.products_json,
                source = excluded.source,
                fetched_at = excluded.fetched_at,
                attempted_at = excluded.attempted_at
            """,
            (
                category,
                query,
                serialized_products,
                source,
                cache_time,
                attempt_time,
            ),
        )


def mark_category_refresh_attempted(category: str, attempted_at: Optional[float] = None) -> None:
    attempt_time = time.time() if attempted_at is None else attempted_at
    initialize_database()
    with _connection() as connection:
        connection.execute(
            """
            UPDATE category_product_cache
            SET attempted_at = ?
            WHERE category = ?
            """,
            (attempt_time, category),
        )


def _row_to_dict(row: sqlite3.Row) -> Dict[str, Any]:
    result = dict(row)
    price = float(result["price"])
    result["price"] = price
    result["formatted_price"] = (
        "₹{:,.0f}".format(price) if price.is_integer() else "₹{:,.2f}".format(price)
    )
    target_price = result.get("target_price")
    if target_price is not None:
        target_price = float(target_price)
        result["target_price"] = target_price
        result["formatted_target_price"] = (
            "₹{:,.0f}".format(target_price)
            if target_price.is_integer()
            else "₹{:,.2f}".format(target_price)
        )
    return result


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, PASSWORD_HASH_ITERATIONS
    )
    return "pbkdf2_sha256${}${}${}".format(
        PASSWORD_HASH_ITERATIONS,
        base64.urlsafe_b64encode(salt).decode("ascii"),
        base64.urlsafe_b64encode(digest).decode("ascii"),
    )


def verify_password(password: str, password_hash: str) -> bool:
    try:
        algorithm, iterations_text, salt_text, digest_text = password_hash.split("$", 3)
        iterations = int(iterations_text)
        if algorithm != "pbkdf2_sha256" or not 100_000 <= iterations <= 2_000_000:
            return False
        salt = base64.urlsafe_b64decode(salt_text.encode("ascii"))
        expected_digest = base64.urlsafe_b64decode(digest_text.encode("ascii"))
    except (AttributeError, ValueError, UnicodeError):
        return False
    actual_digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt, iterations
    )
    return hmac.compare_digest(actual_digest, expected_digest)


def create_user(name: str, email: str, password_hash: str) -> Dict[str, Any]:
    initialize_database()
    try:
        with _connection() as connection:
            cursor = connection.execute(
                "INSERT INTO users (name, email, password_hash) VALUES (?, ?, ?)",
                (name.strip(), email.strip().casefold(), password_hash),
            )
            row = connection.execute(
                "SELECT id, name, email, created_at FROM users WHERE id = ?",
                (cursor.lastrowid,),
            ).fetchone()
    except sqlite3.IntegrityError as error:
        raise ValueError("An account with that email already exists.") from error
    if row is None:
        raise RuntimeError("The user account could not be created.")
    return dict(row)


def get_user_by_email(email: str) -> Optional[Dict[str, Any]]:
    initialize_database()
    with _connection() as connection:
        row = connection.execute(
            "SELECT id, name, email, password_hash FROM users WHERE email = ?",
            (email.strip().casefold(),),
        ).fetchone()
    return dict(row) if row is not None else None


def get_user_by_id(user_id: int) -> Optional[Dict[str, Any]]:
    initialize_database()
    with _connection() as connection:
        row = connection.execute(
            "SELECT id, name, email FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    return dict(row) if row is not None else None


def create_auth_session(
    token_hash: str, user_id: int, created_at: float, expires_at: float
) -> None:
    initialize_database()
    with _connection() as connection:
        connection.execute(
            """
            DELETE FROM auth_sessions
            WHERE expires_at <= ?
            """,
            (created_at,),
        )
        connection.execute(
            """
            INSERT INTO auth_sessions (token_hash, user_id, created_at, expires_at)
            VALUES (?, ?, ?, ?)
            """,
            (token_hash, user_id, created_at, expires_at),
        )


def get_user_for_session(token_hash: str, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    current_time = time.time() if now is None else now
    initialize_database()
    with _connection() as connection:
        row = connection.execute(
            """
            SELECT users.id, users.name, users.email
            FROM auth_sessions
            JOIN users ON users.id = auth_sessions.user_id
            WHERE auth_sessions.token_hash = ? AND auth_sessions.expires_at > ?
            """,
            (token_hash, current_time),
        ).fetchone()
        connection.execute(
            "DELETE FROM auth_sessions WHERE expires_at <= ?",
            (current_time,),
        )
    return dict(row) if row is not None else None


def delete_auth_session(token_hash: str) -> None:
    initialize_database()
    with _connection() as connection:
        connection.execute(
            "DELETE FROM auth_sessions WHERE token_hash = ?", (token_hash,)
        )


def get_category_fetch_state(
    category: str, initial_page: int = 1
) -> Dict[str, Any]:
    category_key = normalize_search_query(category)
    initialize_database()
    with _connection() as connection:
        connection.execute(
            """
            INSERT INTO category_fetch_state (category, next_page)
            VALUES (?, ?)
            ON CONFLICT (category) DO NOTHING
            """,
            (category_key, initial_page),
        )
        row = connection.execute(
            """
            SELECT next_page, exhausted
            FROM category_fetch_state
            WHERE category = ?
            """,
            (category_key,),
        ).fetchone()
    return {"next_page": int(row["next_page"]), "exhausted": bool(row["exhausted"])}


def set_category_fetch_state(
    category: str, next_page: int, exhausted: bool
) -> None:
    category_key = normalize_search_query(category)
    initialize_database()
    with _connection() as connection:
        connection.execute(
            """
            INSERT INTO category_fetch_state (category, next_page, exhausted)
            VALUES (?, ?, ?)
            ON CONFLICT (category) DO UPDATE SET
                next_page = excluded.next_page,
                exhausted = excluded.exhausted
            """,
            (category_key, next_page, int(exhausted)),
        )


def list_tracked_deals(user_id: Optional[int] = None) -> List[Dict[str, Any]]:
    initialize_database()
    with _connection() as connection:
        rows = connection.execute(
            """
            SELECT * FROM tracked_deals
            WHERE user_id IS ?
            ORDER BY tracked_at DESC, id DESC
            """,
            (user_id,),
        ).fetchall()
    return [_row_to_dict(row) for row in rows]


def save_tracked_deal(
    deal: Dict[str, Any], user_id: Optional[int] = None
) -> Tuple[Dict[str, Any], bool]:
    initialize_database()
    identity = (
        user_id,
        deal["query"],
        deal["title"],
        deal["store"],
        deal.get("link", ""),
    )
    with _connection() as connection:
        existing = connection.execute(
            """
            SELECT id FROM tracked_deals
            WHERE user_id IS ? AND query = ? AND title = ? AND store = ? AND link = ?
            """,
            identity,
        ).fetchone()
        if existing is None:
            connection.execute(
                """
                INSERT INTO tracked_deals (
                    user_id, query, title, price, target_price, store, link, image, rating
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    user_id,
                    deal["query"],
                    deal["title"],
                    deal["price"],
                    deal["target_price"],
                    deal["store"],
                    deal.get("link", ""),
                    deal.get("image", ""),
                    deal.get("rating"),
                ),
            )
        else:
            connection.execute(
                """
                UPDATE tracked_deals
                SET price = ?, target_price = ?, image = ?, rating = ?,
                    tracked_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                (
                    deal["price"],
                    deal["target_price"],
                    deal.get("image", ""),
                    deal.get("rating"),
                    existing["id"],
                ),
            )
        row = connection.execute(
            """
            SELECT * FROM tracked_deals
            WHERE user_id IS ? AND query = ? AND title = ? AND store = ? AND link = ?
            """,
            identity,
        ).fetchone()
    if row is None:
        raise RuntimeError("The tracked deal could not be saved.")
    return _row_to_dict(row), existing is None


def delete_tracked_deal(deal_id: int, user_id: Optional[int] = None) -> bool:
    initialize_database()
    with _connection() as connection:
        cursor = connection.execute(
            "DELETE FROM tracked_deals WHERE id = ? AND user_id IS ?",
            (deal_id, user_id),
        )
        return cursor.rowcount > 0


def update_tracked_deal_target(
    deal_id: int, target_price: float, user_id: Optional[int] = None
) -> bool:
    if not math.isfinite(target_price) or target_price <= 0:
        raise ValueError("Target price must be a positive finite number.")
    initialize_database()
    with _connection() as connection:
        cursor = connection.execute(
            """
            UPDATE tracked_deals
            SET target_price = ?
            WHERE id = ? AND user_id IS ?
            """,
            (target_price, deal_id, user_id),
        )
        return cursor.rowcount > 0


def record_recent_search(
    query: str,
    category: str,
    results: List[Dict[str, Any]],
    user_id: Optional[int] = None,
) -> None:
    initialize_database()
    query = normalize_search_query(query)
    category = normalize_search_query(category)
    query_key = query
    valid_results = [
        item
        for item in results
        if isinstance(item.get("price"), (int, float)) and float(item["price"]) > 0
    ]
    lowest = min(valid_results, key=lambda item: float(item["price"])) if valid_results else None
    values = (
        query,
        category,
        lowest.get("title") if lowest else None,
        lowest.get("image") if lowest else None,
        float(lowest["price"]) if lowest else None,
        lowest.get("store") if lowest else None,
    )
    with _connection() as connection:
        existing = connection.execute(
            """
            SELECT id FROM recent_searches
            WHERE user_id IS ? AND query_key = ?
            """,
            (user_id, query_key),
        ).fetchone()
        if existing is None:
            connection.execute(
                """
                INSERT INTO recent_searches (
                    user_id, query_key, query, category, title, image, lowest_price, store
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (user_id, query_key) + values,
            )
        else:
            connection.execute(
                """
                UPDATE recent_searches
                SET query = ?, category = ?, title = COALESCE(?, title),
                    image = COALESCE(?, image), lowest_price = COALESCE(?, lowest_price),
                    store = COALESCE(?, store), searched_at = CURRENT_TIMESTAMP
                WHERE id = ?
                """,
                values + (existing["id"],),
            )


def list_recent_searches(
    limit: int = 10, user_id: Optional[int] = None
) -> List[Dict[str, Any]]:
    initialize_database()
    bounded_limit = max(1, min(limit, 50))
    with _connection() as connection:
        rows = connection.execute(
            """
            SELECT query, category, searched_at, title, image, lowest_price, store
            FROM recent_searches
            WHERE user_id IS ?
            ORDER BY searched_at DESC, query COLLATE NOCASE
            LIMIT ?
            """,
            (user_id, bounded_limit),
        ).fetchall()
    results = []
    for row in rows:
        result = dict(row)
        price = result.get("lowest_price")
        if price is not None:
            price = float(price)
            result["lowest_price"] = price
            result["formatted_price"] = (
                "₹{:,.0f}".format(price)
                if price.is_integer()
                else "₹{:,.2f}".format(price)
            )
        else:
            result["formatted_price"] = None
        results.append(result)
    return results


def record_price_observation(query: str, results: List[Dict[str, Any]]) -> None:
    prices = [
        float(item["price"])
        for item in results
        if isinstance(item.get("price"), (int, float)) and float(item["price"]) > 0
    ]
    if not prices:
        return

    initialize_database()
    query = normalize_search_query(query)
    query_key = query
    recorded_date = date.today().isoformat()
    with _connection() as connection:
        connection.execute(
            """
            INSERT INTO price_history (query_key, query, price, recorded_date)
            VALUES (?, ?, ?, ?)
            ON CONFLICT (query_key, recorded_date) DO UPDATE SET
                query = excluded.query,
                price = MIN(price_history.price, excluded.price),
                observed_at = CURRENT_TIMESTAMP
            """,
            (query_key, query, min(prices), recorded_date),
        )


def list_price_history(query: str, days: int = 30) -> List[Dict[str, Any]]:
    initialize_database()
    bounded_days = max(1, min(days, 365))
    first_date = (date.today() - timedelta(days=bounded_days - 1)).isoformat()
    with _connection() as connection:
        rows = connection.execute(
            """
            SELECT query, price, recorded_date, observed_at
            FROM price_history
            WHERE query_key = ? AND recorded_date >= ?
            ORDER BY recorded_date ASC
            """,
            (normalize_search_query(query), first_date),
        ).fetchall()
    results = []
    for row in rows:
        result = dict(row)
        price = float(result["price"])
        result["price"] = price
        result["formatted_price"] = (
            "₹{:,.0f}".format(price)
            if price.is_integer()
            else "₹{:,.2f}".format(price)
        )
        results.append(result)
    return results
