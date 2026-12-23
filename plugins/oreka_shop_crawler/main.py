"""
Oreka Shop Crawler - CrawlFlow Python Plugin

Crawl toan bo san pham tu mot shop tren oreka.vn,
parse du lieu va xuat ra file Excel voi co che append + check trung.

Flow:
  1. preprocess_data() - Lay storeId qua GraphQL, phan trang searchProducts, luu product URL vao DB
  2. fetch_data() - Crawl chi tiet tung san pham qua GraphQL getProduct, tra ve item product
  3. process_data() - Chuan hoa du lieu
  4. export_data()  - Excel + dedup + cap nhat progress

API (Next.js + Apollo GraphQL):
  GET_STORE:    query { getStore(slug: "muabansachcuvn") { id name slug } }
  SEARCH:       query { searchProducts(storeId: "...", offset: 0, limit: 20) { totalCount nodes { ... } } }
  GET_PRODUCT:  query { getProduct(id: 123) { id name priceMin priceMax ... } }

Config:
  shop_url: str (bat buoc)  - URL cua shop, VD: https://www.oreka.vn/store/muabansachcuvn
  max_pages: int (mặc định: 0 = không giới hạn)
  delay_ms: int (mặc định: 1000)
  output_dir: str (mặc định: thu muc hien tai)
  project_id: str (tu dong truyen tu service)

KET QUA TRA VE (fetch_data tra ve JSON array, moi phan tu la 1 san pham):
    {
    "url": "https://www.oreka.vn/san-pham/ten-san-pham/oreka123",
    "name": "Ten san pham",
    "price": 299000,
    "old_price": 399000,
    "image": "",
    "sku": "SP001",
    "description": "Mo ta san pham...",
    "specs": {},
    "category": "Danh muc",
    "availability": "Con hang",
    "stock": "1",
    "crawled_at": "2026-07-02T12:00:00"
  }

XUAT EXCEL/CSV:
  Cot: STT, Gia bia, Gia ban, Ton kho, Don vi,
       Khoi luong (g), Kich thuoc, Tinh trang, Nam XB,
       Thuong hieu, Ten sach, Danh muc
"""

import json
import hashlib
import math
import time
import os
import re
import urllib.parse
import urllib.request
from datetime import datetime


GRAPHQL_ENDPOINT = "https://www.oreka.vn/api/v2/graphql"
OREKA_ORIGIN = "https://www.oreka.vn"

# Next.js (App Router) listing page renders data in RSC flight chunks:
#   self.__next_f.push([1,"..."])
# The cards themselves are not in <a href> anymore. Product records live in
# the Apollo cache inside the flight payload under keys "ProductSchema:<id>"
# and are referenced by "searchProducts({...})" / "searchProductsV2({...})".
#
# Store page also carries the store record in the same flight payload:
#   "getStore({\"slug\":\"...\"})":{"__ref":"Store:<uuid>"}
_NEXT_F_PUSH_RE = re.compile(
    r'self\.__next_f\.push\(\[1,\s*"((?:[^"\\]|\\.)*)"\]\)', re.DOTALL
)

# GraphQL searchProducts limits: limit max = 100, offset window = 10000.
OREKA_SEARCH_LIMIT = 100
OREKA_MAX_RESULT_WINDOW = 10000


def _graphql(query, variables=None):
    """Goi Oreka GraphQL API, tra ve parsed JSON response."""
    payload = {"query": query}
    if variables:
        payload["variables"] = variables
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        GRAPHQL_ENDPOINT,
        data=data,
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/120.0 Safari/537.36",
            "Origin": "https://www.oreka.vn",
            "Referer": "https://www.oreka.vn/",
            "apollographql-client-name": "crawlflow",
            "apollographql-client-version": "1.0.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        body = resp.read().decode("utf-8")
        return json.loads(body)


def _get_store_id(slug):
    """Lay store ID tu GraphQL getStore(slug). Tra ve None neu khong tim thay."""
    try:
        result = _graphql('query { getStore(slug: "%s") { id name slug } }' % slug)
        errors = result.get("errors")
        if errors:
            crawlflow.log(f"[OrekaShop] GraphQL getStore error: {errors}", "warn")
            return None
        store = result.get("data", {}).get("getStore")
        if store and store.get("id"):
            return str(store["id"])
    except Exception as e:
        crawlflow.log(f"[OrekaShop] GraphQL getStore exception: {e}", "error")
    return None


def _extract_store_slug(url):
    """Trich store slug tu URL: https://www.oreka.vn/store/muabansachcuvn -> muabansachcuvn"""
    m = re.search(r'/store/([A-Za-z0-9\-\.]+)', url)
    if m:
        return m.group(1)
    parsed = urllib.parse.urlparse(url)
    qs = urllib.parse.parse_qs(parsed.query)
    if "slug" in qs:
        return qs["slug"][0]
    return None


def _decode_next_flight(html):
    """Decode Next.js App Router RSC flight chunks embedded in HTML."""
    parts = []
    for m in _NEXT_F_PUSH_RE.finditer(html or ""):
        try:
            parts.append(json.loads('"' + m.group(1) + '"'))
        except Exception:
            continue
    return "".join(parts)


def _extract_store_id_from_html(html):
    """Lay storeId tu HTML store page (Next.js RSC flight + Apollo cache).

    Data nam trong cac chunk self.__next_f.push([1,"..."]), khong con trong
    __NEXT_DATA__ / __APOLLO_STATE__ nhu ban Next.js Pages Router cu.
    """
    if not html:
        return None
    texts = [html]
    flight = _decode_next_flight(html)
    if flight:
        texts.insert(0, flight)
    for text in texts:
        # "getStore({\"slug\":...})":{"__ref":"Store:<uuid>"}
        m = re.search(r'getStore\([^)]*\)"\s*:\s*\{\s*"__ref"\s*:\s*"Store:([^"]+)"', text)
        if m:
            return m.group(1).strip()
        # "Store:<uuid>":{"__typename":"Store","id":"<uuid>"...}
        m = re.search(r'"Store:([a-fA-F0-9\-]{36})"\s*:\s*\{', text)
        if m:
            return m.group(1).strip()
        m = re.search(r'Store:([a-fA-F0-9\-]{36})', text)
        if m:
            return m.group(1).strip()
        m = re.search(r'"storeId"\s*:\s*"([a-fA-F0-9\-]{36})"', text)
        if m:
            return m.group(1).strip()
    return None


def _resolve_store_id(source_url):
    """Lay storeId tu URL listing, GraphQL getStore(slug), hoac HTML store page."""
    parsed = urllib.parse.urlparse(source_url)
    qs = urllib.parse.parse_qs(parsed.query)
    if qs.get("storeId"):
        return qs["storeId"][0].strip()

    slug = _extract_store_slug(source_url)
    if not slug:
        return None

    store_id = _get_store_id(slug)
    if store_id:
        return store_id

    # Fallback: doc HTML store page va parse RSC flight data.
    store_url = source_url if "/store/" in source_url else "%s/store/%s" % (OREKA_ORIGIN, slug)
    try:
        req = urllib.request.Request(
            store_url,
            headers={
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/120.0 Safari/537.36",
                "Accept": "text/html,application/xhtml+xml",
            },
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            html = resp.read().decode("utf-8", "ignore")
        store_id = _extract_store_id_from_html(html)
        if store_id:
            crawlflow.log("[OrekaShop] storeId lay tu HTML Next.js flight: %s" % store_id, "info")
            return store_id
    except Exception as e:
        crawlflow.log("[OrekaShop] Loi doc HTML store page: %s" % e, "warn")
    return None


def _search_products(store_id, offset, limit, min_date=None, max_date=None):
    """Goi GraphQL searchProducts (XHR API cua Oreka listing page).

    API: POST https://www.oreka.vn/api/v2/graphql
    - limit toi da 100
    - offset phai < 10000 (window gioi han cua backend/Elasticsearch)
    - minDate / maxDate (DateTime, ISO8601) loc theo createdAt (inclusive).
    Tra ve (total_count, nodes_list).
    """
    query = (
        'query SearchProducts($storeId:String!,$offset:Float!,$limit:Float!, '
        '$minDate:DateTime,$maxDate:DateTime) { '
        'searchProducts(storeId:$storeId, offset:$offset, limit:$limit, '
        'minDate:$minDate, maxDate:$maxDate) { totalCount nodes { '
        'id title url priceMin priceMax orekaNo status createdAt '
        'previewSkus { price quantity discountPrice } '
        'media { large } '
        'previewMedia { large medium } '
        'categories { id name key } '
        '} } }'
    )
    variables = {
        "storeId": store_id,
        "offset": int(offset),
        "limit": int(limit),
    }
    if min_date:
        variables["minDate"] = min_date
    if max_date:
        variables["maxDate"] = max_date
    try:
        result = _graphql(query, variables)
        errors = result.get("errors")
        if errors:
            crawlflow.log(f"[OrekaShop] GraphQL searchProducts error: {errors}", "warn")
            return 0, []
        data = result.get("data", {}).get("searchProducts") or {}
        total = int(data.get("totalCount") or 0)
        nodes = data.get("nodes") or []
        return total, nodes
    except Exception as e:
        crawlflow.log(f"[OrekaShop] GraphQL searchProducts exception: {e}", "error")
        return 0, []


def _get_product_detail(product_id):
    """Goi getProduct GraphQL de lay chi tiet san pham (tuy chon)."""
    query = (
        'query GetProduct($id:Float!) { getProduct(id: $id) { '
        'id name title url priceMin priceMax orekaNo province district status description createdAt '
        'previewMedia { large medium } previewSkus { price quantity discountPrice } '
        'skus { id price quantity skuNo } categories { id name key } '
        'media { large medium small url } '
        '} }'
    )
    try:
        result = _graphql(query, {"id": float(product_id)})
        errors = result.get("errors")
        if errors:
            crawlflow.log(f"[OrekaShop] GraphQL getProduct({product_id}) error: {errors}", "warn")
            return None
        return result.get("data", {}).get("getProduct")
    except Exception as e:
        crawlflow.log(f"[OrekaShop] GraphQL getProduct({product_id}) exception: {e}", "error")
        return None


def _product_url(node_or_id, category_name="", product_name=""):
    """Lay URL chi tiet san pham dung tu field `url` cua GraphQL node.

    URL moi co dang /san-pham/<slug>/oreka<id>; san pham cu van co the la
    /mua-ban-<cat>/<slug>--detail/<id>. Luon uu tien node['url'].
    """
    if isinstance(node_or_id, dict):
        url = (node_or_id.get("url") or "").strip()
        if url:
            if url.startswith("http://") or url.startswith("https://"):
                return url
            return OREKA_ORIGIN + "/" + url.lstrip("/")
        pid = node_or_id.get("id")
    else:
        pid = node_or_id
    slug = re.sub(r'[^a-z0-9]+', '-', str(product_name or "").strip().lower()).strip('-')
    if not slug:
        slug = str(pid)
    return "%s/san-pham/%s/oreka%s" % (OREKA_ORIGIN, slug, pid)


def _normalize_product(node):
    """Chuyen GraphQL ProductSchema node sang dinh dang item cua CrawlFlow."""
    skus = node.get("previewSkus") or node.get("skus") or []
    sku_no = ""
    price = None
    old_price = 0
    stock = ""
    for s in skus:
        if isinstance(s, dict):
            if not sku_no and s.get("skuNo"):
                sku_no = str(s.get("skuNo")).strip()
            if price is None and s.get("price") is not None:
                price = _safe_float(s.get("price"))
            try:
                q = int(s.get("quantity") or 0)
            except (TypeError, ValueError):
                q = 0
            if q > 0 and not stock:
                stock = str(q)
            try:
                disc = _safe_float(s.get("discountPrice"))
            except Exception:
                disc = 0
            if disc > old_price:
                old_price = disc
    if price is None:
        price = _safe_float(node.get("priceMin"))
    if price <= 0:
        price = _safe_float(node.get("priceMin"))
    price_max = _safe_float(node.get("priceMax"))
    if old_price <= price and price_max > price:
        old_price = price_max
    if not stock:
        stock = "1"

    # Categories: GraphQL returns list objects; old shape used `category` dict.
    category = ""
    cats = node.get("categories") or []
    cat_names = []
    for c in cats:
        if isinstance(c, dict) and c.get("name"):
            cat_names.append(str(c.get("name")).strip())
        elif isinstance(c, str) and c.strip():
            cat_names.append(c.strip())
    if cat_names:
        category = ";".join(cat_names)
    elif isinstance(node.get("category"), dict) and node["category"].get("name"):
        category = str(node["category"]["name"]).strip()

    # Media: `media` la gallery day du (10-21 anh/san pham),
    # `previewMedia` chi la 1 anh preview. Dung media truoc, previewMedia phu.
    images = []
    seen_media = set()
    for m in list(node.get("media") or []) + list(node.get("previewMedia") or []):
        if not isinstance(m, dict):
            continue
        u = m.get("large") or m.get("medium") or m.get("small") or m.get("url") or ""
        if not u:
            continue
        u = _upgrade_oreka_image(u)
        if u in seen_media:
            continue
        seen_media.add(u)
        images.append(u)
    image = images[0] if images else ""

    availability = "Còn hàng"
    status = node.get("status") or ""
    if status and str(status).lower() not in ("available", "còn hàng", "con hang", "active"):
        availability = str(status)

    name = (node.get("title") or node.get("name") or "").strip()
    return {
        "url": _product_url(node),
        "name": name,
        "price": price,
        "old_price": old_price if old_price > 0 else 0,
        "image": image,
        "images": images,
        "sku": sku_no,
        "description": (node.get("description") or "").strip(),
        "specs": {},
        "category": category,
        "availability": availability,
        "stock": stock,
        "stock_quantity": stock,
        "crawled_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "product_id": node.get("id"),
    }


def _iter_store_search_pages(store_id, log_prefix="[OrekaShop]", max_pages=0, delay_ms=1000):
    """Paginate products of a store from GraphQL searchProducts.

    - limit = 100 (max API cho phep), page = 100 items.
    - Backend chi tra data khi offset < 10000 => toi da 10000 san pham/luot.
    - Neu shop > 10000 san pham: chi lay toi da 10000 san pham dau tien
      (API khong ho tro sort, nen khong the chia theo createdAt de lay them).
    Yield dict: {page_num, offset, nodes, total_count, total_pages, min_date, max_date}.
    """
    limit = OREKA_SEARCH_LIMIT
    capacity = (OREKA_MAX_RESULT_WINDOW // limit) * limit  # 10000
    pages_yielded = 0

    def do_search(offset, lim=limit, min_date=None, max_date=None):
        nonlocal pages_yielded
        if pages_yielded > 0 and delay_ms > 0:
            time.sleep(delay_ms / 1000.0)
        return _search_products(store_id, offset, lim, min_date=min_date, max_date=max_date)

    total_count, nodes = do_search(0)
    if not total_count and not nodes:
        crawlflow.log("%s Khong lay duoc danh sach san pham tu GraphQL" % log_prefix, "warn")
        return

    crawlflow.log(
        "%s Tong so san pham: %d | page size: %d" % (log_prefix, total_count, limit),
        "info",
    )

    effective_limit = min(total_count, capacity)
    pages_in_range = int(math.ceil(effective_limit / float(limit)))

    offset = 0
    page_num = 1
    page_nodes = nodes
    while offset < effective_limit:
        if max_pages and page_num > max_pages:
            break
        if page_num > 1:
            _, page_nodes = do_search(offset)
            if not page_nodes:
                break
        pages_yielded += 1
        yield {
            "page_num": page_num,
            "offset": offset,
            "nodes": page_nodes,
            "total_count": total_count,
            "total_pages": pages_in_range,
            "min_date": None,
            "max_date": None,
        }
        offset += limit
        page_num += 1
        if offset >= effective_limit:
            break

    if total_count > capacity:
        crawlflow.log(
            "%s Shop co %d san pham > %d (gioi han offset cua API). Da lay toi da %d san pham dau tien."
            % (log_prefix, total_count, capacity, capacity),
            "warn",
        )


def register_presets():
    """Register preset for Oreka Shop Crawler plugin."""
    preset = {
        "id": "oreka-shop-crawler",
        "name": "Oreka Shop Crawler",
        "description": "Crawl sản phẩm từ shop oreka.vn qua GraphQL API, export ra Excel",
        "icon": "ShoppingCartIcon",
        "icon_color": "#10b981",
        "project_settings": {
            "name": "",
            "description": "Crawl sản phẩm từ shop oreka.vn",
            "enabled": True,
            "crawlDelay": 1000,
            "userAgent": "CrawlFlow/1.0",
            "concurrency": 1,
            "executionMode": "queue",
            "groupExport": True,
            "groupFormat": "name",
            "refreshStrategy": "refresh",
            "updateMethod": "check_first_page_until_duplicate",
            "refreshInterval": 3600
        },
        "nodes": [
            {
                "id": "ds-oreka",
                "type": "start",
                "position": {"x": 50, "y": 50},
                "data": {
                    "pluginConfig": {"shop_url": ""},
                    "pluginSourceType": "oreka-shop-crawler",
                    "sourceType": "url",
                    "sourceValue": "",
                    "urlSettings": {
                        "httpClient": {
                            "clientType": "reqwest",
                            "headless": False
                        }
                    }
                },
                "deletable": True,
                "draggable": True,
                "width": 320,
                "height": 127,
                "zIndex": 0,
                "parentNode": None
            },
            {
                "id": "repository-node",
                "type": "repository",
                "position": {"x": 50, "y": 329},
                "data": {},
                "deletable": True,
                "draggable": True,
                "width": 320,
                "height": 183,
                "zIndex": 0,
                "parentNode": None,
            },
            {
                "id": "worker-1",
                "type": "worker",
                "position": {"x": 40, "y": 641},
                "data": {
                    "detectionLogic": "and",
                    "detectionRules": [],
                },
                "deletable": True,
                "draggable": True,
                "width": 320,
                "height": 211,
                "zIndex": 0,
                "parentNode": None,
            },
            {
                "id": "fetch-data-ds-oreka",
                "type": "fetchData",
                "position": {"x": 50, "y": 370},
                "data": {
                    "sourceType": "url",
                    "label": "Fetch Data (url)",
                },
                "deletable": False,
                "width": 320,
                "height": 243,
            },
            {
                "id": "proc-1",
                "type": "processor",
                "position": {"x": 52, "y": 914},
                "data": {
                    "processorType": "generate-excel-file",
                    "settings": {
                        "autoMapHeaders": True,
                        "columnMapping": {},
                        "fileName": "crawl_results_{{date}}.xlsx",
                        "includeHeader": True,
                        "sheetName": "Sheet1",
                    },
                },
                "deletable": True,
                "draggable": True,
                "width": 320,
                "height": 167,
                "zIndex": 0,
                "parentNode": None,
            },
            {
                "id": "completion-node",
                "type": "completion",
                "position": {"x": 52, "y": 1214},
                "data": {},
                "deletable": False,
                "draggable": False,
                "width": 320,
                "height": 157,
            },
        ],
        "edges": [
            {
                "id": "e-ds-fetch-data",
                "source": "ds-oreka",
                "target": "fetch-data-ds-oreka",
                "sourceHandle": None,
                "targetHandle": None,
                "type": "smoothstep",
                "animated": False,
                "data": {},
            },
            {
                "id": "e-fetch-data-repository-node",
                "source": "fetch-data-ds-oreka",
                "target": "repository-node",
                "animated": True,
            },
            {
                "id": "e-repo-worker",
                "source": "repository-node",
                "target": "worker-1",
                "sourceHandle": None,
                "targetHandle": None,
                "type": "smoothstep",
                "animated": False,
                "data": {},
            },
            {
                "id": "e-worker-proc",
                "source": "worker-1",
                "target": "proc-1",
                "sourceHandle": None,
                "targetHandle": None,
                "type": "smoothstep",
                "animated": False,
                "data": {},
            },
            {
                "id": "e-proc-1-completion-node",
                "source": "proc-1",
                "target": "completion-node",
                "type": "smoothstep",
                "animated": False,
                "data": {},
            },
        ],
    }
    return json.dumps([preset])


def register_preprocessors():
    """Dang ky preprocessor (bo qua vi plugin dung GraphQL thong truc)."""
    return json.dumps([])


def preprocess_data(data_json):
    """Lay storeId qua GraphQL/HTML, phan trang searchProducts, luu product URL vao DB.

    Tra ve [] de bao cho Rust rang item da duoc luu truc tiep vao DB.
    """
    payload = json.loads(data_json) if isinstance(data_json, str) else data_json
    source_url = payload.get("source_url", "https://www.oreka.vn")
    project_id = payload.get("project_id", "")
    db_path = payload.get("db_path", "")
    config = payload.get("config", {})
    # Force full crawl: ignore stale DB refresh_strategy=update_only so the
    # full catalog (up to 10,000 products) is always crawled, consistent with
    # the Tiki plugin behavior.
    refresh_strategy = "refresh"
    crawlflow.log(
        "[OrekaShop][preprocess] refresh_strategy=%s (forced full crawl, ignoring DB)" % refresh_strategy,
        "info",
    )

    store_id = _resolve_store_id(source_url)
    if not store_id:
        crawlflow.log("[OrekaShop][preprocess] Khong tim thay storeId tu URL/GraphQL/HTML: %s" % source_url, "warn")
        return json.dumps([])

    crawlflow.log("[OrekaShop][preprocess] storeId=%s" % store_id, "info")

    max_pages = int((config.get("max_pages") or 0) or 0)
    if max_pages < 1:
        max_pages = 0
    delay_ms = int((config.get("delay_ms") or 1000) or 1000)

    done_pages = set()
    if project_id:
        try:
            done_pages = set(crawlflow.get_done_pages(project_id))
        except Exception:
            done_pages = set()

    total_saved = 0

    for page in _iter_store_search_pages(
        store_id, log_prefix="[OrekaShop][preprocess]", max_pages=max_pages, delay_ms=delay_ms
    ):
        page_num = page["page_num"]
        offset = page["offset"]
        nodes = page["nodes"]

        if page_num in done_pages:
            crawlflow.log("[OrekaShop][preprocess] Bo qua page %d (da done, resume)" % page_num, "info")
            continue

        raw_items = []
        page_prods = []
        for node in nodes:
            pid = node.get("id")
            pname = node.get("title") or node.get("name") or ""
            purl = _product_url(node)
            if not purl:
                continue
            raw_items.append({
                "source_url": purl,
                "item_type": "url",
                "item_hash": hashlib.sha256(purl.encode("utf-8")).hexdigest(),
                "product_id": pid,
                "product_name": pname,
            })
            page_prods.append(_normalize_product(node))

        if raw_items and project_id and db_path:
            try:
                res = json.loads(crawlflow.save_raw_items(project_id, db_path, json.dumps(raw_items)))
                saved = int(res.get("inserted", 0))
                total_saved += saved
                crawlflow.log(
                    "[OrekaShop][preprocess] Trang %d (offset=%d): tim thay %d URL, luu %d URL moi (tong %d)"
                    % (page_num, offset, len(raw_items), saved, total_saved),
                    "info",
                )
            except Exception as e:
                crawlflow.log("[OrekaShop][preprocess] Loi save_raw_items: %s" % e, "warn")

        # Ghi page vao Excel NGAY (append + dedup), khong phu thuoc export cuoi.
        if page_prods:
            try:
                excel_path, csv_path, dedup_path = _resolve_excel_paths(config, source_url)
                seen_ids = _load_seen_ids(dedup_path)
                _append_products_to_excel(
                    page_prods, excel_path, csv_path, dedup_path, seen_ids,
                    label=page_num,
                )
            except Exception as e:
                crawlflow.log(
                    "[OrekaShop][preprocess] Loi ghi Excel trang %d: %s" % (page_num, e),
                    "warn",
                )

        if project_id:
            try:
                crawlflow.mark_page_done(project_id, "offset:%d" % offset, page_num, len(nodes))
            except Exception:
                pass

    crawlflow.log(
        "[OrekaShop][preprocess] Hoan tat: %d product URL da luu vao DB" % total_saved,
        "info",
    )
    return json.dumps([])


def _safe_float(val, default=0):
    try:
        cleaned = re.sub(r'[^\d.,]', '', str(val))
        cleaned = cleaned.replace('.', '').replace(',', '.')
        return float(cleaned) if cleaned else default
    except (ValueError, TypeError):
        return default


def _safe_int(val, default=0):
    try:
        return int(float(re.sub(r'[^\d]', '', str(val)))) if re.sub(r'[^\d]', '', str(val)) else default
    except (ValueError, TypeError):
        return default


def _stock_number(val, default=""):
    if val is None:
        return default
    m = re.search(r'\d+', str(val))
    return m.group(0) if m else default


def _clean_category(value):
    if value is None:
        return ""
    if isinstance(value, list):
        parts = [str(v) for v in value]
    else:
        parts = re.split(r'\s*(?:>|>>|›|»|\||;)\s*', str(value))
    cleaned = []
    for p in parts:
        q = re.sub(r'^[\s>›»]+', '', str(p))
        q = re.sub(r'[\s>›»]+$', '', q)
        q = q.replace('>', '').replace('›', '').replace('»', '').strip()
        if q:
            cleaned.append(q)
    if len(cleaned) > 2:
        cleaned = cleaned[2:]
    return ";".join(cleaned)


def _oreka_image_size_prefix_re():
    return re.compile(r'^(https?://[^/]*static\.oreka\.vn/)\d+-\d+_(.*)$')


def _upgrade_oreka_image(url):
    if not url:
        return url
    url = url.strip()
    ad_re = re.compile(r'static\.oreka\.vn/(?:[^/]+/)*_next/static/', re.IGNORECASE)
    if ad_re.search(url):
        return ""
    m = _oreka_image_size_prefix_re().match(url)
    if not m:
        return url
    return "%s800-800_%s" % (m.group(1), m.group(2))


def _upgrade_oreka_images(value):
    if value is None:
        return value
    if isinstance(value, list):
        return [u for u in (_upgrade_oreka_image(v) for v in value) if u]
    if isinstance(value, str):
        parts = value.split()
        upgraded = [_upgrade_oreka_image(u) for u in parts]
        kept = [u for u in upgraded if u]
        if len(parts) > 1:
            return " ".join(kept)
        return kept[0] if kept else ""
    return value


def oreka_filter_parsed_data(data_json):
    try:
        items = json.loads(data_json) if isinstance(data_json, str) else data_json
    except Exception:
        return data_json
    for item in items:
        if not isinstance(item, dict):
            continue
        if "image" in item:
            item["image"] = _upgrade_oreka_image(item.get("image", ""))
        if "image_url" in item:
            item["image_url"] = _upgrade_oreka_image(item.get("image_url", ""))
        if "images" in item:
            item["images"] = _upgrade_oreka_images(item.get("images"))
        if "stock_quantity" in item:
            item["stock_quantity"] = _stock_number(item.get("stock_quantity"))
        if "stock_quantity" in item:
            item["stock"] = item["stock_quantity"]
    return json.dumps(items)


def fetch_data(config_json):
    """Crawl toan bo san pham cua shop qua GraphQL, tra ve danh sach product items.

    Config:
        shop_url (str): URL cua store
        max_pages (int): gioi han so trang (0 = khong gioi han)
        delay_ms (int): nghi giua cac request
        fetch_detail (bool): goi them getProduct cho tung san pham (mac dinh: False)
        project_id (str)
        db_path (str)
    """
    config = json.loads(config_json) if isinstance(config_json, str) else config_json

    shop_url = (config.get("shop_url") or "").strip()
    if not shop_url:
        shop_url = (config.get("source_value") or "").strip()
    if not shop_url:
        crawlflow.log("[OrekaShop] Thieu shop_url trong config", "error")
        return json.dumps([])

    max_pages = int((config.get("max_pages") or 0) or 0)
    if max_pages < 1:
        max_pages = 0
    delay_ms = int((config.get("delay_ms") or 1000) or 1000)
    if delay_ms < 0:
        delay_ms = 0
    fetch_detail = bool(config.get("fetch_detail") or config.get("fetchDetail"))

    crawlflow.log(
        "[OrekaShop][fetch_data] Bat dau crawl shop=%s (max_pages=%d)" % (shop_url, max_pages),
        "info",
    )

    refresh_strategy = config.get("refresh_strategy") or "refresh"
    crawlflow.log(
        "[OrekaShop][fetch_data] refresh_strategy=%s" % refresh_strategy,
        "info",
    )

    store_id = _resolve_store_id(shop_url)
    if not store_id:
        crawlflow.log("[OrekaShop][fetch_data] Khong tim thay storeId tu URL/GraphQL/HTML", "error")
        return json.dumps([])

    crawlflow.log("[OrekaShop][fetch_data] storeId=%s" % store_id, "info")

    products = []
    seen_ids = set()

    for page in _iter_store_search_pages(
        store_id, log_prefix="[OrekaShop][fetch_data]", max_pages=max_pages, delay_ms=delay_ms
    ):
        nodes = page["nodes"]
        page_prods = []
        for node in nodes:
            pid = node.get("id")
            if pid in seen_ids:
                continue
            seen_ids.add(pid)

            if fetch_detail:
                detail = _get_product_detail(pid)
                if detail:
                    merged = dict(node)
                    merged.update({k: v for k, v in detail.items() if v is not None})
                    node = merged

            prod = _normalize_product(node)
            products.append(prod)
            page_prods.append(prod)

        # Ghi page vao Excel NGAY (append + dedup).
        if page_prods:
            try:
                excel_path, csv_path, dedup_path = _resolve_excel_paths(config, shop_url)
                seen_ids_excel = _load_seen_ids(dedup_path)
                _append_products_to_excel(
                    page_prods, excel_path, csv_path, dedup_path, seen_ids_excel,
                    label=page["page_num"],
                )
            except Exception as e:
                crawlflow.log("[OrekaShop][fetch_data] Loi ghi Excel trang %d: %s" % (page["page_num"], e), "warn")

        crawlflow.log(
            "[OrekaShop][fetch_data] Trang %d (offset=%d, createdAt %s..%s): lay %d san pham (tong %d)"
            % (page["page_num"], page["offset"], page["min_date"], page["max_date"], len(nodes), len(products)),
            "info",
        )

    items = []
    for p in products:
        item = {
            "source_url": p.get("url", ""),
            "item_type": "product",
            "item_hash": hashlib.sha256(p.get("url", "").encode("utf-8")).hexdigest(),
        }
        # Flatten product fields at top level so worker / exporter sees them directly.
        for k, v in p.items():
            if k not in ("id", "url"):
                item[k] = v
        item["url"] = p.get("url", "")
        items.append(item)

    crawlflow.log(
        "[OrekaShop][fetch_data] Hoan tat: %d san pham" % len(items),
        "info",
    )
    return json.dumps(items)


def process_data(data_json, config_json):
    """Chuan hoa du lieu san pham tu GraphQL."""
    data = json.loads(data_json) if isinstance(data_json, str) else data_json
    config = json.loads(config_json) if isinstance(config_json, str) else config_json

    total = len(data)
    crawlflow.log("[OrekaShop][process] Bat dau chuan hoa %d san pham" % total, "info")

    normalized = []
    for idx, item in enumerate(data, 1):
        extracted = item.get("extracted_data") or item
        norm = {
            "url": extracted.get("url", ""),
            "name": (extracted.get("name") or "").strip(),
            "price": _safe_float(extracted.get("price", 0)),
            "old_price": _safe_float(extracted.get("old_price", 0)),
            "image": extracted.get("image", ""),
            "images": extracted.get("images"),
            "sku": (extracted.get("sku") or "").strip(),
            "description": (extracted.get("description") or "").strip(),
            "category": _clean_category(extracted.get("category", "")),
            "availability": extracted.get("availability", "Còn hàng"),
            "crawled_at": extracted.get("crawled_at", datetime.now().strftime("%Y-%m-%dT%H:%M:%S")),
            "specs": extracted.get("specs", {}),
            "stock": extracted.get("stock", ""),
            "stock_quantity": extracted.get("stock", ""),
        }
        name = norm["name"] or "(khong ten)"
        price_str = " | gia: %s" % norm["price"] if norm["price"] else ""
        crawlflow.log(
            "[OrekaShop][process] [%d/%d] \"%s\"%s | %s" % (idx, total, name, price_str, norm["url"]),
            "debug",
        )
        normalized.append(norm)

    crawlflow.log("[OrekaShop][process] Hoan tat chuan hoa %d/%d san pham" % (len(normalized), total), "info")
    return json.dumps(normalized)


def export_data(data_json, config_json):
    """Xuat du lieu ra Excel/CSV voi co che append + check trung."""
    data = json.loads(data_json) if isinstance(data_json, str) else data_json
    config = json.loads(config_json) if isinstance(config_json, str) else config_json

    project_id = config.get("project_id", "default")
    output_dir = config.get("output_dir")
    if not output_dir:
        output_dir = os.path.join(os.path.expanduser("~"), "Downloads")
    os.makedirs(output_dir, exist_ok=True)

    project_name = config.get("projectName", "")
    shop_url = config.get("shop_url", "")
    shop_name = "oreka_shop"

    if project_name:
        shop_name = project_name.replace("?", "_").replace("&", "_").replace("/", "_").replace("\\", "_")
    elif shop_url:
        parts = shop_url.rstrip("/").split("/")
        if parts:
            shop_name = parts[-1].replace("?", "_").replace("&", "_")

    started_at = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    total_items = len(data)

    crawlflow.log("[OrekaShop] Bat dau export %d san pham" % total_items, "info")

    dedup_path = os.path.join(output_dir, ".%s_dedup.json" % shop_name)
    seen_ids = set()
    if os.path.exists(dedup_path):
        try:
            content = crawlflow.read_file(dedup_path)
            seen_ids = set(json.loads(content))
            crawlflow.log("[OrekaShop] Da doc %d ID da xu ly tu file dedup" % len(seen_ids), "info")
        except Exception as e:
            crawlflow.log("[OrekaShop] Loi doc dedup file: %s" % e, "warn")

    new_products = []
    for item in data:
        dedup_key = item.get("url", "") or item.get("sku", "")
        if dedup_key and dedup_key in seen_ids:
            continue
        new_products.append(item)

    crawlflow.log("[OrekaShop] Sau dedup: %d san pham moi" % len(new_products), "info")

    if not new_products:
        crawlflow.log("[OrekaShop] Khong co san pham moi de export", "info")
        _update_progress(project_id, {
            "items_total": total_items,
            "items_processed": total_items,
            "items_success": 0,
            "items_failed": 0,
            "progress_pct": 100.0,
            "avg_time_ms": 0,
            "total_time_ms": 0,
            "started_at": started_at,
            "message": "Khong co san pham moi",
        })
        return json.dumps({"file": "", "count": 0, "new": 0, "skipped": len(data)})

    excel_path = os.path.join(output_dir, "%s_products.xlsx" % shop_name)
    csv_path = os.path.join(output_dir, "%s_products.csv" % shop_name)

    try:
        from openpyxl import Workbook, load_workbook
        has_openpyxl = True
    except ImportError:
        has_openpyxl = False

    count = _append_products_to_excel(
        new_products, excel_path, csv_path, dedup_path, seen_ids
    )
    crawlflow.log("[OrekaShop] Da ghi %d san pham moi vao Excel/CSV" % count, "info")

    elapsed = (datetime.now() - datetime.strptime(started_at, "%Y-%m-%dT%H:%M:%S")).total_seconds() * 1000
    _update_progress(project_id, {
        "items_total": total_items,
        "items_processed": total_items,
        "items_success": count,
        "items_failed": total_items - count,
        "progress_pct": 100.0,
        "avg_time_ms": elapsed / max(total_items, 1),
        "total_time_ms": elapsed,
        "started_at": started_at,
        "message": "Export hoan thanh: %d san pham moi" % count,
    })

    output_file = excel_path if has_openpyxl else csv_path
    result = {
        "file": output_file,
        "count": count,
        "new": len(new_products),
        "skipped": len(data) - len(new_products),
    }
    return json.dumps(result)


def _export_xlsx(products, filepath, seen_ids):
    try:
        wb = load_workbook(filepath)
        ws = wb.active
        crawlflow.log("[OrekaShop] Mo file Excel co san: %s" % filepath, "info")
    except Exception:
        wb = Workbook()
        ws = wb.active
        ws.title = "San pham"
        headers = [
            "STT", "Gia bia", "Gia ban", "Ton kho", "Don vi",
            "Khoi luong (g)", "Kich thuoc", "Tinh trang", "Nam XB",
            "Thuong hieu", "Ten sach", "Danh muc"
        ]
        ws.append(headers)
        crawlflow.log("[OrekaShop] Tao file Excel moi: %s" % filepath, "info")

    count = 0
    for item in products:
        dedup_key = item.get("url", "") or item.get("sku", "")
        if dedup_key and dedup_key in seen_ids:
            continue
        specs = item.get("specs", {})
        row = [
            ws.max_row,
            item.get("old_price", 0),
            item.get("price", 0),
            item.get("stock_quantity") or item.get("stock", ""),
            _spec_value(specs, "Don vi", "Don vi tinh"),
            _spec_value(specs, "Trong luong", "Khoi luong", "Khoi luong (g)"),
            _spec_value(specs, "Kich thuoc", "Kich thuoc san pham"),
            item.get("availability", ""),
            _spec_value(specs, "Nam xuat ban", "Nam XB"),
            _spec_value(specs, "Thuong hieu", "Nha xuat ban", "NXB", "Tac gia"),
            item.get("name") or item.get("product_name", ""),
            _clean_category(item.get("category", "")),
        ]
        ws.append(row)
        count += 1
    wb.save(filepath)
    crawlflow.log("[OrekaShop] Da them %d dong vao Excel" % count, "info")
    return count


def _export_csv(products, filepath):
    import csv
    mode = "a" if os.path.exists(filepath) else "w"
    has_header = mode == "w"
    existing_count = 0
    if mode == "a" and os.path.exists(filepath):
        with open(filepath, "r", encoding="utf-8-sig") as f:
            existing_count = sum(1 for _ in f) - 1
    with open(filepath, mode, newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        if has_header:
            writer.writerow([
                "STT", "Gia bia", "Gia ban", "Ton kho", "Don vi",
                "Khoi luong (g)", "Kich thuoc", "Tinh trang", "Nam XB",
                "Thuong hieu", "Ten sach", "Danh muc"
            ])
        count = existing_count
        for item in products:
            specs = item.get("specs", {})
            writer.writerow([
                count + 1,
                item.get("old_price", 0),
                item.get("price", 0),
                item.get("stock_quantity") or item.get("stock", ""),
                _spec_value(specs, "Don vi", "Don vi tinh"),
                _spec_value(specs, "Trong luong", "Khoi luong", "Khoi luong (g)"),
                _spec_value(specs, "Kich thuoc", "Kich thuoc san pham"),
                item.get("availability", ""),
                _spec_value(specs, "Nam xuat ban", "Nam XB"),
                _spec_value(specs, "Thuong hieu", "Nha xuat ban", "NXB", "Tac gia"),
                item.get("name") or item.get("product_name", ""),
                _clean_category(item.get("category", "")),
            ])
            count += 1
    crawlflow.log("[OrekaShop] Da them %d dong vao CSV" % count, "info")
    return count


def _spec_value(specs, *keys):
    for key in keys:
        val = specs.get(key)
        if val:
            return str(val).strip()
    return ""


# ── Ghi Excel theo page (append ngay khi page hoan thanh) ───────────────

_OREKA_EXPORT_HEADERS = [
    "STT", "Gia bia", "Gia ban", "Ton kho", "Don vi",
    "Khoi luong (g)", "Kich thuoc", "Tinh trang", "Nam XB",
    "Thuong hieu", "Ten sach", "Danh muc"
]


def _resolve_excel_paths(config, shop_url, fallback_name="oreka_shop"):
    """Xu ly duong dan Excel/CSV/dedup cung export_data (uu tien config, nen Downloads)."""
    output_dir = (
        config.get("output_dir")
        or config.get("outputDir")
        or config.get("export_dir")
    )
    if not output_dir:
        output_dir = os.path.join(os.path.expanduser("~"), "Downloads")
    os.makedirs(output_dir, exist_ok=True)

    project_name = config.get("projectName") or config.get("project_name") or ""
    if project_name:
        shop_name = project_name
    elif shop_url:
        parts = shop_url.rstrip("/").split("/")
        shop_name = parts[-1] if parts else fallback_name
    else:
        shop_name = fallback_name
    shop_name = shop_name.replace("?", "_").replace("&", "_").replace("/", "_").replace("\\", "_")

    excel_path = os.path.join(output_dir, f"{shop_name}_products.xlsx")
    csv_path = os.path.join(output_dir, f"{shop_name}_products.csv")
    dedup_path = os.path.join(output_dir, f".{shop_name}_dedup.json")
    return excel_path, csv_path, dedup_path


def _load_seen_ids(dedup_path):
    seen_ids = set()
    if os.path.exists(dedup_path):
        try:
            seen_ids = set(json.loads(crawlflow.read_file(dedup_path)))
        except Exception as e:
            crawlflow.log("[OrekaShop] Loi doc dedup file: %s" % e, "warn")
            seen_ids = set()
    return seen_ids


def _save_seen_ids(dedup_path, seen_ids):
    try:
        crawlflow.save_file(dedup_path, json.dumps(list(seen_ids), ensure_ascii=False))
    except Exception as e:
        crawlflow.log("[OrekaShop] Loi ghi dedup file: %s" % e, "warn")


def _build_export_row(item, row_number):
    specs = item.get("specs", {})
    return [
        row_number,
        item.get("old_price", 0),
        item.get("price", 0),
        item.get("stock_quantity") or item.get("stock", ""),
        _spec_value(specs, "Don vi", "Don vi tinh"),
        _spec_value(specs, "Trong luong", "Khoi luong", "Khoi luong (g)"),
        _spec_value(specs, "Kich thuoc", "Kich thuoc san pham"),
        item.get("availability", ""),
        _spec_value(specs, "Nam xuat ban", "Nam XB"),
        _spec_value(specs, "Thuong hieu", "Nha xuat ban", "NXB", "Tac gia"),
        item.get("name") or item.get("product_name", ""),
        _clean_category(item.get("category", "")),
    ]


def _append_products_to_excel(products, excel_path, csv_path, dedup_path, seen_ids, label=None):
    """Append products vao Excel (hoac CSV) ngay, skip URL/SKU da co.

    Goi sau tung page de file co du lieu truoc khi export cuoi.
    Tra ve so dong moi da them.
    """
    new_items = []
    batch_keys = set()
    for item in products:
        key = item.get("url") or item.get("sku") or ""
        if key and (key in seen_ids or key in batch_keys):
            continue
        if key:
            batch_keys.add(key)
        new_items.append(item)

    if not new_items:
        return 0

    try:
        from openpyxl import Workbook, load_workbook
        has_openpyxl = True
    except ImportError:
        has_openpyxl = False

    suffix = " (page %d)" % label if label is not None else ""
    if has_openpyxl:
        try:
            wb = load_workbook(excel_path)
            ws = wb.active
        except Exception:
            wb = Workbook()
            ws = wb.active
            ws.title = "San pham"
            ws.append(_OREKA_EXPORT_HEADERS)
        next_row = ws.max_row
        for item in new_items:
            ws.append(_build_export_row(item, next_row))
            next_row += 1
        wb.save(excel_path)
        count = len(new_items)
        crawlflow.log("[OrekaShop] Append %d san pham vao Excel%s: %s" % (count, suffix, excel_path), "info")
    else:
        import csv
        mode = "a" if os.path.exists(csv_path) else "w"
        has_header = mode == "w"
        existing_count = 0
        if mode == "a":
            with open(csv_path, "r", encoding="utf-8-sig") as f:
                existing_count = sum(1 for _ in f) - 1
        with open(csv_path, mode, newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            if has_header:
                writer.writerow(_OREKA_EXPORT_HEADERS)
            count = existing_count
            for item in new_items:
                writer.writerow(_build_export_row(item, count + 1))
                count += 1
        crawlflow.log("[OrekaShop] Append %d san pham vao CSV%s: %s" % (count, suffix, csv_path), "info")

    if batch_keys:
        seen_ids.update(batch_keys)
    _save_seen_ids(dedup_path, seen_ids)
    return count


def _update_progress(project_id, data):
    try:
        def _to_u64(v):
            try:
                return int(round(float(v))) if v is not None else 0
            except (TypeError, ValueError):
                return 0
        info = {
            "items_total": _to_u64(data.get("items_total", 0)),
            "items_processed": _to_u64(data.get("items_processed", 0)),
            "items_success": _to_u64(data.get("items_success", 0)),
            "items_failed": _to_u64(data.get("items_failed", 0)),
            "progress_pct": float(data.get("progress_pct", 0.0) or 0.0),
            "avg_time_ms": float(data.get("avg_time_ms", 0.0) or 0.0),
            "total_time_ms": _to_u64(data.get("total_time_ms", 0)),
            "started_at": data.get("started_at", ""),
            "message": data.get("message", ""),
        }
        crawlflow.update_progress(project_id, json.dumps(info))
    except Exception as e:
        crawlflow.log("[OrekaShop] Loi update progress: %s" % e, "error")


def on_load(config=None):
    crawlflow.log("[OrekaShop] Plugin loaded (GraphQL mode)", "info")
    try:
        import openpyxl
        crawlflow.log("[OrekaShop] openpyxl available - will use Excel output", "info")
    except ImportError:
        crawlflow.log("[OrekaShop] openpyxl not installed - will use CSV output", "warn")
    try:
        crawlflow.register_filter("parsed_data", oreka_filter_parsed_data)
        crawlflow.log("[OrekaShop] Registered 'parsed_data' filter", "info")
    except Exception as e:
        crawlflow.log("[OrekaShop] register_filter failed: %s" % e, "warn")


def on_unload():
    crawlflow.log("[OrekaShop] Plugin unloaded", "info")
