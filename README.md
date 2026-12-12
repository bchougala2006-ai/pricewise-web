# All-in-One Indian Price Comparison

A FastAPI backend and vanilla JavaScript dashboard for comparing store prices in India. It combines SerpApi Google Shopping results with concurrent live search-page scrapers for Amazon, Flipkart, Myntra, Ajio, Croma, Reliance Digital, Tata CLiQ, JioMart, Vijay Sales, and Snapdeal, then deduplicates and sorts the available offers by price.

Searches support product names, retailer URLs, and retailer share links. The homepage presents live trending and popular product cards; the navigation menu opens dedicated views for category listings, price comparisons, coupons, sales, price trends, tracked deals, and recent searches. Category results are fetched page-by-page without a fixed page limit. Results can be filtered by store, compared in grid or table view, and saved as tracked deals with editable target prices.

Users can create an account or sign in; account-owned tracked deals and recent searches are kept separate from anonymous data. Authentication uses an HttpOnly session cookie, with password hashes and sessions stored in SQLite.

## Requirements

- Python 3.8 or newer
- A modern browser
- Optional: a SerpApi API key for live Google Shopping results

## Setup on Windows

1. Open PowerShell in the project folder.
2. Create and activate a virtual environment:

   ```powershell
   py -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```

3. Install backend dependencies:

   ```powershell
   python -m pip install -r backend\requirements.txt
   ```

4. To enable Google Shopping results, edit `backend\.env` and set your SerpApi key. Without a key, the app attempts live retailer search-page results.
5. Start the API:

   ```powershell
   python -m uvicorn backend.main:app --reload
   ```

6. Open `http://127.0.0.1:8000` in a browser to use the frontend and API on one port.

## Setup on macOS

1. Open Terminal in the project folder.
2. Create and activate a virtual environment:

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   ```

3. Install backend dependencies:

   ```bash
   python -m pip install -r backend/requirements.txt
   ```

4. To enable Google Shopping results, edit `backend/.env` and set your SerpApi key. Without a key, the app attempts live retailer search-page results.
5. Start the API:

   ```bash
   python -m uvicorn backend.main:app --reload
   ```

6. Open `http://127.0.0.1:8000` in a browser to use the frontend and API on one port.

## API

`GET /api/search?q=iPhone%2015&category=electronics`

The search endpoint accepts a product name, an Amazon/Flipkart product URL, or a supported short retailer share URL. Product links are resolved before price search. Search runs base and expanded Google Shopping queries concurrently (40 results each) and combines concurrent retailer-page results when fewer than 40 unique Shopping offers are found. If fewer than 15 live offers are available, matching products previously discovered by Pricewise can supplement them from SQLite. Results without a valid numeric price are excluded, likely accessories are filtered, and up to 50 offers are sorted by price. Empty search results are not cached, so a later request can retry live sources. Responses include `total_results`, `store_count`, `cached`, and `fallback` fields; non-empty search results are cached in memory and SQLite for 15 minutes. The comparison view initially displays 16 offers and provides Load More and Show All controls.

- `POST /api/auth/signup`, `POST /api/auth/login`, `POST /api/auth/logout`, and `GET /api/auth/me` manage account sessions.
- `GET /api/tracked` lists saved deals. `POST /api/tracked` saves a deal with a target price set to 10% below the current price by default. `PUT /api/tracked/{id}` updates its target, and `DELETE /api/tracked/{id}` removes it.
- `GET /api/category?category=mobiles&page=1&limit=8` (also `/api/category-products`) returns paginated fetched store listings and reports `has_more` as additional source pages are fetched. `fashion-accessories` and `makeup` are supported categories. `GET /api/product-image?product=Philips%20Digital%20Air%20Fryer` resolves a relevant product thumbnail from SerpApi on demand; resolved image URLs are stored in the SQLite `product_images` table and reused on later visits. `/api/image-proxy?url=...` safely retrieves images from allowlisted Google Shopping and retailer image hosts, so the browser does not need to fetch them directly. When a verified image cannot be loaded, the UI shows a small SVG icon instead of an unrelated photo or broken-image indicator.
- `GET /api/recent-searches?limit=10` (also available as `/api/recent`) lists recent searches from SQLite, including the lowest observed result's title, image, price, and store when available.
- `GET /api/trends?q=iPhone%2015&days=30` returns observed daily low prices for a query.
- `GET /api/deals?category=electronics&store=Croma` returns curated coupons and retailer sale highlights; both filters are optional.

Tracked deals, account data, recent searches, live price observations, discovered category products, and product image URLs are stored in `backend/price_cache.db` by default; set `PRICEWISE_DATABASE_PATH` to use a mounted persistent volume on a cloud host. The included `render.yaml` deploys the complete site and API together, binds to Render's `$PORT`, and configures a persistent disk for SQLite data. Render persistent disks require a paid instance; check the platform's current pricing before deploying. Add `SERPAPI_KEY` in the host's environment settings; do not commit a real key. All browser API calls use same-origin relative paths. Coupon codes and sales are curated examples, not retailer-verified live promotions; confirm availability and terms at checkout. The 30-day trends view uses observed prices only and starts recording a product after its first successful live comparison. The compact toolbar filters by store, price, and rating, and sorts results by price, rating, or Best Value. Interactive API documentation is available at `/docs`.
