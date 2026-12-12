import asyncio
import hashlib
import ipaddress
import logging
import math
import re
import secrets
import time
from pathlib import Path as FilePath
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin, urlparse

import httpx
from fastapi import FastAPI, HTTPException, Path as ApiPath, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

if __package__:
    from .database import (
        cache_category_products,
        cache_search_results,
        count_discovered_products,
        create_auth_session,
        create_user,
        delete_tracked_deal,
        delete_auth_session,
        get_category_fetch_state,
        get_category_product_cache,
        get_user_by_email,
        get_user_for_session,
        hash_password,
        list_discovered_products,
        get_search_results_cache,
        purge_empty_search_results_cache,
        search_discovered_products,
        list_price_history,
        list_recent_searches,
        list_tracked_deals,
        record_price_observation,
        record_recent_search,
        save_tracked_deal,
        set_category_fetch_state,
        upsert_discovered_products,
        update_tracked_deal_target,
        verify_password,
    )
    from .scraper import (
        fetch_category_products,
        fetch_live_prices_with_source,
        get_category_search_query,
        normalize_category_key,
        resolve_product_query,
        resolve_product_image,
    )
else:
    from database import (
        cache_category_products,
        cache_search_results,
        count_discovered_products,
        create_auth_session,
        create_user,
        delete_tracked_deal,
        delete_auth_session,
        get_category_fetch_state,
        get_category_product_cache,
        get_user_by_email,
        get_user_for_session,
        hash_password,
        list_discovered_products,
        get_search_results_cache,
        purge_empty_search_results_cache,
        search_discovered_products,
        list_price_history,
        list_recent_searches,
        list_tracked_deals,
        record_price_observation,
        record_recent_search,
        save_tracked_deal,
        set_category_fetch_state,
        upsert_discovered_products,
        update_tracked_deal_target,
        verify_password,
    )
    from scraper import (
        fetch_category_products,
        fetch_live_prices_with_source,
        get_category_search_query,
        normalize_category_key,
        resolve_product_query,
        resolve_product_image,
    )

app = FastAPI(title="All-in-One Price Comparison API")
logger = logging.getLogger(__name__)


@app.on_event("startup")
async def purge_empty_search_cache_on_startup() -> None:
    removed = purge_empty_search_results_cache()
    if removed:
        logger.info("Removed %d empty search cache entries.", removed)


app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

CACHE_TTL_SECONDS = 900
_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
CATEGORY_CACHE_TTL_SECONDS = 86400
AUTH_COOKIE_NAME = "pricewise_session"
AUTH_SESSION_SECONDS = 30 * 24 * 60 * 60
MAX_CATEGORY_FETCHES_PER_REQUEST = 3
_category_fetch_locks: Dict[str, asyncio.Lock] = {}
_IMAGE_PROXY_HOSTS = (
    "gstatic.com",
    "googleusercontent.com",
    "media-amazon.com",
    "ssl-images-amazon.com",
    "amazon.com",
    "amazon.in",
    "flixcart.com",
    "flipkart.com",
    "myntassets.com",
    "myntra.com",
    "croma.com",
    "reliancedigital.in",
    "ajio.com",
    "jiomart.com",
    "meesho.com",
)
_MAX_PROXY_IMAGE_BYTES = 8 * 1024 * 1024
_PROXY_IMAGE_TYPES = {
    "image/avif",
    "image/bmp",
    "image/gif",
    "image/jpeg",
    "image/png",
    "image/webp",
}

COUPONS = [
    {
        "id": "amazon-save10",
        "store": "Amazon",
        "code": "SAVE10",
        "category": "All",
        "discount": "10% off eligible items",
        "description": "Curated example code; check eligibility at checkout.",
        "active": True,
    },
    {
        "id": "flipkart-newuser500",
        "store": "Flipkart",
        "code": "NEWUSER500",
        "category": "Electronics",
        "discount": "New-customer savings",
        "description": "Curated example code; account and item eligibility may apply.",
        "active": True,
    },
    {
        "id": "flipkart-hdfc10",
        "store": "Flipkart",
        "code": "HDFC10",
        "category": "Electronics",
        "discount": "Bank offer",
        "description": "Illustrative bank offer; verify current card terms.",
        "active": True,
    },
    {
        "id": "myntra-fashion20",
        "store": "Myntra",
        "code": "FASHION20",
        "category": "Fashion",
        "discount": "Fashion savings",
        "description": "Curated example code; check eligible products at checkout.",
        "active": True,
    },
    {
        "id": "ajio-fashion20",
        "store": "Ajio",
        "code": "FASHION20",
        "category": "Fashion",
        "discount": "Fashion savings",
        "description": "Curated example code; check eligible products at checkout.",
        "active": True,
    },
    {
        "id": "croma-hdfc10",
        "store": "Croma",
        "code": "HDFC10",
        "category": "Electronics",
        "discount": "Bank offer",
        "description": "Illustrative bank offer; verify current card terms.",
        "active": True,
    },
    {
        "id": "reliance-hdfc10",
        "store": "Reliance Digital",
        "code": "HDFC10",
        "category": "Electronics",
        "discount": "Bank offer",
        "description": "Illustrative bank offer; verify current card terms.",
        "active": True,
    },
    {
        "id": "jiomart-save10",
        "store": "JioMart",
        "code": "SAVE10",
        "category": "Groceries & Home",
        "discount": "Savings on eligible essentials",
        "description": "Curated example code; check eligibility at checkout.",
        "active": True,
    },
]

STORE_SALES = [
    {
        "id": "amazon-mobile-deals",
        "store": "Amazon",
        "title": "Great Indian Mobile Deals",
        "category": "Mobiles",
        "highlight": "Browse featured smartphones and tablet offers across popular brands.",
        "link": "https://www.amazon.in/",
        "active": True,
    },
    {
        "id": "amazon-home-kitchen-sale",
        "store": "Amazon",
        "title": "Home & Kitchen Savings",
        "category": "Home & Kitchen",
        "highlight": "Explore cookware, storage, furnishings, and everyday home finds.",
        "link": "https://www.amazon.in/home-kitchen/",
        "active": True,
    },
    {
        "id": "flipkart-electronics-days",
        "store": "Flipkart",
        "title": "Big Saving Days: Electronics",
        "category": "Electronics",
        "highlight": "Compare featured phones, computers, audio, and gadget offers.",
        "link": "https://www.flipkart.com/",
        "active": True,
    },
    {
        "id": "flipkart-footwear-festival",
        "store": "Flipkart",
        "title": "Footwear Festival",
        "category": "Footwear",
        "highlight": "Browse sneakers, casual shoes, sandals, and bags from popular labels.",
        "link": "https://www.flipkart.com/footwear/pr?sid=osp",
        "active": True,
    },
    {
        "id": "myntra-end-of-reason-sale",
        "store": "Myntra",
        "title": "End of Reason Sale",
        "category": "Fashion",
        "highlight": "Shop curated clothing, wardrobe essentials, and seasonal styles.",
        "link": "https://www.myntra.com/",
        "active": True,
    },
    {
        "id": "myntra-beauty-edit",
        "store": "Myntra",
        "title": "Beauty & Personal Care Edit",
        "category": "Beauty",
        "highlight": "Discover skincare, makeup, and personal-care picks.",
        "link": "https://www.myntra.com/beauty",
        "active": True,
    },
    {
        "id": "croma-appliance-festival",
        "store": "Croma",
        "title": "TV & Appliance Festival",
        "category": "Appliances",
        "highlight": "Explore televisions, kitchen appliances, and home electronics.",
        "link": "https://www.croma.com/home-appliances",
        "active": True,
    },
    {
        "id": "croma-electronics-event",
        "store": "Croma",
        "title": "Electronics Event",
        "category": "Electronics",
        "highlight": "Browse computers, audio gear, accessories, and entertainment devices.",
        "link": "https://www.croma.com/",
        "active": True,
    },
    {
        "id": "ajio-footwear-edit",
        "store": "Ajio",
        "title": "Footwear & Bags Edit",
        "category": "Footwear",
        "highlight": "Find everyday footwear and bags across trending styles.",
        "link": "https://www.ajio.com/footwear",
        "active": True,
    },
    {
        "id": "ajio-beauty-offers",
        "store": "Ajio",
        "title": "Beauty & Personal Care Offers",
        "category": "Beauty",
        "highlight": "Explore beauty, grooming, and personal-care selections.",
        "link": "https://www.ajio.com/",
        "active": True,
    },
    {
        "id": "reliance-digital-appliance-savings",
        "store": "Reliance Digital",
        "title": "Home Appliance Savings",
        "category": "Appliances",
        "highlight": "Compare refrigerators, washing machines, televisions, and kitchen appliances.",
        "link": "https://www.reliancedigital.in/",
        "active": True,
    },
    {
        "id": "jiomart-grocery-savings",
        "store": "JioMart",
        "title": "Grocery & Essentials Savings",
        "category": "Groceries",
        "highlight": "Browse pantry staples, household essentials, and daily-use products.",
        "link": "https://www.jiomart.com/",
        "active": True,
    },
]


class TrackedDealRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=500)
    title: str = Field(..., min_length=1, max_length=1000)
    price: float = Field(..., gt=0)
    store: str = Field(..., min_length=1, max_length=200)
    link: str = Field("", max_length=3000)
    image: str = Field("", max_length=3000)
    rating: Optional[float] = Field(None, ge=0, le=5)
    target_price: Optional[float] = Field(None, gt=0)


class TargetPriceRequest(BaseModel):
    target_price: float = Field(..., gt=0)


class AuthSignupRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    email: str = Field(..., min_length=3, max_length=254)
    password: str = Field(..., min_length=8, max_length=256)


class AuthLoginRequest(BaseModel):
    email: str = Field(..., min_length=3, max_length=254)
    password: str = Field(..., min_length=1, max_length=256)


def _session_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _current_user(request: Request) -> Optional[Dict[str, Any]]:
    token = request.cookies.get(AUTH_COOKIE_NAME, "")
    if not token or len(token) > 256:
        return None
    return get_user_for_session(_session_hash(token))


def _set_auth_cookie(response: Response, request: Request, user_id: int) -> None:
    token = secrets.token_urlsafe(32)
    now = time.time()
    create_auth_session(
        _session_hash(token), user_id, now, now + AUTH_SESSION_SECONDS
    )
    response.set_cookie(
        AUTH_COOKIE_NAME,
        token,
        max_age=AUTH_SESSION_SECONDS,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="lax",
        path="/",
    )


@app.post("/api/auth/signup")
async def signup(
    payload: AuthSignupRequest, request: Request, response: Response
) -> Dict[str, Any]:
    name = " ".join(payload.name.split())
    email = payload.email.strip().casefold()
    if not name or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise HTTPException(status_code=422, detail="Enter a valid name and email address.")
    try:
        user = create_user(name, email, hash_password(payload.password))
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    _set_auth_cookie(response, request, int(user["id"]))
    return {"user": user}


@app.post("/api/auth/login")
async def login(
    payload: AuthLoginRequest, request: Request, response: Response
) -> Dict[str, Any]:
    user = get_user_by_email(payload.email)
    if user is None or not verify_password(
        payload.password, str(user.get("password_hash", ""))
    ):
        raise HTTPException(status_code=401, detail="Email or password is incorrect.")
    _set_auth_cookie(response, request, int(user["id"]))
    return {
        "user": {
            "id": user["id"],
            "name": user["name"],
            "email": user["email"],
        }
    }


@app.post("/api/auth/logout")
async def logout(request: Request, response: Response) -> Dict[str, bool]:
    token = request.cookies.get(AUTH_COOKIE_NAME, "")
    if token and len(token) <= 256:
        delete_auth_session(_session_hash(token))
    response.delete_cookie(AUTH_COOKIE_NAME, path="/", httponly=True, samesite="lax")
    return {"logged_out": True}


@app.get("/api/auth/me")
async def get_current_user(request: Request) -> Dict[str, Any]:
    user = _current_user(request)
    return {"user": user}


def _validate_image_proxy_url(value: str) -> str:
    parsed = urlparse(value.strip())
    hostname = (parsed.hostname or "").rstrip(".").casefold()
    try:
        port = parsed.port
    except ValueError as error:
        raise HTTPException(status_code=400, detail="Invalid image URL.") from error

    if (
        parsed.scheme.casefold() not in ("http", "https")
        or not hostname
        or parsed.username
        or parsed.password
        or port not in (None, 80, 443)
        or not parsed.path
    ):
        raise HTTPException(status_code=400, detail="Invalid image URL.")
    try:
        ipaddress.ip_address(hostname)
    except ValueError:
        pass
    else:
        raise HTTPException(status_code=400, detail="Image host is not allowed.")

    if not any(
        hostname == domain or hostname.endswith("." + domain)
        for domain in _IMAGE_PROXY_HOSTS
    ):
        raise HTTPException(status_code=400, detail="Image host is not allowed.")
    return parsed.geturl()


async def _validate_image_proxy_redirect(response: httpx.Response) -> None:
    if response.is_redirect:
        location = response.headers.get("location")
        if location:
            _validate_image_proxy_url(urljoin(str(response.url), location))


@app.get("/api/image-proxy")
async def proxy_product_image(
    url: str = Query(..., min_length=1, max_length=4096),
) -> Response:
    target = _validate_image_proxy_url(url)
    try:
        async with httpx.AsyncClient(
            follow_redirects=True,
            timeout=10.0,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0.0.0 Safari/537.36"
                ),
                "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
            },
            event_hooks={"response": [_validate_image_proxy_redirect]},
        ) as client:
            async with client.stream("GET", target) as upstream:
                if upstream.status_code != 200:
                    raise HTTPException(
                        status_code=502,
                        detail="The image provider could not serve this image.",
                    )

                content_type = upstream.headers.get("content-type", "").strip()
                media_type = content_type.split(";", 1)[0].strip().casefold()
                if media_type not in _PROXY_IMAGE_TYPES:
                    raise HTTPException(
                        status_code=502,
                        detail="The image provider returned an unsupported image type.",
                    )
                content_length = upstream.headers.get("content-length")
                if content_length:
                    try:
                        if int(content_length) > _MAX_PROXY_IMAGE_BYTES:
                            raise HTTPException(
                                status_code=413,
                                detail="The image exceeds the maximum allowed size.",
                            )
                    except ValueError:
                        pass

                chunks = []
                total_size = 0
                async for chunk in upstream.aiter_bytes():
                    total_size += len(chunk)
                    if total_size > _MAX_PROXY_IMAGE_BYTES:
                        raise HTTPException(
                            status_code=413,
                            detail="The image exceeds the maximum allowed size.",
                        )
                    chunks.append(chunk)
                return Response(
                    content=b"".join(chunks),
                    headers={
                        "Content-Type": content_type,
                        "Cache-Control": "public, max-age=86400",
                        "X-Content-Type-Options": "nosniff",
                    },
                )
    except httpx.HTTPError as error:
        logger.warning("Image proxy request failed: %s", error)
        raise HTTPException(
            status_code=502, detail="Could not retrieve the product image."
        ) from error
    raise HTTPException(status_code=502, detail="Could not retrieve the product image.")


@app.get("/api/search")
async def search_products(
    request: Request,
    q: str = Query(..., min_length=1),
    category: str = Query("all"),
    refresh: bool = Query(False),
) -> Dict[str, Any]:
    query = q.strip()
    if not query:
        raise HTTPException(status_code=400, detail="Search query cannot be empty.")
    try:
        query = await resolve_product_query(query)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))
    if not query:
        raise HTTPException(status_code=400, detail="Could not extract a product name.")

    normalized_category = " ".join(category.split()).casefold()
    user = _current_user(request)
    user_id = int(user["id"]) if user is not None else None
    cache_key = "{}:{}".format(normalized_category, query)
    now = time.monotonic()
    started_at = time.perf_counter()
    if not refresh:
        cached_entry = _cache.get(cache_key)
        if cached_entry and not cached_entry[1].get("results"):
            _cache.pop(cache_key, None)
            cached_entry = None
        if (
            cached_entry
            and now - cached_entry[0] < CACHE_TTL_SECONDS
            and not _is_legacy_sample_results(cached_entry[1].get("results"))
        ):
            cached_results = cached_entry[1].get("results")
            bounded_results = (
                cached_results[:50] if isinstance(cached_results, list) else []
            )
            response = dict(
                cached_entry[1],
                results=bounded_results,
                cached=True,
                source="cache",
                response_time_seconds=round(time.perf_counter() - started_at, 4),
                **_search_result_counts(bounded_results),
            )
            _record_search(
                query,
                normalized_category,
                response["results"],
                record_prices=not response.get("fallback", False),
                user_id=user_id,
            )
            return response

        sqlite_cache = get_search_results_cache(query, normalized_category)
        if (
            sqlite_cache is not None
            and time.time() - sqlite_cache["fetched_at"] < CACHE_TTL_SECONDS
            and not _is_legacy_sample_results(sqlite_cache["results"])
        ):
            bounded_results = sqlite_cache["results"][:50]
            response = {
                "query": query,
                "category": category,
                "results": bounded_results,
                "cached": True,
                "fallback": sqlite_cache["fallback"],
                "source": "cache",
                "response_time_seconds": round(time.perf_counter() - started_at, 4),
                **_search_result_counts(bounded_results),
            }
            _cache[cache_key] = (time.monotonic(), response)
            _record_search(
                query,
                normalized_category,
                response["results"],
                record_prices=not response["fallback"],
                user_id=user_id,
            )
            return response

    results, result_source = await fetch_live_prices_with_source(
        query,
        normalized_category,
        limit=50,
        query_expansion=True,
    )
    results = results[:50]
    catalog_category = normalized_category
    try:
        catalog_category = normalize_category_key(normalized_category)
    except ValueError:
        pass
    if len(results) < 15:
        catalog_results = search_discovered_products(
            query, catalog_category, limit=50
        )
        if catalog_results:
            results = _merge_catalog_search_results(results, catalog_results)
            result_source = "catalog"

    fallback = result_source in ("scraping", "catalog")
    upsert_discovered_products(query, catalog_category, results)
    response = {
        "query": query,
        "category": category,
        "results": results,
        "cached": False,
        "fallback": fallback,
        "source": (
            "catalog"
            if result_source == "catalog"
            else "fallback"
            if fallback
            else "live"
        ),
        "response_time_seconds": round(time.perf_counter() - started_at, 4),
        **_search_result_counts(results),
    }
    _record_search(
        query,
        normalized_category,
        results,
        record_prices=result_source != "catalog",
        user_id=user_id,
    )
    cache_search_results(query, normalized_category, results, fallback)
    if results:
        _cache[cache_key] = (time.monotonic(), response)
    else:
        _cache.pop(cache_key, None)
    return response


def _merge_catalog_search_results(
    live_results: List[Dict[str, Any]],
    catalog_results: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    unique_results = {}
    for product in live_results + catalog_results:
        try:
            price = float(product.get("price"))
        except (TypeError, ValueError):
            continue
        if not math.isfinite(price) or price <= 0:
            continue
        identity = (
            str(product.get("store", "")),
            str(product.get("title", "")),
            price,
        )
        unique_results.setdefault(identity, product)
    return sorted(
        unique_results.values(),
        key=lambda product: float(product["price"]),
    )[:50]


def _search_result_counts(results: Any) -> Dict[str, int]:
    offers = (
        [item for item in results if isinstance(item, dict)]
        if isinstance(results, list)
        else []
    )
    stores = {
        str(item.get("store") or "Unknown store").strip() for item in offers
    }
    return {"total_results": len(offers), "store_count": len(stores)}


def _record_search(
    query: str,
    category: str,
    results: Any,
    record_prices: bool,
    user_id: Optional[int] = None,
) -> None:
    record_recent_search(query, category, results, user_id)
    if record_prices:
        record_price_observation(query, results)


def _is_legacy_sample_results(results: Any) -> bool:
    return bool(results) and all(
        isinstance(item, dict)
        and "sample listing from" in str(item.get("title", "")).casefold()
        for item in results
    )


@app.get("/api/deals")
async def get_deals(
    category: str = Query("all"),
    store: str = Query("all"),
) -> Dict[str, Any]:
    category_key = category.strip().casefold()
    store_key = store.strip().casefold()

    def matches(deal: Dict[str, Any]) -> bool:
        category_matches = (
            category_key == "all"
            or deal["category"].casefold() == "all"
            or deal["category"].casefold() == category_key
        )
        store_matches = store_key == "all" or deal["store"].casefold() == store_key
        return category_matches and store_matches

    return {
        "coupons": [deal for deal in COUPONS if matches(deal)],
        "sales": [
            deal for deal in STORE_SALES if deal["active"] and matches(deal)
        ],
        "source": "curated",
        "disclaimer": "Curated examples; verify current availability and terms with each retailer.",
    }


@app.get("/api/category")
@app.get("/api/category-products")
async def get_popular_category_products(
    category: str = Query(..., min_length=1),
    page: int = Query(1, ge=1),
    limit: int = Query(8, ge=1, le=24),
) -> Dict[str, Any]:
    try:
        category_key = normalize_category_key(category)
        query = get_category_search_query(category_key)
    except ValueError as error:
        raise HTTPException(status_code=404, detail=str(error))

    lock = _category_fetch_locks.setdefault(category_key, asyncio.Lock())
    async with lock:
        now = time.time()
        catalog_total = count_discovered_products(category_key)
        cached = get_category_product_cache(category_key)
        source = "sqlite" if catalog_total else "scraping"
        response_cached = True
        if (
            catalog_total == 0
            and cached is not None
            and cached["source"] in ("serpapi", "scraping")
            and now - cached["fetched_at"] < CATEGORY_CACHE_TTL_SECONDS
        ):
            upsert_discovered_products(cached["query"], category_key, cached["products"])
            catalog_total = count_discovered_products(category_key)
            source = cached["source"]

        state = get_category_fetch_state(
            category_key, initial_page=2 if catalog_total else 1
        )
        requested_total = max(page * limit, 24 if page == 1 else 0)
        fetch_count = 0
        while (
            catalog_total < requested_total
            and not state["exhausted"]
            and fetch_count < MAX_CATEGORY_FETCHES_PER_REQUEST
        ):
            source_page = state["next_page"]
            products, fetched_source = await fetch_category_products(
                category_key, limit=24, page=source_page
            )
            previous_total = catalog_total
            upsert_discovered_products(query, category_key, products)
            catalog_total = count_discovered_products(category_key)
            source = fetched_source
            response_cached = False
            exhausted = not products or catalog_total <= previous_total
            next_page = source_page if exhausted else source_page + 1
            set_category_fetch_state(category_key, next_page, exhausted)
            state = {"next_page": next_page, "exhausted": exhausted}
            fetch_count += 1
            if source_page == 1 and products:
                cache_category_products(
                    category_key, query, products, fetched_source, fetched_at=now
                )

        total = catalog_total
        offset = (page - 1) * limit
        products = (
            list_discovered_products(category_key, limit=limit, offset=offset)
            if offset < total
            else []
        )
        results = products
    pages = max(1, (total + limit - 1) // limit)
    return {
        "category": category_key,
        "query": query,
        "results": results,
        "page": page,
        "limit": limit,
        "total": total,
        "pages": pages,
        "has_more": not state["exhausted"],
        "source": source,
        "cached": response_cached,
        "refreshing": False,
        "disclaimer": "Prices are indicative; compare a specific product for current cross-store offers.",
    }


@app.get("/api/product-image")
async def get_product_image_for_name(
    product: str = Query(..., min_length=1, max_length=200),
) -> Dict[str, Any]:
    try:
        image = await resolve_product_image(product)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))
    return {
        "product": " ".join(product.split()),
        "image": image["image_url"] if image else None,
        "matched_title": image["matched_title"] if image else None,
        "source": image["source"] if image else None,
        "cached": image is not None,
    }


@app.get("/api/tracked")
async def get_tracked_deals(request: Request) -> Dict[str, Any]:
    user = _current_user(request)
    user_id = int(user["id"]) if user is not None else None
    return {"results": list_tracked_deals(user_id)}


@app.get("/api/recent")
@app.get("/api/recent-searches")
async def get_recent_searches(
    request: Request,
    limit: int = Query(10, ge=1, le=50),
) -> Dict[str, Any]:
    user = _current_user(request)
    user_id = int(user["id"]) if user is not None else None
    return {"results": list_recent_searches(limit, user_id)}


@app.get("/api/trends")
async def get_price_trends(
    q: str = Query(..., min_length=1),
    days: int = Query(30, ge=1, le=365),
) -> Dict[str, Any]:
    query = q.strip()
    if not query:
        raise HTTPException(status_code=400, detail="Search query cannot be empty.")
    try:
        query = await resolve_product_query(query)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))
    return {"query": query, "days": days, "results": list_price_history(query, days)}


@app.post("/api/tracked")
async def create_tracked_deal(
    deal: TrackedDealRequest, request: Request
) -> Dict[str, Any]:
    normalized_query = deal.query.strip()
    if not normalized_query:
        raise HTTPException(status_code=422, detail="Search query cannot be empty.")
    if not deal.title.strip() or not deal.store.strip():
        raise HTTPException(status_code=422, detail="Product title and store are required.")
    user = _current_user(request)
    saved, created = save_tracked_deal(
        {
            "query": normalized_query,
            "title": deal.title.strip(),
            "price": deal.price,
            "store": deal.store.strip(),
            "link": deal.link.strip(),
            "image": deal.image.strip(),
            "rating": deal.rating,
            "target_price": deal.target_price or round(deal.price * 0.9, 2),
        },
        int(user["id"]) if user is not None else None,
    )
    return {"deal": saved, "created": created}


@app.put("/api/tracked/{deal_id}")
async def update_tracked_target_price(
    target: TargetPriceRequest,
    request: Request,
    deal_id: int = ApiPath(..., gt=0),
) -> Dict[str, Any]:
    user = _current_user(request)
    user_id = int(user["id"]) if user is not None else None
    updated = update_tracked_deal_target(deal_id, target.target_price, user_id)
    if not updated:
        raise HTTPException(status_code=404, detail="Tracked deal not found.")
    return {"updated": True}


@app.delete("/api/tracked/{deal_id}")
async def remove_tracked_deal(
    request: Request,
    deal_id: int = ApiPath(..., gt=0),
) -> Dict[str, bool]:
    user = _current_user(request)
    user_id = int(user["id"]) if user is not None else None
    if not delete_tracked_deal(deal_id, user_id):
        raise HTTPException(status_code=404, detail="Tracked deal not found.")
    return {"deleted": True}


FRONTEND_DIR = FilePath(__file__).resolve().parent.parent / "frontend"
app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True), name="frontend")
