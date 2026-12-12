import asyncio
import json
import logging
import math
import os
import re
import statistics
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, quote_plus, unquote, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from dotenv import load_dotenv
from rapidfuzz import fuzz

if __package__:
    from .database import cache_product_image, get_product_image, normalize_search_query
else:
    from database import cache_product_image, get_product_image, normalize_search_query

load_dotenv(dotenv_path=Path(__file__).with_name(".env"))

SERPAPI_KEYS = tuple(
    key
    for key in (
        candidate.strip()
        for candidate in os.getenv("SERPAPI_KEY", "").split(",")
    )
    if key and key != "your_api_key_here"
)
SERPAPI_KEY = SERPAPI_KEYS[0] if SERPAPI_KEYS else "your_api_key_here"
SERPAPI_URL = "https://serpapi.com/search.json"
logger = logging.getLogger(__name__)

ACCESSORY_TERMS = (
    "case",
    "cases",
    "cover",
    "covers",
    "cable",
    "cables",
    "screen guard",
    "screen protector",
    "tempered glass",
    "strap",
    "straps",
    "watch band",
    "watch bands",
    "sleeve",
    "sleeves",
    "phone charger",
    "mobile charger",
    "charging adapter",
    "power adapter",
    "replacement part",
    "replacement parts",
    "phone holder",
    "mount",
)
_ACCESSORY_PATTERN = re.compile(
    r"\b(?:{})\b".format("|".join(re.escape(term) for term in ACCESSORY_TERMS)),
    re.IGNORECASE,
)


def _parse_price(value: Any) -> Optional[float]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        price = float(value)
        return price if math.isfinite(price) and price > 0 else None
    if not isinstance(value, str):
        return None

    cleaned = re.sub(r"[^\d,.-]", "", value).replace(",", "")
    match = re.search(r"-?\d+(?:\.\d+)?", cleaned)
    if not match:
        return None
    try:
        price = float(match.group(0))
        return price if math.isfinite(price) and price > 0 else None
    except ValueError:
        return None


def _format_price(price: float) -> str:
    if price.is_integer():
        return "₹{:,.0f}".format(price)
    return "₹{:,.2f}".format(price)


_CATEGORY_SEARCH_QUERIES = {
    "mobiles": "smartphones mobile phones Android iPhone India",
    "laptops": "laptops notebook computers India",
    "fashion": "ethnic wear kurta saree dresses clothing India",
    "fashion-accessories": "watches sunglasses belts handbags fashion accessories India",
    "footwear": "sneakers shoes sandals footwear India",
    "beauty": "skincare personal care beauty products India",
    "makeup": "lipstick foundation eyeliner makeup kit India",
    "home-kitchen": "kitchen cookware home decor storage products India",
    "appliances": "televisions refrigerator washing machine home appliances India",
    "groceries": "grocery pantry food essentials India",
    "watches-audio": "headphones wireless earbuds audio India",
    "sports": "fitness equipment sportswear sports products India",
}

_CATEGORY_ALIASES = {
    "mobiles & tablets": "mobiles",
    "mobile": "mobiles",
    "laptops & tech": "laptops",
    "fashion": "fashion",
    "men's & women's fashion": "fashion",
    "fashion accessories": "fashion-accessories",
    "footwear & bags": "footwear",
    "beauty & personal care": "beauty",
    "makeup products": "makeup",
    "home & kitchen": "home-kitchen",
    "appliances & tv": "appliances",
    "groceries & essentials": "groceries",
    "groceries & home": "groceries",
    "watches & audio": "watches-audio",
    "sports & fitness": "sports",
}
_CATEGORY_PRODUCT_TERMS = {
    "mobiles": ("mobile", "phone", "iphone", "smartphone", "android"),
    "laptops": ("laptop", "notebook", "chromebook", "macbook", "smartbook"),
    "fashion": (
        "kurta", "saree", "dress", "shirt", "jeans", "ethnic wear", "clothing", "apparel"
    ),
    "fashion-accessories": (
        "watch", "smartwatch", "sunglasses", "belt", "handbag", "bag", "wallet",
        "purse", "backpack"
    ),
    "footwear": (
        "sneaker", "shoe", "sandal", "footwear", "boot", "slipper", "flip flop", "clog"
    ),
    "beauty": (
        "skincare", "skin care", "beauty", "personal care", "serum", "moisturizer",
        "sunscreen", "cream", "shampoo", "lotion", "cleanser", "body wash"
    ),
    "makeup": (
        "makeup", "cosmetic", "lipstick", "foundation", "eyeliner", "mascara",
        "kajal", "blush", "concealer"
    ),
    "home-kitchen": (
        "kitchen", "cookware", "home decor", "storage", "utensil", "organizer",
        "bedsheet", "curtain", "dispenser"
    ),
    "appliances": (
        "television", "refrigerator", "washing machine", "air conditioner",
        "mixer grinder", "microwave", "appliance", "tv"
    ),
    "groceries": (
        "grocery", "rice", "tea", "coffee", "oil", "atta", "dal", "snack", "food",
        "detergent"
    ),
    "watches-audio": (
        "headphone", "earbud", "speaker", "audio"
    ),
    "sports": ("fitness", "sports", "gym", "treadmill", "dumbbell", "yoga"),
}
_CATEGORY_EXCLUDED_TERMS = {
    "beauty": ("lipstick", "foundation", "eyeliner", "mascara", "makeup", "cosmetic"),
    "home-kitchen": (
        "television", "refrigerator", "washing machine", "air conditioner",
        "mixer grinder", "microwave", "appliance", "tv"
    ),
}
_PRODUCT_IMAGE_LOCKS: Dict[str, asyncio.Lock] = {}
_PRODUCT_IMAGE_MIN_RELEVANCE = 85
_PRODUCT_REDIRECT_HOSTS = (
    "amazon.in",
    "amazon.com",
    "amzn.in",
    "amzn.to",
    "flipkart.com",
    "fkrt.it",
    "myntra.com",
    "ajio.com",
    "croma.com",
)


def normalize_category_key(category: str) -> str:
    category_key = re.sub(r"\s+", " ", category.strip().casefold())
    category_key = _CATEGORY_ALIASES.get(category_key, category_key)
    if category_key not in _CATEGORY_SEARCH_QUERIES:
        raise ValueError("Unknown product category.")
    return category_key


def get_category_search_query(category: str) -> str:
    return _CATEGORY_SEARCH_QUERIES[normalize_category_key(category)]


def _contains_category_term(title: str, term: str) -> bool:
    parts = term.split()
    pattern = r"\b{}\b".format(
        r"\s+".join(
            [re.escape(part) for part in parts[:-1]]
            + [re.escape(parts[-1]) + r"(?:s|es)?"]
        )
    )
    return re.search(pattern, title) is not None


def product_matches_category(category: str, title: str) -> bool:
    category_key = normalize_category_key(category)
    normalized_title = " ".join(title.casefold().split())
    matched = any(
        _contains_category_term(normalized_title, term)
        for term in _CATEGORY_PRODUCT_TERMS[category_key]
    )
    if category_key == "mobiles" and re.search(
        r"\b(?:\d+\s?gb|\d+g)\b", normalized_title
    ):
        matched = True
    if not matched:
        return False
    if any(
        _contains_category_term(normalized_title, term)
        for term in _CATEGORY_EXCLUDED_TERMS.get(category_key, ())
    ):
        return False
    if category_key == "footwear" and any(
        _contains_category_term(normalized_title, term)
        for term in ("bag", "backpack", "duffle", "wrist band")
    ):
        return bool(
            any(
                _contains_category_term(normalized_title, term)
                for term in ("sneaker", "sandal", "footwear", "boot", "slipper", "clog")
            )
        )
    return True


def _is_http_image_url(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    parsed = urlparse(value.strip())
    return (
        parsed.scheme.casefold() in ("http", "https")
        and bool(parsed.netloc)
        and bool(parsed.path)
    )


def _shopping_result_image(item: Dict[str, Any]) -> str:
    for key in ("thumbnail", "serpapi_thumbnail", "image"):
        image = item.get(key)
        if _is_http_image_url(image):
            return image.strip()
    return ""


def _best_product_image(
    product_name: str, shopping_results: List[Any]
) -> Tuple[Optional[str], Optional[str]]:
    best: Optional[Tuple[int, str, str]] = None
    accessory_query = _is_accessory_query(product_name)
    query_tokens = set(re.findall(r"[a-z0-9]+", product_name.casefold()))
    identity_tokens = {
        token for token in query_tokens if any(character.isdigit() for character in token)
    }
    first_token = next(iter(re.findall(r"[a-z0-9]+", product_name.casefold())), "")
    if len(first_token) >= 4:
        identity_tokens.add(first_token)
    for item in shopping_results:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title", "")).strip()
        image = _shopping_result_image(item)
        listing_url = str(item.get("product_link") or item.get("link") or "").strip()
        source = str(item.get("source", "")).strip()
        candidate_tokens = set(re.findall(r"[a-z0-9]+", title.casefold()))
        if (
            not title
            or not source
            or not _is_http_image_url(image)
            or not _is_http_image_url(listing_url)
            or _parse_price(item.get("price")) is None
            or not identity_tokens.issubset(candidate_tokens)
        ):
            continue
        if not accessory_query and _is_accessory_query(title):
            continue
        relevance = int(fuzz.WRatio(product_name, title))
        if best is None or relevance > best[0]:
            best = (relevance, title, image)
    if best is None or best[0] < _PRODUCT_IMAGE_MIN_RELEVANCE:
        return None, None
    return best[2], best[1]


async def resolve_product_image(product_name: str) -> Optional[Dict[str, Any]]:
    display_name = " ".join(product_name.split())
    product_key = normalize_search_query(display_name)
    if not product_key or len(product_key) > 200:
        raise ValueError("Product name must contain 1 to 200 characters.")
    if display_name.lower().startswith(("http://", "https://")):
        raise ValueError("Provide a product name, not a URL.")

    cached = get_product_image(display_name)
    if cached is not None:
        return cached
    if not SERPAPI_KEYS:
        return None

    lock = _PRODUCT_IMAGE_LOCKS.setdefault(product_key, asyncio.Lock())
    async with lock:
        cached = get_product_image(display_name)
        if cached is not None:
            return cached

        params = {
            "engine": "google_shopping",
            "q": display_name,
            "num": 100,
            "gl": "in",
            "hl": "en",
            "currency": "INR",
        }
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                payload = None
                for key_index, api_key in enumerate(SERPAPI_KEYS):
                    response = await client.get(
                        SERPAPI_URL,
                        params=dict(params, api_key=api_key),
                    )
                    if response.status_code == 429 and key_index + 1 < len(SERPAPI_KEYS):
                        continue
                    response.raise_for_status()
                    payload = response.json()
                    if not isinstance(payload, dict):
                        raise ValueError("SerpApi returned an unexpected image response.")
                    if payload.get("error"):
                        raise ValueError("SerpApi could not resolve the product image.")
                    break

            if not isinstance(payload, dict):
                raise ValueError("SerpApi returned an unexpected image response.")
            results = payload.get("shopping_results", [])
            if not isinstance(results, list):
                raise ValueError("SerpApi returned malformed image search results.")
            image_url, matched_title = _best_product_image(display_name, results)
            source = "serpapi" if image_url else "serpapi-no-match"
            cache_product_image(display_name, image_url, matched_title, source)
            return get_product_image(display_name)
        except (httpx.HTTPError, ValueError, TypeError) as error:
            logger.warning("Product image lookup failed for %r: %s", display_name, error)
            return None


def normalize_product_query(query: str) -> str:
    """Convert a pasted product URL into its readable product-name slug."""
    candidate = query.strip()
    if not candidate.lower().startswith(("http://", "https://")):
        return normalize_search_query(candidate)

    parsed = urlparse(candidate)
    segments = [unquote(part).strip() for part in parsed.path.split("/") if part.strip()]
    ignored_segments = {"dp", "p", "item", "itm"}
    slugs = []
    for segment in segments:
        normalized = segment.lower()
        if normalized in ignored_segments:
            break
        if normalized in {"gp", "product", "products"}:
            continue
        if re.fullmatch(r"(?:b0[a-z0-9]{8,}|itm[a-z0-9]+|[a-f0-9]{16,}|\d+)", normalized):
            continue
        if normalized in {"ref", "refinements", "s", "search"}:
            continue
        slugs.append(segment)

    if slugs:
        slug = max(slugs, key=len)
        name = re.sub(r"[-_+]+", " ", slug)
        name = re.sub(r"\s+", " ", name).strip(" .")
        if name:
            return name

    query_values = parse_qs(parsed.query)
    for key in ("q", "query", "title", "name"):
        value = query_values.get(key, [])
        if value and value[0].strip():
            return " ".join(value[0].split())

    raise ValueError("Could not extract a product name from that URL.")


def _is_supported_product_host(hostname: str) -> bool:
    host = hostname.rstrip(".").casefold()
    return any(
        host == domain or host.endswith("." + domain)
        for domain in _PRODUCT_REDIRECT_HOSTS
    )


async def _validate_product_redirect(request: httpx.Request) -> None:
    hostname = request.url.host or ""
    if (
        request.url.scheme not in ("http", "https")
        or request.url.port not in (None, 80, 443)
        or request.url.username
        or request.url.password
        or not _is_supported_product_host(hostname)
    ):
        raise ValueError("Product URL redirects to an unsupported host.")


def _title_from_product_page(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    store_names = r"(?:amazon(?:\.in)?|flipkart(?:\.com)?|myntra(?:\.com)?|ajio(?:\.com)?|croma(?:\.com)?)"
    generic_titles = {
        "amazon",
        "amazon.in",
        "flipkart",
        "flipkart.com",
        "myntra",
        "ajio",
        "croma",
        "croma.com",
    }
    for selector, attribute in (
        ('meta[property="og:title"]', "content"),
        ('meta[name="twitter:title"]', "content"),
        ('meta[itemprop="name"]', "content"),
        ("title", None),
        ("h1", None),
    ):
        node = soup.select_one(selector)
        if node is not None:
            title = str(node.get(attribute) if attribute else node.get_text(" ", strip=True)).strip()
            title = re.sub(
                r"\s*[:|–-]\s*{}\s*$".format(store_names),
                "",
                title,
                flags=re.IGNORECASE,
            )
            title = re.sub(
                r"^{}\s*[:|–-]\s*".format(store_names),
                "",
                title,
                flags=re.IGNORECASE,
            )
            normalized_title = " ".join(title.split())
            if normalized_title and normalized_title.casefold() not in generic_titles:
                return normalized_title
    return ""


def _url_product_fallback(*candidates: str) -> Optional[str]:
    for candidate in candidates:
        try:
            title = normalize_product_query(candidate)
        except ValueError:
            continue
        if len(title) > 5:
            return title
    return None


async def resolve_product_query(query: str) -> str:
    candidate = query.strip()
    if not candidate.lower().startswith(("http://", "https://")):
        return " ".join(candidate.split())

    parsed = urlparse(candidate)
    hostname = (parsed.hostname or "").rstrip(".").casefold()
    should_resolve = _is_supported_product_host(hostname)
    if not should_resolve:
        return normalize_product_query(candidate)

    try:
        async with httpx.AsyncClient(
            timeout=12.0,
            follow_redirects=True,
            headers=_SCRAPER_HEADERS,
            event_hooks={"request": [_validate_product_redirect]},
        ) as client:
            response = await client.get(candidate)
            response.raise_for_status()
            if not _is_supported_product_host(response.url.host or ""):
                raise ValueError("Product URL redirects to an unsupported host.")
    except (httpx.HTTPError, ValueError) as error:
        logger.warning("Product share URL could not be resolved: %s", error)
        fallback = _url_product_fallback(candidate)
        if fallback:
            return fallback
        raise ValueError("Could not resolve the product URL or extract its product title.") from error

    page_title = _title_from_product_page(response.text)
    if page_title:
        return page_title
    try:
        return normalize_product_query(str(response.url))
    except ValueError:
        fallback = _url_product_fallback(str(response.url), candidate)
        if fallback:
            return fallback
        raise ValueError("Could not extract a product name from the resolved URL.")


def _is_accessory_query(query: str) -> bool:
    return bool(_ACCESSORY_PATTERN.search(query))


def _lower_price_outliers(prices: List[float]) -> List[float]:
    if len(prices) < 4:
        return []

    ordered = sorted(prices)
    midpoint = len(ordered) // 2
    lower_half = ordered[:midpoint]
    upper_half = ordered[midpoint:] if len(ordered) % 2 == 0 else ordered[midpoint + 1 :]
    q1 = statistics.median(lower_half)
    q3 = statistics.median(upper_half)
    lower_fence = q1 - 1.5 * (q3 - q1)
    median_price = statistics.median(ordered)
    return [
        price
        for price in ordered
        if price < lower_fence or price < median_price * 0.15
    ]


def _has_product_identity(query: str, title: str) -> bool:
    if query in _CATEGORY_SEARCH_QUERIES.values():
        return True
    query_tokens = re.findall(r"[a-z0-9]+", query.casefold())
    title_tokens = set(re.findall(r"[a-z0-9]+", title.casefold()))
    identity_tokens = {
        token for token in query_tokens if any(character.isdigit() for character in token)
    }
    if not identity_tokens:
        return True
    brand = next((token for token in query_tokens if len(token) >= 4), "")
    if brand:
        identity_tokens.add(brand)
    return not identity_tokens or identity_tokens.issubset(title_tokens)


def _filter_relevant_results(
    results: List[Dict[str, Any]], query: str
) -> List[Dict[str, Any]]:
    if not results:
        return []

    matching = []
    for result in results:
        title = str(result.get("title", ""))
        relevance = float(fuzz.token_set_ratio(query, title))
        if relevance >= 30:
            matching.append(result)

    if _is_accessory_query(query):
        return matching
    return [
        result
        for result in matching
        if not _ACCESSORY_PATTERN.search(str(result.get("title", "")))
    ]


def _deduplicate_results(results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    unique = []
    seen_products = set()
    for result in results:
        identity = (
            str(result.get("store", "")),
            str(result.get("title", "")),
            _parse_price(result.get("price")),
        )
        if identity in seen_products:
            continue
        seen_products.add(identity)
        unique.append(result)
    return unique


_RETAILER_SEARCH_URLS = (
    ("Amazon", "amazon.in", "https://www.amazon.in/s?k={}&page={}"),
    ("Flipkart", "flipkart.com", "https://www.flipkart.com/search?q={}&page={}"),
    ("Myntra", "myntra.com", "https://www.myntra.com/{}/?p={}"),
    ("Ajio", "ajio.com", "https://www.ajio.com/search/?text={}&page={}"),
    ("Croma", "croma.com", "https://www.croma.com/search/?text={}&page={}"),
    ("Reliance Digital", "reliancedigital.in", "https://www.reliancedigital.in/search?q={}&page={}"),
    ("Tata CLiQ", "tatacliq.com", "https://www.tatacliq.com/search/?searchCategory=all&text={}&page={}"),
    ("JioMart", "jiomart.com", "https://www.jiomart.com/search/{}/?page={}"),
    ("Vijay Sales", "vijaysales.com", "https://www.vijaysales.com/search?q={}&page={}"),
    ("Snapdeal", "snapdeal.com", "https://www.snapdeal.com/search?keyword={}&page={}"),
)
_RETAILER_CARD_SELECTORS = {
    "Amazon": 'div[data-component-type="s-search-result"]',
    "Flipkart": "div[data-id]",
    "Myntra": "li.product-base, li[class*='product-base']",
    "Ajio": "div.item, div[class*='item']",
    "Croma": "div.product-card, div[class*='productCard'], li[class*='product']",
    "Reliance Digital": "div.plp-card, div[class*='product-card'], li[class*='product']",
    "Tata CLiQ": "div.ProductModule__base, div[class*='ProductModule']",
    "JioMart": "div.plp-card, div[class*='plp-card'], li[class*='product']",
    "Vijay Sales": "div.product-item, div[class*='product-item'], li[class*='product']",
    "Snapdeal": "div.product-tuple-listing, div[class*='product-tuple']",
}
_SCRAPER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-IN,en;q=0.9",
}


def _retailer_results(
    html: str, page_url: str, store: str, domain: str
) -> List[Dict[str, Any]]:
    soup = BeautifulSoup(html, "html.parser")
    cards = soup.select(_RETAILER_CARD_SELECTORS[store])

    products = []
    for card in cards:
        if store == "Amazon":
            title_node = card.select_one("h2 a span")
            price_nodes = card.select(".a-price .a-offscreen")
            image_node = card.select_one("img.s-image")
            link_node = card.select_one("h2 a[href]")
        elif store == "Flipkart":
            image_node = card.select_one("img")
            title_node = card.select_one(
                'div[class*="KzDlHZ"], a[title], img[alt]'
            )
            price_nodes = card.select(
                'div[class*="Nx9bqj"], div[class*="hZ3P6w"], '
                'span[class*="hZ3P6w"]'
            )
            link_node = card.select_one('a[href*="/p/"]')
        else:
            image_node = card.select_one("img")
            title_node = card.select_one(
                "h2 a, h3 a, [data-testid*='title'], "
                "[class*='title'], [class*='name'], a[title], img[alt]"
            )
            price_nodes = card.select(
                "[class*='price'], [data-testid*='price'], [data-price]"
            )
            link_node = (
                title_node
                if title_node is not None and title_node.name == "a"
                else title_node.find_parent("a")
                if title_node is not None
                else None
            )
            if link_node is None:
                link_node = card.select_one(
                    'a[href*="/p/"], a[href*="/product/"], a[href]'
                )

        title = ""
        if title_node is not None:
            title = str(
                title_node.get("alt")
                or title_node.get("title")
                or title_node.get_text(" ", strip=True)
            ).strip()
        if not title and image_node is not None:
            title = str(image_node.get("alt", "")).strip()
        if not title or not price_nodes or link_node is None:
            continue

        price = None
        for price_node in price_nodes:
            class_name = " ".join(price_node.get("class", [])).casefold()
            if any(
                marker in class_name
                for marker in ("old", "original", "mrp", "strike", "crossed")
            ):
                continue
            price = _parse_price(
                price_node.get("data-price")
                or price_node.get_text(" ", strip=True)
            )
            if price is not None:
                break
        if price is None:
            continue
        image = ""
        if image_node is not None:
            image_sources = (
                image_node.get("data-src"),
                image_node.get("src"),
            )
            for image_source in image_sources:
                if isinstance(image_source, str) and image_source.strip():
                    candidate = urljoin(page_url, image_source.strip())
                    if _is_http_image_url(candidate):
                        image = candidate
                        break
            dynamic_image = image_node.get("data-a-dynamic-image")
            if not image and dynamic_image:
                try:
                    image_candidates = json.loads(str(dynamic_image))
                    if isinstance(image_candidates, dict):
                        candidate = next(iter(image_candidates), "")
                        image = urljoin(page_url, candidate)
                except (TypeError, ValueError):
                    image = ""
        if image and not _is_http_image_url(image):
            image = ""

        product_url = urljoin(page_url, str(link_node.get("href", "")).strip())
        parsed_product_url = urlparse(product_url)
        hostname = (parsed_product_url.hostname or "").casefold()
        if not (
            parsed_product_url.scheme in ("http", "https")
            and (hostname == domain or hostname.endswith("." + domain))
        ):
            continue

        products.append(
            {
                "title": title,
                "price": price,
                "formatted_price": _format_price(price),
                "store": store,
                "image": image,
                "rating": None,
                "link": product_url,
            }
        )
    return products


async def _scrape_retailer(
    client: httpx.AsyncClient,
    query: str,
    store: str,
    domain: str,
    url_template: str,
    page: int = 1,
) -> List[Dict[str, Any]]:
    url = url_template.format(quote_plus(query), page)
    try:
        response = await client.get(url)
        response.raise_for_status()
        return _retailer_results(response.text, str(response.url), store, domain)
    except (httpx.HTTPError, ValueError) as error:
        logger.info("Retailer search failed for %s: %s", store, error)
        return []


async def _scrape_live_prices(
    query: str,
    filter_relevance: bool,
    page: int = 1,
) -> List[Dict[str, Any]]:
    async with httpx.AsyncClient(
        timeout=15.0,
        follow_redirects=True,
        headers=_SCRAPER_HEADERS,
        limits=httpx.Limits(max_connections=12, max_keepalive_connections=10),
    ) as client:
        site_results = await asyncio.gather(
            *(
                _scrape_retailer(
                    client, query, store, domain, url_template, page
                )
                for store, domain, url_template in _RETAILER_SEARCH_URLS
            )
        )

    results = [product for products in site_results for product in products]
    if filter_relevance:
        results = _filter_relevant_results(results, query)
    unique = _deduplicate_results(results)
    return sorted(unique, key=lambda item: item["price"])


async def _fetch_serpapi_prices(
    query: str,
    filter_relevance: bool,
    page: int,
    start: Optional[int] = None,
    filter_query: Optional[str] = None,
    num: int = 100,
) -> Tuple[List[Dict[str, Any]], bool]:
    params = {
        "engine": "google_shopping",
        "q": query,
        "num": num,
        "gl": "in",
        "hl": "en",
        "currency": "INR",
    }
    if start is not None:
        params["start"] = start
    elif page > 1:
        params["start"] = (page - 1) * num

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            payload = None
            for key_index, api_key in enumerate(SERPAPI_KEYS):
                response = await client.get(
                    SERPAPI_URL,
                    params=dict(params, api_key=api_key),
                )
                if response.status_code == 429:
                    if key_index + 1 < len(SERPAPI_KEYS):
                        logger.info("SerpApi rate limit reached; rotating API key.")
                        continue
                    raise ValueError("All configured SerpApi keys are rate limited.")
                response.raise_for_status()
                payload = response.json()

                if not isinstance(payload, dict):
                    raise ValueError("SerpApi returned an unexpected response.")
                if payload.get("error"):
                    error_message = str(payload["error"])
                    lowered_error = error_message.casefold()
                    quota_error = (
                        "quota" in lowered_error
                        or "credit" in lowered_error
                        or (
                            "limit" in lowered_error
                            and any(
                                word in lowered_error
                                for word in ("exceed", "reached", "run out")
                            )
                        )
                    )
                    if quota_error and key_index + 1 < len(SERPAPI_KEYS):
                        logger.info("SerpApi quota reached; rotating API key.")
                        continue
                    raise ValueError("SerpApi returned an error: {}".format(error_message))
                break

        if not isinstance(payload, dict):
            raise ValueError("SerpApi returned an unexpected response.")

        results = []
        shopping_results = payload.get("shopping_results", [])
        if not isinstance(shopping_results, list):
            raise ValueError("SerpApi returned malformed shopping results.")
        for item in shopping_results:
            if not isinstance(item, dict):
                continue
            price = _parse_price(item.get("extracted_price"))
            if price is None:
                price = _parse_price(item.get("price"))
            if price is None:
                continue
            rating = item.get("rating")
            try:
                rating = float(rating) if rating is not None else None
            except (TypeError, ValueError):
                rating = None
            if rating is not None and not math.isfinite(rating):
                rating = None

            results.append(
                {
                    "title": item.get("title", "Product"),
                    "price": price,
                    "formatted_price": _format_price(price),
                    "store": item.get("source", "Unknown store"),
                    "image": _shopping_result_image(item),
                    "rating": rating,
                    "link": item.get("product_link") or item.get("link") or "",
                }
            )
        if filter_relevance:
            results = _filter_relevant_results(results, filter_query or query)
        return _deduplicate_results(results), True
    except (httpx.HTTPError, ValueError, TypeError) as error:
        logger.warning("SerpApi price lookup failed; continuing with retailer pages: %s", error)
        return [], False


async def fetch_live_prices_with_source(
    query: str,
    category: str = "all",
    filter_relevance: bool = True,
    limit: Optional[int] = None,
    page: int = 1,
    query_expansion: bool = False,
) -> Tuple[List[Dict[str, Any]], str]:
    query = await resolve_product_query(query)
    if not SERPAPI_KEYS:
        logger.debug("SerpApi is not configured for category %r.", category)
        results = await _scrape_live_prices(query, filter_relevance, page)
        return results[:limit] if limit is not None else results, "scraping"

    api_queries = [(query, query, None, 100)]
    if query_expansion:
        api_queries = [
            (query, query, 0, 40),
            ("{} all brands variants".format(query), query, 0, 40),
        ]
    serpapi_responses, retailer_results = await asyncio.gather(
        asyncio.gather(
            *(
                _fetch_serpapi_prices(
                    search_query,
                    filter_relevance,
                    page,
                    start=start,
                    filter_query=filter_query,
                    num=num,
                )
                for search_query, filter_query, start, num in api_queries
            )
        ),
        _scrape_live_prices(query, filter_relevance, page),
    )
    serpapi_results = [
        item
        for results, _ in serpapi_responses
        for item in results
    ]
    serpapi_succeeded = any(succeeded for _, succeeded in serpapi_responses)
    unique_serpapi_results = _deduplicate_results(serpapi_results)
    discovered_results = (
        unique_serpapi_results
        if len(unique_serpapi_results) >= 40
        else _deduplicate_results(unique_serpapi_results + retailer_results)
    )
    combined_results = sorted(
        discovered_results,
        key=lambda item: item["price"],
    )
    if limit is not None:
        combined_results = combined_results[:limit]
    return combined_results, "serpapi" if serpapi_succeeded else "scraping"


async def fetch_live_prices(
    query: str, category: str = "all", filter_relevance: bool = True
) -> List[Dict[str, Any]]:
    results, _ = await fetch_live_prices_with_source(query, category, filter_relevance)
    return results


async def fetch_category_products(
    category: str, limit: int = 24, page: int = 1
) -> Tuple[List[Dict[str, Any]], str]:
    category_key = normalize_category_key(category)
    query = _CATEGORY_SEARCH_QUERIES[category_key]
    search_results, source = await fetch_live_prices_with_source(
        query, category_key, filter_relevance=True, limit=limit, page=page
    )

    products: List[Dict[str, Any]] = []
    seen_products = set()
    for item in search_results:
        title = str(item.get("title", "")).strip()
        image = str(item.get("image", "")).strip()
        store = str(item.get("store", "")).strip()
        link = str(item.get("link", "")).strip()
        try:
            price = float(item.get("price"))
        except (TypeError, ValueError):
            continue
        if (
            not title
            or not store
            or store.casefold() == "unknown store"
            or not math.isfinite(price)
            or price <= 0
            or not product_matches_category(category_key, title)
        ):
            continue
        product_key = (title.casefold(), store.casefold(), link)
        if product_key in seen_products:
            continue
        seen_products.add(product_key)
        product = dict(item)
        product.update(
            {
                "title": title,
                "price": price,
                "formatted_price": _format_price(price),
                "store": store,
                "image": image,
                "category": category_key,
            }
        )
        products.append(product)
        if len(products) >= limit:
            break

    return sorted(products, key=lambda product: product["price"]), source
