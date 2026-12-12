const API_TIMEOUT_MS = 4000;
const SESSION_CACHE_TTL_MS = 15 * 60 * 1000;
const PRODUCT_IMAGE_ICON = '<svg viewBox="0 0 24 24" class="h-10 w-10" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><path d="m4 8 8-4 8 4v9l-8 4-8-4V8Z"/><path d="m4 8 8 4 8-4m-8 4v9"/></svg>';

function productImageFallback(className = "grid h-full w-full place-items-center text-slate-300") {
  return `<span data-image-fallback aria-hidden="true" class="${className}">${PRODUCT_IMAGE_ICON}</span>`;
}

function imageProxyUrl(value) {
  try {
    const imageUrl = new URL(String(value || ""), window.location.origin);
    if (!["http:", "https:"].includes(imageUrl.protocol)) return "";
    return `/api/image-proxy?url=${encodeURIComponent(imageUrl.href)}`;
  } catch (error) {
    return "";
  }
}

async function fetchApiJson(url, options = {}, timeoutMs = API_TIMEOUT_MS) {
  const controller = new AbortController();
  let timedOut = false;
  const timeoutId = window.setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);

  try {
    const response = await fetch(url, { ...options, signal: controller.signal });
    let data = {};
    try {
      data = await response.json();
    } catch (error) {
      if (timedOut) throw error;
      if (response.ok) throw new Error("The server returned an invalid response.");
    }
    return { response, data };
  } catch (error) {
    if (timedOut) throw new Error(`The request timed out after ${timeoutMs / 1000} seconds.`);
    throw error;
  } finally {
    window.clearTimeout(timeoutId);
  }
}

function readSessionCache(key, maxAgeMs = SESSION_CACHE_TTL_MS) {
  try {
    const saved = JSON.parse(sessionStorage.getItem(key) || "null");
    if (!saved || Date.now() - saved.savedAt > maxAgeMs) return null;
    return saved.data;
  } catch (error) {
    console.warn("Could not read the browser session cache.", error);
    return null;
  }
}

function writeSessionCache(key, data) {
  try {
    sessionStorage.setItem(key, JSON.stringify({ savedAt: Date.now(), data }));
  } catch (error) {
    console.warn("Could not save the browser session cache.", error);
  }
}

function removeSessionCache(key) {
  try {
    sessionStorage.removeItem(key);
  } catch (error) {
    console.warn("Could not clear the browser session cache.", error);
  }
}

function hasPricedProducts(data) {
  return Boolean(
    data &&
      Array.isArray(data.results) &&
      data.results.some(
        (item) => item && Number.isFinite(Number(item.price)) && Number(item.price) > 0
      )
  );
}

async function fetchCachedApiJson(url, options = {}, maxAgeMs = SESSION_CACHE_TTL_MS) {
  const isGet = !options.method || options.method.toUpperCase() === "GET";
  const key = `pricewise.api:v2:${String(url)}`;
  if (isGet) {
    const cachedData = readSessionCache(key, maxAgeMs);
    if (cachedData) {
      return { response: { ok: true, status: 200 }, data: cachedData, cacheHit: true };
    }
  }
  const result = await fetchApiJson(url, options);
  if (isGet && result.response.ok) writeSessionCache(key, result.data);
  return { ...result, cacheHit: false };
}

const searchForm = document.getElementById("search-form");
const searchInput = document.getElementById("search-input");
const autocomplete = document.getElementById("search-autocomplete");
const statusArea = document.getElementById("status-area");
const resultsSection = document.getElementById("results-section");
const trendsSection = document.getElementById("price-trends-section");
const productGrid = document.getElementById("product-grid");
const storeFilters = document.getElementById("store-filters");
const storesLabel = document.getElementById("stores-label");
const bestDeal = document.getElementById("best-deal");
const resultsSummary = document.getElementById("results-summary");
const cacheLabel = document.getElementById("cache-label");
const noFilterResults = document.getElementById("no-filter-results");
const loadMoreContainer = document.createElement("div");
loadMoreContainer.className = "mt-6 flex flex-wrap justify-center gap-3";
const loadMoreButton = document.createElement("button");
loadMoreButton.type = "button";
loadMoreButton.className =
  "rounded-xl border border-violet-200 bg-white px-5 py-3 text-sm font-bold text-violet-700 transition hover:bg-violet-50";
loadMoreButton.setAttribute("aria-controls", productGrid.id);
const showAllButton = document.createElement("button");
showAllButton.type = "button";
showAllButton.className = loadMoreButton.className;
showAllButton.setAttribute("aria-controls", productGrid.id);
loadMoreContainer.append(loadMoreButton, showAllButton);
productGrid.insertAdjacentElement("afterend", loadMoreContainer);
const trackedList = document.getElementById("tracked-list");
const trackedStatus = document.getElementById("tracked-status");
const trackedCount = document.getElementById("tracked-count");
const trackFeedback = document.getElementById("track-feedback");
const navigationDrawer = document.getElementById("navigation-drawer");
const drawerBackdrop = document.getElementById("drawer-backdrop");
const storesPopover = document.getElementById("stores-popover");
const toast = document.getElementById("toast");

let selectedCategory = "all";
let currentResults = [];
let currentQuery = "";
let visibleResultLimit = 16;
let viewMode = "grid";
let trackedDeals = [];
let trackedByKey = new Map();
let recentSearches = [];
let dealCatalog = { coupons: [], sales: [] };
let dealCatalogLoaded = false;
let toastTimer = null;
let drawerCloseTimer = null;
let categoryRequestId = 0;
let currentBrowseCategory = "";
let currentCategoryPage = 1;
let autocompleteActiveIndex = -1;
let currentUser = null;
let priceHistoryChart = null;
let authMode = "login";

document.querySelectorAll(".home-category").forEach((button) => {
  button.setAttribute("aria-pressed", "false");
});

searchForm.addEventListener("submit", (event) => {
  event.preventDefault();
  closeAutocomplete();
  searchProducts(searchInput.value, { scrollToResults: true });
});

searchInput.addEventListener("input", renderAutocomplete);
searchInput.addEventListener("focus", renderAutocomplete);
searchInput.addEventListener("keydown", (event) => {
  const options = [...autocomplete.querySelectorAll(".autocomplete-option")];
  if (event.key === "Escape") {
    closeAutocomplete();
    return;
  }
  if (!options.length || (event.key !== "ArrowDown" && event.key !== "ArrowUp")) return;
  event.preventDefault();
  autocompleteActiveIndex = (autocompleteActiveIndex + (event.key === "ArrowDown" ? 1 : -1) + options.length) % options.length;
  options.forEach((option, index) => {
    option.classList.toggle("bg-violet-50", index === autocompleteActiveIndex);
  });
});

autocomplete.addEventListener("click", (event) => {
  const option = event.target.closest("[data-autocomplete-query]");
  if (!option) return;
  searchInput.value = option.dataset.autocompleteQuery;
  closeAutocomplete();
  searchProducts(searchInput.value, { scrollToResults: true });
});

document.addEventListener("pointerdown", (event) => {
  if (!searchInput.closest(".relative").contains(event.target)) closeAutocomplete();
});

function renderAutocomplete() {
  const query = searchInput.value.trim().replace(/\s+/g, " ").toLocaleLowerCase();
  const popular = [
    "iPhone 15", "Samsung Galaxy S24", "OnePlus 12", "Redmi Note 14",
    "Nike Air Force 1", "Sony WH-1000XM5", "boAt Airdopes 141", "Tata Tea Gold 1kg",
  ];
  const recent = recentSearches.map((item) => item.query).filter(Boolean);
  const suggestions = [...new Set([...recent, ...popular])]
    .filter((item) => !query || item.toLocaleLowerCase().includes(query))
    .slice(0, 7);
  if (!suggestions.length) {
    closeAutocomplete();
    return;
  }
  autocompleteActiveIndex = -1;
  autocomplete.innerHTML = `
    <p class="px-3 pb-1 pt-2 text-[10px] font-bold uppercase tracking-wider text-slate-400">${query ? "Suggestions" : "Popular in India"}</p>
    ${suggestions.map((item) => `
      <button type="button" role="option" data-autocomplete-query="${escapeHtml(item)}" class="autocomplete-option flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-left text-sm text-slate-700 transition hover:bg-violet-50">
        <span class="grid h-8 w-8 shrink-0 place-items-center rounded-lg bg-violet-50 text-violet-600" aria-hidden="true">⌕</span>
        <span class="min-w-0 flex-1 truncate">${escapeHtml(item)}</span>
        <span class="text-xs text-slate-400">Search</span>
      </button>`).join("")}`;
  autocomplete.classList.remove("hidden");
  searchInput.setAttribute("aria-expanded", "true");
}

function closeAutocomplete() {
  autocomplete.classList.add("hidden");
  searchInput.setAttribute("aria-expanded", "false");
  autocompleteActiveIndex = -1;
}

document.getElementById("force-refresh").addEventListener("click", () => {
  if (currentQuery) searchProducts(currentQuery, { scrollToResults: true, forceRefresh: true });
});

document.querySelectorAll(".home-category[data-browse-category]").forEach((button) => {
  button.addEventListener("click", async () => {
    selectCategory(button.dataset.searchCategory, false);
    setActiveHomeCategory(button);
    await loadCategoryProducts(button.dataset.browseCategory, button.dataset.searchCategory, 1);
  });
});

document.getElementById("category-products-grid").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-compare-category-product]");
  if (!button) return;
  selectedCategory = button.dataset.searchCategory || "all";
  searchInput.value = button.dataset.productTitle;
  await searchProducts(button.dataset.productTitle, { scrollToResults: true });
});

document.getElementById("home-hot-deals").addEventListener("click", () => {
  showPageView("coupons");
  closeDrawer();
  void loadDeals();
});

document.getElementById("category-back-home").addEventListener("click", () => showPageView("home"));
document.querySelectorAll("[data-back-home]").forEach((button) => {
  button.addEventListener("click", () => showPageView("home"));
});

document.getElementById("category-pagination").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-category-page], [data-category-more], [data-category-next]");
  if (!button || !currentBrowseCategory) return;
  const page = button.hasAttribute("data-category-more") || button.hasAttribute("data-category-next")
    ? currentCategoryPage + 1
    : Number(button.dataset.categoryPage);
  if (Number.isInteger(page) && page > 0) {
    await loadCategoryProducts(currentBrowseCategory, selectedCategory, page);
  }
});

for (const containerId of ["trending-products", "popular-products"]) {
  document.getElementById(containerId).addEventListener("click", async (event) => {
    const button = event.target.closest("[data-home-compare]");
    if (!button) return;
    selectedCategory = button.dataset.searchCategory || "all";
    searchInput.value = button.dataset.productTitle;
    await searchProducts(button.dataset.productTitle, { scrollToResults: true });
  });
}

document.querySelectorAll("[data-home-link]").forEach((link) => {
  link.addEventListener("click", (event) => {
    event.preventDefault();
    closeDrawer();
    showPageView("home");
  });
});

document.getElementById("open-drawer").addEventListener("click", openDrawer);
document.getElementById("close-drawer").addEventListener("click", closeDrawer);
drawerBackdrop.addEventListener("click", closeDrawer);
document.getElementById("auth-open").addEventListener("click", () => openAuthModal("login"));
document.getElementById("drawer-auth-open").addEventListener("click", () => {
  closeDrawer();
  openAuthModal("login");
});
document.getElementById("auth-signout").addEventListener("click", signOut);
document.getElementById("drawer-auth-signout").addEventListener("click", signOut);
document.getElementById("auth-close").addEventListener("click", closeAuthModal);
document.getElementById("auth-modal").addEventListener("click", (event) => {
  if (event.target.id === "auth-modal") closeAuthModal();
});
document.getElementById("auth-mode-login").addEventListener("click", () => setAuthMode("login"));
document.getElementById("auth-mode-signup").addEventListener("click", () => setAuthMode("signup"));
document.getElementById("auth-form").addEventListener("submit", submitAuthForm);
document.getElementById("trends-product-select").addEventListener("change", (event) => {
  if (event.target.value) void loadPriceTrends(event.target.value);
});

navigationDrawer.addEventListener("click", async (event) => {
  const action = event.target.closest("[data-drawer-action]");
  if (!action) return;
  const destination = action.dataset.drawerAction;
  if (destination === "compare") {
    closeDrawer();
    showPageView("search");
    if (!currentResults.length) statusArea.classList.remove("hidden");
    searchInput.focus({ preventScroll: true });
  } else if (destination === "coupons" || destination === "sales") {
    closeDrawer();
    if (destination === "sales") resetSalesFilters();
    showPageView(destination);
    await loadDeals();
    if (destination === "sales" && dealCatalogLoaded) renderSales();
  } else if (destination === "trends") {
    closeDrawer();
    showPageView("trends");
    const defaultProduct = currentQuery || recentSearches[0]?.query || "iPhone 15";
    populateTrendsProductOptions(defaultProduct);
    await loadPriceTrends(defaultProduct);
  } else if (destination === "tracked") {
    closeDrawer();
    showPageView("tracked");
    await refreshTrackedDeals();
  } else if (destination === "recent") {
    closeDrawer();
    showPageView("recent");
    await loadRecentSearches();
  }
});

function showPageView(view) {
  document.querySelectorAll("[data-page-view]").forEach((section) => {
    section.classList.toggle("hidden", !section.dataset.pageView.split(/\s+/).includes(view));
  });
  window.scrollTo({ top: 0, behavior: "smooth" });
}

function resetSalesFilters() {
  document.getElementById("sales-category-filter").value = "all";
  document.getElementById("sales-store-filter").value = "all";
}

async function loadCategoryProducts(category, searchCategory, page) {
  const requestId = ++categoryRequestId;
  const title = document.getElementById("category-products-title");
  const button = [...document.querySelectorAll(".home-category[data-browse-category]")]
    .find((item) => item.dataset.browseCategory === category);
  const categoryName = button
    ? button.querySelector("span:last-child").textContent.trim()
    : category;

  selectedCategory = searchCategory || "all";
  currentBrowseCategory = category;
  currentCategoryPage = page;
  showPageView("category");
  resultsSection.classList.add("hidden");
  statusArea.classList.add("hidden");
  resultsSummary.textContent = "";
  title.textContent = categoryName;
  document.getElementById("category-products-grid").innerHTML =
    '<p class="col-span-full rounded-xl border border-slate-200 bg-white p-6 text-sm text-slate-500">Loading verified store listings...</p>';
  document.getElementById("category-pagination").innerHTML = "";

  try {
    const params = new URLSearchParams({
      category,
      page: String(page),
      limit: "8",
    });
    const { response, data } = await fetchApiJson(`/api/category?${params}`, {}, 60000);
    if (!response.ok) throw new Error(data.detail || `Could not refresh category products (${response.status})`);
    if (requestId !== categoryRequestId) return;
    renderCategoryProducts(data.results, searchCategory || "all");
    renderCategoryPagination(data);
  } catch (error) {
    if (requestId === categoryRequestId) {
      document.getElementById("category-products-grid").innerHTML =
        `<p class="col-span-full rounded-xl border border-rose-200 bg-white p-6 text-sm text-rose-600">${escapeHtml(error.message)}</p>`;
    }
  }
}

function renderCategoryPagination(data) {
  const pagination = document.getElementById("category-pagination");
  const totalPages = Math.max(1, Number(data.pages) || 1);
  const page = Math.max(1, Number(data.page) || currentCategoryPage);
  const firstPage = Math.max(1, Math.min(page - 3, totalPages - 6));
  const lastPage = Math.min(totalPages, firstPage + 6);
  const pageButtons = Array.from({ length: lastPage - firstPage + 1 }, (_, index) => {
    const number = firstPage + index;
    const active = number === page;
    return `<button type="button" data-category-page="${number}" aria-current="${active ? "page" : "false"}" class="rounded-lg border px-3 py-2 text-sm font-bold ${active ? "border-violet-600 bg-violet-600 text-white" : "border-slate-200 bg-white text-slate-700 hover:border-violet-300"}">${number}</button>`;
  }).join("");
  const hasMore = Boolean(data.has_more);
  const nextDisabled = page >= totalPages && !hasMore;
  const firstPageButton = firstPage > 1
    ? '<button type="button" data-category-page="1" class="rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm font-bold text-slate-700 hover:border-violet-300">1</button><span class="px-1 text-slate-400">…</span>'
    : "";
  const lastPageButton = lastPage < totalPages
    ? `<span class="px-1 text-slate-400">…</span><button type="button" data-category-page="${totalPages}" class="rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm font-bold text-slate-700 hover:border-violet-300">${totalPages}</button>`
    : "";
  pagination.innerHTML = `
    <button type="button" data-category-more ${nextDisabled ? "disabled" : ""} class="rounded-lg border border-violet-200 bg-white px-4 py-2 text-sm font-bold text-violet-700 hover:bg-violet-50 disabled:cursor-not-allowed disabled:opacity-40">View More</button>
    ${firstPageButton}${pageButtons}${lastPageButton}
    <button type="button" data-category-next ${nextDisabled ? "disabled" : ""} class="rounded-lg border border-slate-200 bg-white px-4 py-2 text-sm font-bold text-slate-700 hover:border-violet-300 disabled:cursor-not-allowed disabled:opacity-40">Next</button>`;
}

function renderCategoryProducts(products, searchCategory) {
  const grid = document.getElementById("category-products-grid");
  const validProducts = (Array.isArray(products) ? products : []).filter((product) =>
    product && Number.isFinite(Number(product.price)) && Number(product.price) > 0
  );
  if (!validProducts.length) {
    grid.innerHTML = '<p class="col-span-full rounded-xl border border-slate-200 bg-white p-6 text-sm text-slate-500">No verified listings with a current numeric price are available for this category yet.</p>';
    return;
  }
  grid.innerHTML = validProducts.map((product) => {
    const imageUrl = imageProxyUrl(product.image);
    const image = imageUrl
      ? `<img src="${escapeHtml(imageUrl)}" alt="${escapeHtml(product.title)}" referrerpolicy="no-referrer" loading="lazy" class="h-full w-full rounded-lg bg-white object-contain p-2" onerror="this.hidden=true;this.nextElementSibling.classList.remove('hidden')">${productImageFallback("hidden grid h-full w-full place-items-center text-slate-300")}`
      : productImageFallback();
    return `
      <article class="overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm transition hover:-translate-y-0.5 hover:shadow-md">
        <div class="relative flex h-44 w-full items-center justify-center bg-white p-3">${image}</div>
        <div class="p-4">
          <span class="mb-2 inline-flex rounded-full bg-violet-50 px-2.5 py-1 text-[10px] font-bold text-violet-700">${escapeHtml(product.store || "Store listing")}</span>
          <h3 class="min-h-10 text-sm font-bold leading-5 text-slate-800">${escapeHtml(product.title)}</h3>
          <div class="mt-2">
            <span class="block text-[10px] font-semibold uppercase tracking-wide text-slate-400">Lowest price</span>
            <span class="text-lg font-extrabold text-slate-900">${escapeHtml(formatRupees(product.price))}</span>
          </div>
          <button type="button" data-compare-category-product data-product-title="${escapeHtml(product.title)}" data-search-category="${escapeHtml(searchCategory)}" class="mt-4 w-full rounded-xl bg-violet-600 px-4 py-2.5 text-xs font-bold text-white transition hover:bg-violet-700">Compare Prices</button>
        </div>
      </article>`;
  }).join("");
}

async function loadHomeProducts() {
  const categories = [
    { key: "mobiles", searchCategory: "electronics" },
    { key: "laptops", searchCategory: "electronics" },
    { key: "fashion", searchCategory: "fashion" },
    { key: "footwear", searchCategory: "fashion" },
    { key: "makeup", searchCategory: "beauty" },
    { key: "appliances", searchCategory: "electronics" },
    { key: "home-kitchen", searchCategory: "groceries & home" },
  ];
  const fetched = await Promise.all(categories.map(async (category) => {
    try {
      const params = new URLSearchParams({
        category: category.key,
        page: "1",
        limit: "24",
      });
      const { response, data } = await fetchApiJson(`/api/category?${params}`, {}, 60000);
      if (!response.ok) throw new Error(data.detail || `Could not load ${category.key} products (${response.status})`);
      return (Array.isArray(data.results) ? data.results : [])
        .filter((product) => product && Number.isFinite(Number(product.price)) && Number(product.price) > 0)
        .map((product) => ({ ...product, searchCategory: category.searchCategory }));
    } catch (error) {
      console.warn(`Could not load live ${category.key} products.`, error);
      return [];
    }
  }));
  const seenTitles = new Set();
  const productsByCategory = fetched.map((categoryProducts) =>
    categoryProducts
      .sort((first, second) => Number(first.price) - Number(second.price))
      .filter((product) => {
        const key = product.title.trim().replace(/\s+/g, " ").toLocaleLowerCase();
        if (seenTitles.has(key)) return false;
        seenTitles.add(key);
        return true;
      })
  );
  const products = [];
  for (let index = 0; index < 12; index += 1) {
    for (const categoryProducts of productsByCategory) {
      if (categoryProducts[index]) products.push(categoryProducts[index]);
    }
  }
  const trending = products.slice(0, 4);
  const popular = products.slice(0, 12);
  renderHomeProducts("trending-products", trending, true);
  renderHomeProducts("popular-products", popular, false);
}

function renderHomeProducts(containerId, products, compact) {
  const container = document.getElementById(containerId);
  if (!products.length) {
    container.innerHTML = '<p class="rounded-xl border border-slate-200 bg-white px-5 py-4 text-sm text-slate-500">Live product listings are unavailable right now. Please try again later.</p>';
    return;
  }
  container.innerHTML = products.map((product) => {
    const imageUrl = imageProxyUrl(product.image);
    const shortTitle = product.title.length > 58
      ? `${product.title.slice(0, 55).trimEnd()}...`
      : product.title;
    const image = imageUrl
      ? `<img src="${escapeHtml(imageUrl)}" alt="${escapeHtml(product.title)}" referrerpolicy="no-referrer" loading="lazy" class="h-full w-full object-contain p-2" onerror="this.hidden=true;this.nextElementSibling.classList.remove('hidden')">${productImageFallback("hidden grid h-full w-full place-items-center text-slate-300")}`
      : productImageFallback();
    return `
      <article class="${compact ? "w-56 shrink-0" : ""} overflow-hidden rounded-2xl border border-slate-200 bg-white shadow-sm transition hover:-translate-y-0.5 hover:shadow-md">
        <div class="relative flex ${compact ? "h-28" : "h-44"} items-center justify-center bg-white p-3">${image}</div>
        <div class="p-4">
          <div class="mb-2 flex items-center justify-between gap-2">
            <span class="max-w-40 truncate rounded-full bg-violet-50 px-2.5 py-1 text-[10px] font-bold text-violet-700">${escapeHtml(product.store || "Store listing")}</span>
          </div>
          <h3 class="${compact ? "h-10" : "min-h-10"} overflow-hidden text-sm font-bold leading-5 text-slate-800">${escapeHtml(compact ? shortTitle : product.title)}</h3>
          <p class="mt-2 text-lg font-extrabold text-slate-900">${escapeHtml(formatRupees(product.price))}</p>
          <button type="button" data-home-compare data-product-title="${escapeHtml(product.title)}" data-search-category="${escapeHtml(product.searchCategory)}" class="mt-3 w-full rounded-xl bg-violet-600 px-4 py-2.5 text-xs font-bold text-white transition hover:bg-violet-700">Compare Prices</button>
        </div>
      </article>`;
  }).join("");
}

document.getElementById("home-recent-list").addEventListener("click", async (event) => {
  await handleRecentSearchClick(event, false);
});

document.getElementById("stores-toggle").addEventListener("click", () => {
  const isOpen = !storesPopover.classList.contains("hidden");
  storesPopover.classList.toggle("hidden", isOpen);
  document.getElementById("stores-toggle").setAttribute("aria-expanded", String(!isOpen));
});

document.getElementById("stores-select-all").addEventListener("click", () => {
  storeFilters.querySelectorAll("input[type=checkbox]").forEach((checkbox) => {
    checkbox.checked = true;
  });
  renderProducts();
});

document.getElementById("stores-clear").addEventListener("click", () => {
  storeFilters.querySelectorAll("input[type=checkbox]").forEach((checkbox) => {
    checkbox.checked = false;
  });
  renderProducts();
});

storeFilters.addEventListener("change", renderProducts);
document.getElementById("sort-select").addEventListener("change", renderProducts);
document.getElementById("min-price").addEventListener("input", renderProducts);
document.getElementById("max-price").addEventListener("input", renderProducts);
document.getElementById("four-star-only").addEventListener("change", renderProducts);
loadMoreButton.addEventListener("click", () => {
  visibleResultLimit += 16;
  renderProducts();
});
showAllButton.addEventListener("click", () => {
  visibleResultLimit = currentResults.length;
  renderProducts();
});

document.getElementById("grid-view").addEventListener("click", () => setViewMode("grid"));
document.getElementById("table-view").addEventListener("click", () => setViewMode("table"));

document.getElementById("coupon-category-filter").addEventListener("change", renderCoupons);
document.getElementById("coupon-store-filter").addEventListener("change", renderCoupons);
document.getElementById("sales-category-filter").addEventListener("change", renderSales);
document.getElementById("sales-store-filter").addEventListener("change", renderSales);

document.getElementById("coupon-grid").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-copy-code]");
  if (!button) return;
  await copyCouponCode(button.dataset.copyCode);
});

document.addEventListener("click", (event) => {
  if (!document.getElementById("stores-menu").contains(event.target)) {
    storesPopover.classList.add("hidden");
    document.getElementById("stores-toggle").setAttribute("aria-expanded", "false");
  }
});

function openDrawer() {
  window.clearTimeout(drawerCloseTimer);
  navigationDrawer.classList.remove("-translate-x-full");
  navigationDrawer.setAttribute("aria-hidden", "false");
  drawerBackdrop.classList.remove("hidden", "opacity-0");
  document.getElementById("open-drawer").setAttribute("aria-expanded", "true");
  document.body.classList.add("overflow-hidden");
}

function closeDrawer() {
  navigationDrawer.classList.add("-translate-x-full");
  navigationDrawer.setAttribute("aria-hidden", "true");
  drawerBackdrop.classList.add("opacity-0");
  document.getElementById("open-drawer").setAttribute("aria-expanded", "false");
  document.body.classList.remove("overflow-hidden");
  window.clearTimeout(drawerCloseTimer);
  drawerCloseTimer = window.setTimeout(() => drawerBackdrop.classList.add("hidden"), 300);
}

function closeTrackedDialog() {
  showPageView("home");
}

document.getElementById("close-tracked").addEventListener("click", closeTrackedDialog);
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    closeDrawer();
    storesPopover.classList.add("hidden");
    closeAuthModal();
  }
});

document.getElementById("best-deal").addEventListener("click", async (event) => {
  const button = event.target.closest("[data-track-best-deal]");
  if (!button) return;
  const lowest = getLowestPriceResult();
  if (lowest) await trackProduct(lowest, button);
});

productGrid.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-track-index]");
  if (!button) return;
  const index = Number(button.dataset.trackIndex);
  const item = currentResults[index];
  if (item) await trackProduct(item, button);
});

trackedList.addEventListener("click", async (event) => {
  const button = event.target.closest("[data-remove-tracked]");
  if (button) {
    await removeTrackedDeal(Number(button.dataset.removeTracked));
    return;
  }
  const saveButton = event.target.closest("[data-save-target]");
  if (saveButton) {
    const input = trackedList.querySelector(`[data-target-price="${saveButton.dataset.saveTarget}"]`);
    if (input) await updateTrackedTarget(Number(saveButton.dataset.saveTarget), input.value);
  }
});

function selectCategory(category, searchAgain) {
  selectedCategory = category;
  if (searchAgain !== false && searchInput.value.trim()) searchProducts(searchInput.value);
}

function setActiveHomeCategory(activeButton) {
  document.querySelectorAll(".home-category").forEach((button) => {
    button.setAttribute("aria-pressed", String(button === activeButton));
  });
}

async function handleRecentSearchClick(event, closeNavigation) {
  const button = event.target.closest("[data-recent-query]");
  if (!button) return;
  selectCategory(button.dataset.recentCategory || "all", false);
  setActiveHomeCategory(null);
  searchInput.value = button.dataset.recentQuery;
  if (closeNavigation) closeDrawer();
  await searchProducts(button.dataset.recentQuery, { scrollToResults: true });
}

function setViewMode(mode) {
  viewMode = mode;
  for (const [view, id] of [["grid", "grid-view"], ["table", "table-view"]]) {
    const button = document.getElementById(id);
    const active = mode === view;
    button.classList.toggle("active", active);
    button.classList.toggle("bg-violet-50", active);
    button.classList.toggle("text-violet-700", active);
    button.classList.toggle("text-slate-500", !active);
    button.setAttribute("aria-pressed", String(active));
  }
  renderProducts();
}

function resetFilters() {
  document.getElementById("sort-select").value = "price-asc";
  document.getElementById("min-price").value = "";
  document.getElementById("max-price").value = "";
  document.getElementById("four-star-only").checked = false;
}

async function searchProducts(rawQuery, options = {}) {
  const query = String(rawQuery).trim().replace(/\s+/g, " ");
  if (!query) {
    searchInput.focus();
    return;
  }

  showPageView("search");
  const category = selectedCategory;
  const sessionKey = `pricewise.search:v4:${category.toLocaleLowerCase()}:${query.toLocaleLowerCase()}`;
  const cachedSearch = options.forceRefresh ? null : readSessionCache(sessionKey);
  const browserCached = hasPricedProducts(cachedSearch) ? cachedSearch : null;
  if (cachedSearch && !browserCached) removeSessionCache(sessionKey);
  categoryRequestId += 1;
  document.getElementById("category-products-section").classList.add("hidden");
  searchInput.value = query;
  trackFeedback.textContent = "";
  trackFeedback.classList.remove("text-rose-600");
  trackFeedback.classList.add("text-emerald-700");
  if (!browserCached) {
    resultsSection.classList.add("hidden");
    statusArea.classList.remove("hidden");
    statusArea.innerHTML = `
      <div class="flex flex-col items-center rounded-3xl border border-slate-200 bg-white px-6 py-12">
        <div class="spinner" role="status" aria-label="Loading prices"></div>
        <p class="mt-5 text-sm font-semibold text-slate-600">Finding the best prices...</p>
        <p class="mt-1 text-xs text-slate-400">Checking stores across India</p>
      </div>`;
    document.getElementById("search-button").disabled = true;
    document.getElementById("search-button").classList.add("opacity-60");
    document.getElementById("force-refresh").disabled = true;
  }

  try {
    let data;
    if (browserCached) {
      data = {
        ...browserCached,
        cached: true,
        source: "cache",
        response_time_seconds: 0,
      };
    } else {
      const params = new URLSearchParams({ q: query, category });
      if (options.forceRefresh) params.set("refresh", "true");
      const url = `/api/search?${params.toString()}`;
      const { response, data: responseData } = await fetchApiJson(url);
      if (!response.ok) {
        throw new Error(responseData.detail || `Search failed (${response.status})`);
      }
      data = responseData;
      if (hasPricedProducts(data)) {
        writeSessionCache(sessionKey, data);
      } else {
        removeSessionCache(sessionKey);
      }
    }
    currentResults = (Array.isArray(data.results) ? data.results : [])
      .filter((item) => item && Number.isFinite(Number(item.price)) && Number(item.price) > 0)
      .slice(0, 50);
    currentQuery = data.query || query;
    selectedCategory = data.category || selectedCategory;
    visibleResultLimit = 16;
    saveLocalRecentSearch(currentQuery, selectedCategory, currentResults);
    resetFilters();
    renderStoreFilters();
    renderBestDeal();
    renderProducts();
    const storeCount = new Set(
      currentResults.map((item) =>
        String(item.store || "Unknown store").trim() || "Unknown store"
      )
    ).size;
    resultsSummary.innerHTML = `
      <span class="mr-2 inline-flex rounded-full bg-violet-100 px-3 py-1 text-xs font-bold text-violet-800">
        Showing ${currentResults.length} products across ${storeCount} ${storeCount === 1 ? "store" : "stores"} &amp; multiple brands
      </span>
      <span>Results for “${escapeHtml(currentQuery)}”</span>`;
    const elapsed = Number(data.response_time_seconds);
    const elapsedLabel = `${Number.isFinite(elapsed) ? elapsed.toFixed(2) : "0.00"}s`;
    cacheLabel.textContent = data.source === "catalog"
      ? `Saved Store Catalog (${elapsedLabel})`
      : data.source === "cache" || data.cached
        ? `Instant Cache (${elapsedLabel})`
        : data.fallback
          ? `Direct Store Fetch (${elapsedLabel})`
          : `Live Store Fetch (${elapsedLabel})`;
    statusArea.classList.add("hidden");
    resultsSection.classList.remove("hidden");
    void refreshTrackedDeals();
    void loadRecentSearches();
    if (options.scrollToResults) window.scrollTo({ top: 0, behavior: "smooth" });
    if (!trendsSection.classList.contains("hidden")) loadPriceTrends(currentQuery);
  } catch (error) {
    statusArea.innerHTML = `
      <div class="rounded-3xl border border-rose-200 bg-white px-6 py-10">
        <h2 class="font-bold text-slate-800">Couldn't load prices</h2>
        <p class="mt-2 text-sm text-slate-500">${escapeHtml(error.message)}. Make sure the API is running, then try again.</p>
      </div>`;
    if (options.scrollToResults) {
      statusArea.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  } finally {
    document.getElementById("search-button").disabled = false;
    document.getElementById("search-button").classList.remove("opacity-60");
    document.getElementById("force-refresh").disabled = false;
  }
}

function renderStoreFilters() {
  const stores = [...new Set(currentResults.map((item) => item.store || "Unknown store"))];
  storeFilters.innerHTML = stores.length ? stores.map((store) => `
    <label class="flex cursor-pointer items-center gap-2.5 rounded-md px-2 py-1.5 text-sm text-slate-600 hover:bg-slate-50">
      <input type="checkbox" checked value="${escapeHtml(store)}" class="h-4 w-4 rounded border-slate-300 accent-violet-600">
      <span>${escapeHtml(store)}</span>
    </label>`).join("") : '<p class="px-2 py-2 text-xs text-slate-400">No stores available.</p>';
  renderStoreLabel();
}

function renderStoreLabel() {
  const checkboxes = [...storeFilters.querySelectorAll("input[type=checkbox]")];
  const selectedCount = checkboxes.filter((checkbox) => checkbox.checked).length;
  storesLabel.textContent = selectedCount === checkboxes.length
    ? "Stores (All)"
    : selectedCount ? `Stores (${selectedCount})` : "Stores (None)";
}

function getBestValueResult(results) {
  if (!results.length) return null;
  const prices = results.map((item) => Number(item.price)).filter(Number.isFinite);
  const minPrice = Math.min(...prices);
  const maxPrice = Math.max(...prices);
  return results.reduce((winner, item) => {
    const price = Number(item.price);
    const priceScore = maxPrice === minPrice ? 1 : (maxPrice - price) / (maxPrice - minPrice);
    const rawRating = Number(item.rating);
    const ratingScore = Number.isFinite(rawRating) ? Math.max(0, Math.min(5, rawRating)) / 5 : 0.5;
    const score = priceScore * 0.65 + ratingScore * 0.35;
    if (!winner || score > winner.score || (score === winner.score && price < winner.price)) {
      return { item, score, price };
    }
    return winner;
  }, null).item;
}

function getLowestPriceResult() {
  return currentResults.reduce((lowest, item) =>
    !lowest || Number(item.price) < Number(lowest.price) ? item : lowest, null);
}

function renderProducts() {
  const selectedStores = new Set(
    [...storeFilters.querySelectorAll("input[type=checkbox]:checked")].map((checkbox) => checkbox.value)
  );
  const minInput = document.getElementById("min-price").value.trim();
  const maxInput = document.getElementById("max-price").value.trim();
  const minPrice = minInput ? Number(minInput) : null;
  const maxPrice = maxInput ? Number(maxInput) : null;
  const fourStarOnly = document.getElementById("four-star-only").checked;
  const visible = currentResults
    .map((item, index) => ({ item, index }))
    .filter(({ item }) => {
      const price = Number(item.price);
      if (!selectedStores.has(item.store || "Unknown store")) return false;
      if (minPrice !== null && price < minPrice) return false;
      if (maxPrice !== null && price > maxPrice) return false;
      if (fourStarOnly && !(Number(item.rating) >= 4)) return false;
      return true;
    });

  const sortBy = document.getElementById("sort-select").value;
  const bestValue = getBestValueResult(currentResults);
  if (sortBy === "price-desc") {
    visible.sort((a, b) => Number(b.item.price) - Number(a.item.price));
  } else if (sortBy === "rating-desc") {
    visible.sort((a, b) => (Number(b.item.rating) || -1) - (Number(a.item.rating) || -1));
  } else if (sortBy === "best-value") {
    const scores = new Map(currentResults.map((item) => [item, scoreBestValue(item, currentResults)]));
    visible.sort((a, b) =>
      scores.get(b.item) - scores.get(a.item) || Number(a.item.price) - Number(b.item.price)
    );
  } else {
    visible.sort((a, b) => Number(a.item.price) - Number(b.item.price));
  }

  renderStoreLabel();
  noFilterResults.classList.toggle("hidden", visible.length > 0);
  if (!visible.length && currentResults.length === 0) {
    noFilterResults.textContent = "No store listings with a verified numeric price are available for this search.";
  } else {
    noFilterResults.textContent = "No listings with verified prices match the current filters.";
  }
  if (!visible.length) {
    productGrid.innerHTML = "";
    loadMoreContainer.classList.add("hidden");
    return;
  }

  const displayed = visible.slice(0, visibleResultLimit);
  const remaining = visible.length - displayed.length;
  loadMoreButton.textContent = "Load More (+16)";
  showAllButton.textContent = `Show All ${visible.length} Products`;
  loadMoreContainer.classList.toggle("hidden", remaining <= 0);
  showAllButton.classList.toggle("hidden", remaining <= 0);

  if (viewMode === "table") {
    productGrid.classList.remove("grid", "gap-4", "sm:grid-cols-2", "xl:grid-cols-3");
    productGrid.innerHTML = renderComparisonTable(displayed, bestValue);
    return;
  }

  productGrid.classList.add("grid", "gap-4", "sm:grid-cols-2", "xl:grid-cols-3");
  productGrid.innerHTML = displayed.map(({ item, index }) => renderProductCard(item, index, bestValue)).join("");
}

function scoreBestValue(item, results) {
  const prices = results.map((entry) => Number(entry.price)).filter(Number.isFinite);
  const minPrice = Math.min(...prices);
  const maxPrice = Math.max(...prices);
  const price = Number(item.price);
  const priceScore = maxPrice === minPrice ? 1 : (maxPrice - price) / (maxPrice - minPrice);
  const rating = Number(item.rating);
  const ratingScore = Number.isFinite(rating) ? Math.max(0, Math.min(5, rating)) / 5 : 0.5;
  return priceScore * 0.65 + ratingScore * 0.35;
}

function renderBestDeal() {
  const lowest = getLowestPriceResult();
  if (!lowest) {
    bestDeal.innerHTML = "";
    return;
  }
  const isTracked = trackedByKey.has(trackedIdentity(lowest, currentQuery));
  bestDeal.innerHTML = `
    <div class="shadow-soft flex flex-col gap-4 rounded-2xl bg-gradient-to-r from-violet-700 to-indigo-600 p-5 text-white sm:flex-row sm:items-center sm:justify-between sm:px-7">
      <div class="flex items-center gap-4">
        <span class="grid h-12 w-12 shrink-0 place-items-center rounded-xl bg-white/15 text-2xl">✦</span>
        <div>
          <p class="text-xs font-bold uppercase tracking-widest text-violet-100">#1 Cheapest · Lowest price</p>
          <h2 class="mt-1 text-lg font-bold">${escapeHtml(lowest.title)}</h2>
          <p class="mt-1 text-sm text-violet-100">Available at ${escapeHtml(lowest.store || "Store")}</p>
        </div>
      </div>
      <div class="flex items-center gap-4 sm:justify-end">
        <span class="text-2xl font-extrabold">${escapeHtml(lowest.formatted_price || formatRupees(lowest.price))}</span>
        <button type="button" data-track-best-deal class="rounded-xl border border-white/40 px-4 py-2.5 text-xs font-bold text-white hover:bg-white/10">${isTracked ? "Update tracked price ♥" : "Track Price ♡"}</button>
        ${dealLink(lowest, "View deal")}
      </div>
    </div>`;
}

function renderProductCard(item, index, bestValue) {
  const trackedId = trackedByKey.get(trackedIdentity(item, currentQuery));
  const imageUrl = imageProxyUrl(item.image);
  const badges = [
    item === getLowestPriceResult()
      ? '<span class="rounded-full bg-emerald-500 px-2.5 py-1 text-[10px] font-bold uppercase tracking-wide text-white">#1 Lowest Price</span>'
      : "",
    item === bestValue
      ? '<span class="rounded-full bg-blue-600 px-2.5 py-1 text-[10px] font-bold uppercase tracking-wide text-white">Best Value</span>'
      : "",
  ].filter(Boolean).join("");
  return `
    <article class="overflow-hidden rounded-2xl ${item === bestValue ? "border-2 border-indigo-500 bg-indigo-50/30 shadow-md" : "border border-slate-200 bg-white shadow-sm"} transition hover:-translate-y-0.5 hover:shadow-soft">
      <div class="product-image relative flex h-48 items-center justify-center p-5">
        ${imageUrl
          ? `<img src="${escapeHtml(imageUrl)}" alt="${escapeHtml(item.title)}" referrerpolicy="no-referrer" class="h-full w-full object-contain" loading="lazy" onerror="this.hidden=true;this.nextElementSibling.classList.remove('hidden')">${productImageFallback("hidden grid h-full w-full place-items-center text-slate-300")}`
          : productImageFallback()}
      </div>
      <div class="p-5">
        <div class="mb-3 flex flex-wrap items-center justify-between gap-2">
          <div class="flex flex-wrap gap-1.5">${badges}</div>
          <span class="max-w-40 truncate rounded-full bg-slate-100 px-2.5 py-1 text-[11px] font-bold text-slate-600">${escapeHtml(item.store || "Unknown store")}</span>
        </div>
        <h3 class="min-h-[2.75rem] text-sm font-bold leading-5 text-slate-800">${escapeHtml(item.title)}</h3>
        ${hasCouponForProduct(item) ? '<span class="mt-2 inline-flex rounded-full bg-amber-50 px-2.5 py-1 text-[10px] font-bold text-amber-700">Apply Coupon / Offer Available</span>' : ""}
        <div class="mt-3 flex items-center justify-between gap-2">
          <div>
            <p class="text-xl font-extrabold tracking-tight text-slate-900">${escapeHtml(formatRupees(item.price))}</p>
            <p class="mt-1 text-xs text-slate-400">${item.rating != null ? `<span class="text-amber-500">★</span> ${escapeHtml(item.rating)} rating` : "Price in INR"}</p>
          </div>
          ${dealLink(item, "View deal")}
        </div>
        <button type="button" data-track-index="${index}" class="mt-4 w-full rounded-xl border border-violet-200 px-3 py-2 text-xs font-bold text-violet-700 transition hover:bg-violet-50">
          ${trackedId ? "Update tracked price ♥" : "Track Price ♡"}
        </button>
      </div>
    </article>`;
}

function renderComparisonTable(visible, bestValue) {
  const highestPrice = Math.max(...visible.map(({ item }) => Number(item.price)).filter(Number.isFinite));
  const rows = visible.map(({ item, index }) => {
    const savings = Math.max(0, highestPrice - Number(item.price));
    const badges = [
      item === getLowestPriceResult() ? '<span class="rounded-full bg-emerald-100 px-2 py-1 text-[10px] font-bold text-emerald-700">Lowest price</span>' : "",
      item === bestValue ? '<span class="rounded-full bg-blue-100 px-2 py-1 text-[10px] font-bold text-blue-700">Best Value</span>' : "",
      hasCouponForProduct(item) ? '<span class="rounded-full bg-amber-50 px-2 py-1 text-[10px] font-bold text-amber-700">Coupon available</span>' : "",
    ].filter(Boolean).join(" ");
    const trackedId = trackedByKey.get(trackedIdentity(item, currentQuery));
    const imageUrl = imageProxyUrl(item.image);
    const image = imageUrl
      ? `<img src="${escapeHtml(imageUrl)}" alt="${escapeHtml(item.title)}" referrerpolicy="no-referrer" loading="lazy" class="h-10 w-10 shrink-0 object-contain" onerror="this.hidden=true;this.nextElementSibling.classList.remove('hidden')">${productImageFallback("hidden grid h-10 w-10 shrink-0 place-items-center text-slate-300")}`
      : productImageFallback("grid h-10 w-10 shrink-0 place-items-center text-slate-300");
    return `
      <tr class="border-t border-slate-100">
        <td class="whitespace-nowrap px-4 py-4 font-semibold text-slate-700"><div class="flex items-center gap-2">${image}<span>${escapeHtml(item.store || "Unknown store")}</span></div></td>
        <td class="min-w-56 px-4 py-4"><div class="font-semibold text-slate-800">${escapeHtml(item.title)}</div><div class="mt-2 flex flex-wrap gap-1">${badges}</div></td>
        <td class="whitespace-nowrap px-4 py-4 font-extrabold text-slate-900">${escapeHtml(formatRupees(item.price))}</td>
        <td class="whitespace-nowrap px-4 py-4 text-slate-600">${item.rating != null ? `★ ${escapeHtml(item.rating)}` : "—"}</td>
        <td class="whitespace-nowrap px-4 py-4 text-sm font-semibold text-emerald-700">${formatRupees(savings)}</td>
        <td class="whitespace-nowrap px-4 py-4"><div class="flex items-center gap-2">${dealLink(item, "View deal")}<button type="button" data-track-index="${index}" class="rounded-lg border border-violet-200 px-3 py-2 text-xs font-bold text-violet-700 hover:bg-violet-50">${trackedId ? "Update ♥" : "Track ♡"}</button></div></td>
      </tr>`;
  }).join("");
  return `
    <div class="overflow-x-auto rounded-2xl border border-slate-200 bg-white shadow-sm">
      <table class="w-full min-w-[850px] text-left text-sm">
        <thead class="bg-slate-50 text-xs uppercase tracking-wide text-slate-500">
          <tr><th class="px-4 py-3">Store</th><th class="px-4 py-3">Product</th><th class="px-4 py-3">Price</th><th class="px-4 py-3">Rating</th><th class="px-4 py-3">Savings*</th><th class="px-4 py-3">Actions</th></tr>
        </thead>
        <tbody>${rows}</tbody>
      </table>
      <p class="border-t border-slate-100 px-4 py-3 text-xs text-slate-400">*Savings are measured against the highest displayed store price.</p>
    </div>`;
}

async function loadDeals() {
  if (dealCatalogLoaded) return;
  try {
    const { response, data } = await fetchCachedApiJson("/api/deals");
    if (!response.ok) throw new Error(data.detail || `Could not load retailer deals (${response.status})`);
    dealCatalog = {
      coupons: Array.isArray(data.coupons) ? data.coupons : [],
      sales: Array.isArray(data.sales) ? data.sales : [],
    };
    dealCatalogLoaded = true;
    populateDealStoreFilters();
    renderCoupons();
    renderSales();
    if (currentResults.length) renderProducts();
  } catch (error) {
    document.getElementById("coupon-grid").innerHTML =
      `<p class="text-sm text-rose-600">${escapeHtml(error.message)}</p>`;
    document.getElementById("sales-grid").innerHTML =
      `<p class="text-sm text-rose-600">${escapeHtml(error.message)}</p>`;
  }
}

function populateDealStoreFilters() {
  const couponStores = [...new Set(dealCatalog.coupons.map((coupon) => coupon.store))].sort();
  const salesStores = [...new Set(dealCatalog.sales.map((sale) => sale.store))].sort();
  appendStoreOptions(document.getElementById("coupon-store-filter"), couponStores);
  appendStoreOptions(document.getElementById("sales-store-filter"), salesStores);
}

function appendStoreOptions(select, stores) {
  select.innerHTML = '<option value="all">All Stores</option>' + stores.map((store) =>
    `<option value="${escapeHtml(store)}">${escapeHtml(store)}</option>`
  ).join("");
}

function renderCoupons() {
  const category = document.getElementById("coupon-category-filter").value;
  const store = document.getElementById("coupon-store-filter").value;
  const coupons = dealCatalog.coupons.filter((coupon) =>
    (category === "all" || coupon.category.toLowerCase() === "all" || coupon.category.toLowerCase() === category)
    && (store === "all" || coupon.store === store)
  );
  const grid = document.getElementById("coupon-grid");
  if (!coupons.length) {
    grid.innerHTML = '<p class="text-sm text-slate-500">No coupons match these filters.</p>';
    return;
  }
  grid.innerHTML = coupons.map((coupon) => `
    <article class="rounded-xl border border-slate-200 p-4 transition hover:border-violet-200 hover:shadow-sm">
      <div class="flex items-start justify-between gap-3">
        <div>
          <p class="text-xs font-bold uppercase tracking-wide text-violet-600">${escapeHtml(coupon.store)}</p>
          <h4 class="mt-1 font-extrabold text-slate-900">${escapeHtml(coupon.discount)}</h4>
        </div>
        <span class="rounded-full bg-slate-100 px-2.5 py-1 text-[10px] font-semibold text-slate-500">${escapeHtml(coupon.category)}</span>
      </div>
      <p class="mt-2 min-h-10 text-xs leading-5 text-slate-500">${escapeHtml(coupon.description)}</p>
      <div class="mt-4 flex items-center justify-between gap-3 rounded-lg border border-dashed border-violet-200 bg-violet-50/60 p-2.5">
        <span class="font-mono text-sm font-extrabold tracking-wider text-violet-800">${escapeHtml(coupon.code)}</span>
        <button type="button" data-copy-code="${escapeHtml(coupon.code)}" class="rounded-lg bg-violet-600 px-3 py-2 text-xs font-bold text-white hover:bg-violet-700">Copy Code</button>
      </div>
    </article>`).join("");
}

function renderSales() {
  const category = document.getElementById("sales-category-filter").value.trim().toLowerCase();
  const store = document.getElementById("sales-store-filter").value.trim().toLowerCase();
  const sales = dealCatalog.sales.filter((sale) =>
    sale.active !== false
    && (category === "all" || String(sale.category || "").toLowerCase() === "all" || String(sale.category || "").toLowerCase() === category)
    && (store === "all" || String(sale.store || "").toLowerCase() === store)
  );
  const grid = document.getElementById("sales-grid");
  if (!sales.length) {
    grid.innerHTML = '<p class="text-sm text-slate-500">No sales match these filters.</p>';
    return;
  }
  grid.innerHTML = sales.map((sale) => `
    <article class="flex min-h-48 flex-col rounded-xl border border-slate-200 bg-gradient-to-br from-white to-violet-50/60 p-4">
      <div class="flex items-center justify-between gap-2">
        <span class="text-xs font-bold uppercase tracking-wide text-violet-600">${escapeHtml(sale.store)}</span>
        <span class="rounded-full bg-white px-2.5 py-1 text-[10px] font-semibold text-slate-500">${escapeHtml(sale.category)}</span>
      </div>
      <h4 class="mt-3 text-lg font-extrabold text-slate-900">${escapeHtml(sale.title)}</h4>
      <p class="mt-2 flex-1 text-sm leading-6 text-slate-600">${escapeHtml(sale.highlight)}</p>
      <a href="${escapeHtml(safeDealUrl(sale.link))}" target="_blank" rel="noopener noreferrer" class="mt-4 inline-flex w-fit items-center gap-2 text-sm font-bold text-violet-700 hover:text-violet-900">Visit ${escapeHtml(sale.store)} <span aria-hidden="true">↗</span></a>
    </article>`).join("");
}

function hasCouponForProduct(item) {
  const productStore = String(item.store || "").trim().toLowerCase();
  return dealCatalog.coupons.some((coupon) => {
    const couponCategory = coupon.category.toLowerCase();
    const categoryMatches = selectedCategory === "all"
      || couponCategory === "all"
      || couponCategory === selectedCategory;
    return coupon.active && coupon.store.toLowerCase() === productStore && categoryMatches;
  });
}

async function copyCouponCode(code) {
  try {
    await navigator.clipboard.writeText(code);
    showToast(`Copied! ${code}`);
  } catch (error) {
    showToast("Copy failed. Select the code and copy it manually.", true);
  }
}

function showToast(message, isError) {
  toast.textContent = message;
  toast.classList.remove("hidden", "bg-slate-900", "bg-rose-700");
  toast.classList.add(isError ? "bg-rose-700" : "bg-slate-900");
  window.clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => toast.classList.add("hidden"), 2400);
}

async function trackProduct(item, button) {
  button.disabled = true;
  trackFeedback.textContent = "";
  try {
    const { response, data } = await fetchApiJson("/api/tracked", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        query: currentQuery,
        title: item.title,
        price: Number(item.price),
        store: item.store || "Unknown store",
        link: item.link || "",
        image: item.image || "",
        rating: item.rating == null ? null : Number(item.rating),
        target_price: Math.round(Number(item.price) * 0.9 * 100) / 100,
      }),
    });
    if (!response.ok) throw new Error(data.detail || `Could not track price (${response.status})`);
    trackFeedback.textContent = "Price saved to Tracked Deals.";
    trackFeedback.classList.remove("text-rose-600");
    trackFeedback.classList.add("text-emerald-700");
    await refreshTrackedDeals();
    renderProducts();
    renderBestDeal();
  } catch (error) {
    trackFeedback.textContent = error.message;
    trackFeedback.classList.remove("text-emerald-700");
    trackFeedback.classList.add("text-rose-600");
  } finally {
    button.disabled = false;
  }
}

async function refreshTrackedDeals() {
  try {
    const { response, data } = await fetchApiJson("/api/tracked");
    if (!response.ok) throw new Error(data.detail || `Could not load tracked deals (${response.status})`);
    trackedDeals = Array.isArray(data.results) ? data.results : [];
    trackedByKey = new Map(
      trackedDeals.map((deal) => [trackedIdentity(deal, deal.query), deal.id])
    );
    trackedCount.textContent = String(trackedDeals.length);
    renderTrackedDeals();
    return true;
  } catch (error) {
    trackedStatus.textContent = error.message;
    trackedStatus.classList.add("text-rose-600");
    return false;
  }
}

function renderTrackedDeals() {
  trackedStatus.classList.remove("text-rose-600");
  trackedStatus.textContent = trackedDeals.length
    ? `${trackedDeals.length} saved deal${trackedDeals.length === 1 ? "" : "s"}`
    : "No tracked deals yet. Use Track Price on a product to save it here.";
  if (!trackedDeals.length) {
    trackedList.innerHTML = "";
    return;
  }
  trackedList.innerHTML = trackedDeals.map((deal) => {
    const imageUrl = imageProxyUrl(deal.image);
    return `
      <article class="flex items-center gap-3 rounded-xl border border-slate-200 p-3 sm:p-4">
        ${imageUrl
          ? `<img src="${escapeHtml(imageUrl)}" alt="" referrerpolicy="no-referrer" class="h-14 w-14 rounded-lg bg-slate-50 object-contain" loading="lazy" onerror="this.hidden=true;this.nextElementSibling.classList.remove('hidden')">${productImageFallback("hidden grid h-14 w-14 shrink-0 place-items-center rounded-lg bg-violet-50 text-slate-300")}`
          : productImageFallback("grid h-14 w-14 shrink-0 place-items-center rounded-lg bg-violet-50 text-slate-300")}
        <div class="min-w-0 flex-1">
          <p class="truncate text-sm font-bold text-slate-800">${escapeHtml(deal.title)}</p>
          <p class="mt-1 text-xs text-slate-500">${escapeHtml(deal.store)} · ${escapeHtml(deal.query)}</p>
          <p class="mt-1 text-sm font-extrabold text-violet-700">${escapeHtml(deal.formatted_price || formatRupees(deal.price))}</p>
          <label class="mt-2 flex items-center gap-2 text-xs font-semibold text-slate-500">Target
            <input data-target-price="${Number(deal.id)}" type="number" min="0.01" step="0.01" value="${Number(deal.target_price || Number(deal.price) * 0.9).toFixed(2)}" class="h-8 w-28 rounded-lg border border-slate-200 px-2 text-sm text-slate-700" aria-label="Target price for ${escapeHtml(deal.title)}">
          </label>
        </div>
        <button type="button" data-save-target="${Number(deal.id)}" class="rounded-lg border border-violet-200 px-3 py-2 text-xs font-bold text-violet-700 hover:bg-violet-50">Save target</button>
        <button type="button" data-remove-tracked="${Number(deal.id)}" class="rounded-lg px-3 py-2 text-xs font-bold text-rose-600 hover:bg-rose-50">Remove</button>
      </article>`;
  }).join("");
}

async function updateTrackedTarget(id, value) {
  const targetPrice = Number(value);
  if (!Number.isFinite(targetPrice) || targetPrice <= 0) {
    trackedStatus.textContent = "Enter a target price greater than zero.";
    trackedStatus.classList.add("text-rose-600");
    return;
  }
  try {
    const { response, data } = await fetchApiJson(`/api/tracked/${encodeURIComponent(id)}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ target_price: targetPrice }),
    });
    if (!response.ok) throw new Error(data.detail || `Could not update target price (${response.status})`);
    await refreshTrackedDeals();
    showToast("Target price updated.");
  } catch (error) {
    trackedStatus.textContent = error.message;
    trackedStatus.classList.add("text-rose-600");
  }
}

async function removeTrackedDeal(id) {
  try {
    const { response, data } = await fetchApiJson(
      `/api/tracked/${encodeURIComponent(id)}`,
      { method: "DELETE" },
    );
    if (!response.ok) throw new Error(data.detail || `Could not remove deal (${response.status})`);
    await refreshTrackedDeals();
    renderProducts();
  } catch (error) {
    trackedStatus.textContent = error.message;
    trackedStatus.classList.add("text-rose-600");
  }
}

async function loadRecentSearches() {
  try {
    let result = await fetchCachedApiJson("/api/recent-searches?limit=10");
    let response = result.response;
    if (response.status === 404) {
      result = await fetchCachedApiJson("/api/recent?limit=10");
      response = result.response;
    }
    const { data } = result;
    if (!response.ok) throw new Error(data.detail || `Could not load recent searches (${response.status})`);
    const storedSearches = Array.isArray(data.results) ? data.results : [];
    const localSearches = readLocalRecentSearches();
    const localByQuery = new Map(
      localSearches.map((item) => [String(item.query || "").toLocaleLowerCase(), item])
    );
    if (storedSearches.length) {
      const storedQueries = new Set(storedSearches.map((item) => String(item.query || "").toLocaleLowerCase()));
      recentSearches = storedSearches.map((item) => {
        const local = localByQuery.get(String(item.query || "").toLocaleLowerCase()) || {};
        return {
          ...item,
          title: item.title || local.title || item.query,
          image: item.image || local.image || "",
          lowest_price: item.lowest_price ?? local.lowest_price ?? null,
          formatted_price: item.formatted_price || local.formatted_price || null,
          store: item.store || local.store || null,
        };
      });
      recentSearches.push(...localSearches.filter(
        (item) => !storedQueries.has(String(item.query || "").toLocaleLowerCase())
      ));
      recentSearches = recentSearches.slice(0, 10);
    } else {
      recentSearches = localSearches;
    }
    renderRecentSearches();
  } catch (error) {
    console.warn("Could not load recent searches from the API; using browser history.", error);
    recentSearches = readLocalRecentSearches();
    renderRecentSearches();
  }
}

function renderRecentSearches() {
  const pricedSearches = recentSearches.filter((item) =>
    Number.isFinite(Number(item.lowest_price)) && Number(item.lowest_price) > 0
  );
  if (!pricedSearches.length) {
    document.getElementById("home-recent-list").innerHTML =
      '<p class="rounded-xl border border-dashed border-slate-300 bg-white px-5 py-4 text-sm text-slate-500">No recent searches with a verified price are available yet.</p>';
    return;
  }
  document.getElementById("home-recent-list").innerHTML = pricedSearches.map((item) => {
    const imageUrl = imageProxyUrl(item.image);
    const image = imageUrl
      ? `<img src="${escapeHtml(imageUrl)}" alt="${escapeHtml(item.title || item.query)}" referrerpolicy="no-referrer" loading="lazy" class="h-full w-full rounded-lg bg-white object-contain p-2" onerror="this.hidden=true;this.nextElementSibling.classList.remove('hidden')">${productImageFallback("hidden grid h-full w-full place-items-center text-slate-300")}`
      : productImageFallback();
    const price = formatRupees(item.lowest_price);
    return `
      <button type="button" data-recent-query="${escapeHtml(item.query)}" data-recent-category="${escapeHtml(item.category)}" class="overflow-hidden rounded-2xl border border-slate-200 bg-white text-left shadow-sm transition hover:-translate-y-0.5 hover:border-violet-200 hover:shadow-md">
        <span class="relative flex h-36 items-center justify-center bg-white p-4">${image}</span>
        <span class="block p-4">
          <span class="block truncate text-sm font-bold text-slate-800">${escapeHtml(item.title || item.query)}</span>
          <span class="mt-1 block truncate text-xs text-slate-500">Searched: ${escapeHtml(item.query)}</span>
          <span class="mt-3 flex items-center justify-between gap-2">
            <span class="font-extrabold text-violet-700">${escapeHtml(price)}</span>
            <span class="max-w-28 truncate rounded-full bg-slate-100 px-2.5 py-1 text-[10px] font-bold text-slate-600">${escapeHtml(item.store || "Compare again")}</span>
          </span>
        </span>
      </button>`;
  }).join("");
}

function readLocalRecentSearches() {
  try {
    const key = recentStorageKey();
    const legacy = currentUser ? "[]" : localStorage.getItem("pricewise.recentSearches") || "[]";
    const saved = JSON.parse(localStorage.getItem(key) || legacy);
    return Array.isArray(saved) ? saved : [];
  } catch (error) {
    console.warn("Could not read browser recent-search history.", error);
    return [];
  }
}

function clearAccountSensitiveCaches() {
  try {
    for (const key of Object.keys(sessionStorage)) {
      if (key.startsWith("pricewise.api:") || key.startsWith("pricewise.search:")) {
        sessionStorage.removeItem(key);
      }
    }
  } catch (error) {
    console.warn("Could not clear account-specific browser caches.", error);
  }
}

function renderAuthControls() {
  const signedIn = Boolean(currentUser);
  document.getElementById("auth-open").classList.toggle("hidden", signedIn);
  document.getElementById("auth-user-menu").classList.toggle("hidden", !signedIn);
  document.getElementById("auth-user-name").textContent = signedIn ? currentUser.name : "";
  document.getElementById("drawer-auth-open").classList.toggle("hidden", signedIn);
  document.getElementById("drawer-auth-signout").classList.toggle("hidden", !signedIn);
}

async function setCurrentUser(user) {
  const oldId = currentUser ? currentUser.id : null;
  const newId = user ? user.id : null;
  currentUser = user || null;
  renderAuthControls();
  if (oldId !== newId) clearAccountSensitiveCaches();
  await Promise.all([refreshTrackedDeals(), loadRecentSearches()]);
}

async function loadCurrentUser() {
  try {
    const { response, data } = await fetchApiJson("/api/auth/me");
    if (!response.ok) throw new Error(data.detail || `Could not check the signed-in user (${response.status})`);
    currentUser = data.user || null;
    clearAccountSensitiveCaches();
    renderAuthControls();
  } catch (error) {
    console.warn("Could not restore the Pricewise account session.", error);
    currentUser = null;
    clearAccountSensitiveCaches();
    renderAuthControls();
  }
  await Promise.all([refreshTrackedDeals(), loadRecentSearches()]);
}

function openAuthModal(mode) {
  setAuthMode(mode);
  document.getElementById("auth-feedback").textContent = "";
  const modal = document.getElementById("auth-modal");
  modal.classList.remove("hidden");
  document.getElementById("auth-email").focus();
  document.body.classList.add("overflow-hidden");
}

function closeAuthModal() {
  document.getElementById("auth-modal").classList.add("hidden");
  if (navigationDrawer.classList.contains("-translate-x-full")) {
    document.body.classList.remove("overflow-hidden");
  }
}

function setAuthMode(mode) {
  authMode = mode === "signup" ? "signup" : "login";
  const signup = authMode === "signup";
  document.getElementById("auth-modal-title").textContent = signup ? "Create your account" : "Sign In";
  document.getElementById("auth-name-field").classList.toggle("hidden", !signup);
  document.getElementById("auth-name").required = signup;
  document.getElementById("auth-password").minLength = signup ? 8 : 1;
  document.getElementById("auth-password").autocomplete = signup ? "new-password" : "current-password";
  document.getElementById("auth-submit").textContent = signup ? "Create Account" : "Sign In";
  document.getElementById("auth-mode-login").className = signup
    ? "rounded-lg px-3 py-2 text-sm font-bold text-slate-500"
    : "rounded-lg bg-white px-3 py-2 text-sm font-bold text-violet-700 shadow-sm";
  document.getElementById("auth-mode-signup").className = signup
    ? "rounded-lg bg-white px-3 py-2 text-sm font-bold text-violet-700 shadow-sm"
    : "rounded-lg px-3 py-2 text-sm font-bold text-slate-500";
  document.getElementById("auth-feedback").textContent = "";
}

async function submitAuthForm(event) {
  event.preventDefault();
  const feedback = document.getElementById("auth-feedback");
  const submitButton = document.getElementById("auth-submit");
  submitButton.disabled = true;
  feedback.textContent = "";
  try {
    const signup = authMode === "signup";
    const body = {
      email: document.getElementById("auth-email").value.trim(),
      password: document.getElementById("auth-password").value,
    };
    if (signup) body.name = document.getElementById("auth-name").value.trim();
    const { response, data } = await fetchApiJson(`/api/auth/${signup ? "signup" : "login"}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!response.ok) throw new Error(data.detail || `Authentication failed (${response.status})`);
    await setCurrentUser(data.user);
    closeAuthModal();
    showToast(signup ? "Your account is ready." : "Welcome back.");
  } catch (error) {
    feedback.textContent = error.message;
  } finally {
    submitButton.disabled = false;
  }
}

async function signOut() {
  try {
    const { response, data } = await fetchApiJson("/api/auth/logout", { method: "POST" });
    if (!response.ok) throw new Error(data.detail || `Could not sign out (${response.status})`);
    await setCurrentUser(null);
    closeDrawer();
    showToast("You have signed out.");
  } catch (error) {
    showToast(error.message, true);
  }
}

function saveLocalRecentSearch(query, category, results) {
  const pricedResults = results.filter((item) => Number.isFinite(Number(item.price)) && Number(item.price) > 0);
  const lowest = pricedResults.reduce((best, item) =>
    !best || Number(item.price) < Number(best.price) ? item : best, null);
  const entry = {
    query,
    category,
    title: lowest ? lowest.title : query,
    image: lowest ? lowest.image : "",
    lowest_price: lowest ? Number(lowest.price) : null,
    formatted_price: lowest ? formatRupees(lowest.price) : null,
    store: lowest ? lowest.store : null,
  };
  try {
    const saved = readLocalRecentSearches().filter(
      (item) => String(item.query || "").toLocaleLowerCase() !== query.toLocaleLowerCase()
    );
    localStorage.setItem(recentStorageKey(), JSON.stringify([entry, ...saved].slice(0, 10)));
  } catch (error) {
    console.warn("Could not save browser recent-search history.", error);
  }
}

function recentStorageKey() {
  return `pricewise.recentSearches:${currentUser ? currentUser.id : "anonymous"}`;
}

async function loadPriceTrends(query) {
  const status = document.getElementById("price-trends-status");
  const chartWrap = document.getElementById("price-chart-wrap");
  populateTrendsProductOptions(query);
  const selector = document.getElementById("trends-product-select");
  if ([...selector.options].some((option) => option.value === query)) selector.value = query;
  document.getElementById("price-trends-title").textContent = `30-day price history · ${query}`;
  status.textContent = "Loading observed price history...";
  chartWrap.classList.add("hidden");
  try {
    let { response, data } = await fetchApiJson(
      `/api/trends?q=${encodeURIComponent(query)}&days=30`
    );
    if (!response.ok) throw new Error(data.detail || `Could not load price history (${response.status})`);
    let points = Array.isArray(data.results) ? data.results : [];
    if (!points.length) {
      status.textContent = "Fetching a live comparison to start this product's price history...";
      const live = await fetchApiJson(
        `/api/search?q=${encodeURIComponent(query)}&category=all`,
        {},
        30000
      );
      if (!live.response.ok) {
        throw new Error(live.data.detail || `Could not fetch live prices (${live.response.status})`);
      }
      const refreshed = await fetchApiJson(
        `/api/trends?q=${encodeURIComponent(query)}&days=30`
      );
      if (!refreshed.response.ok) {
        throw new Error(refreshed.data.detail || `Could not reload price history (${refreshed.response.status})`);
      }
      points = Array.isArray(refreshed.data.results) ? refreshed.data.results : [];
      if (!points.length) {
        status.textContent = "No verified prices were returned, so there is no history to chart yet.";
        return;
      }
    }
    status.textContent = `${points.length} daily observation${points.length === 1 ? "" : "s"} recorded in the last 30 days.`;
    chartWrap.classList.remove("hidden");
    renderPriceChart(points);
  } catch (error) {
    status.textContent = error.message;
    chartWrap.classList.add("hidden");
  }
}

function populateTrendsProductOptions(preferred) {
  const selector = document.getElementById("trends-product-select");
  const products = [...new Set([
    preferred,
    currentQuery,
    ...recentSearches.map((item) => item.query),
    "iPhone 15",
    "Samsung Galaxy S24",
    "Nike Air Force 1",
  ].map((item) => String(item || "").trim()).filter(Boolean))];
  selector.innerHTML = products.map((product) =>
    `<option value="${escapeHtml(product)}">${escapeHtml(product)}</option>`
  ).join("");
  if (products.includes(preferred)) selector.value = preferred;
}

function renderPriceChart(points) {
  if (typeof Chart === "undefined") {
    throw new Error("Chart.js could not be loaded. Check your connection and try again.");
  }
  const canvas = document.getElementById("price-history-chart");
  const validPoints = points
    .map((point) => ({ date: point.recorded_date, price: Number(point.price) }))
    .filter((point) => point.date && Number.isFinite(point.price) && point.price > 0)
    .sort((first, second) => first.date.localeCompare(second.date));
  if (!validPoints.length) throw new Error("No valid daily prices are available to chart.");
  if (priceHistoryChart) priceHistoryChart.destroy();
  const currency = new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    maximumFractionDigits: 0,
  });
  const dateFormatter = new Intl.DateTimeFormat("en-IN", {
    day: "numeric",
    month: "short",
  });
  const fullDateFormatter = new Intl.DateTimeFormat("en-IN", {
    day: "numeric",
    month: "long",
    year: "numeric",
    timeZone: "UTC",
  });
  priceHistoryChart = new Chart(canvas, {
    type: "line",
    data: {
      labels: validPoints.map((point) => point.date),
      datasets: [{
        label: "Lowest observed price",
        data: validPoints.map((point) => point.price),
        borderColor: "#6758e8",
        borderWidth: 3,
        pointRadius: validPoints.length > 1 ? 3 : 5,
        pointHoverRadius: 6,
        pointBackgroundColor: "#6758e8",
        fill: true,
        backgroundColor(context) {
          const { ctx, chartArea } = context.chart;
          if (!chartArea) return "rgba(103, 88, 232, 0.16)";
          const gradient = ctx.createLinearGradient(0, chartArea.top, 0, chartArea.bottom);
          gradient.addColorStop(0, "rgba(103, 88, 232, 0.28)");
          gradient.addColorStop(1, "rgba(103, 88, 232, 0.02)");
          return gradient;
        },
        tension: 0.28,
      }],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { intersect: false, mode: "index" },
      plugins: {
        legend: { display: false },
        tooltip: {
          callbacks: {
            title(items) {
              const date = items[0]?.label;
              return date ? fullDateFormatter.format(new Date(`${date}T00:00:00Z`)) : "";
            },
            label(context) {
              return `Lowest price: ${currency.format(context.parsed.y)}`;
            },
          },
        },
      },
      scales: {
        x: {
          grid: { display: false },
          ticks: {
            maxTicksLimit: 8,
            callback(value) {
              const date = this.getLabelForValue(value);
              return dateFormatter.format(new Date(`${date}T00:00:00Z`));
            },
          },
        },
        y: {
          beginAtZero: false,
          ticks: { callback(value) { return currency.format(value); } },
          grid: { color: "rgba(148, 163, 184, 0.16)" },
        },
      },
    },
  });
}

function trackedIdentity(item, query) {
  return [query, item.title, item.store, item.link || ""]
    .map((value) => String(value || "").trim().toLocaleLowerCase())
    .join("\u001f");
}

function dealLink(item, label) {
  const href = safeDealUrl(item.link);
  if (!href) {
    return `<span class="inline-flex shrink-0 items-center justify-center rounded-xl bg-slate-100 px-4 py-2.5 text-xs font-bold text-slate-400">${label} unavailable</span>`;
  }
  return `<a href="${escapeHtml(href)}" target="_blank" rel="noopener noreferrer"
    class="inline-flex shrink-0 items-center justify-center rounded-xl ${label === "View deal" ? "bg-slate-900 px-4 py-2.5 text-xs text-white hover:bg-slate-700" : "bg-white px-4 py-2.5 text-xs text-violet-700 hover:bg-violet-50"} font-bold">${label}</a>`;
}

function safeDealUrl(value) {
  try {
    const url = new URL(String(value || ""));
    return url.protocol === "https:" || url.protocol === "http:" ? url.href : "";
  } catch {
    return "";
  }
}

function formatRupees(value) {
  const price = Number(value);
  return Number.isFinite(price)
    ? new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 2 }).format(price)
    : "Price unavailable";
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, (character) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  })[character]);
}

loadHomeProducts();
