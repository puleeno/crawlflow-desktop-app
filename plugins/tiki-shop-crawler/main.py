"""
Tiki Shop Crawler - CrawlFlow Python Plugin

Crawl toan bo san pham tu mot shop/category tren tiki.vn,
parse du lieu tu __NEXT_DATA__ (SSR) va xuat ra file Excel voi co che
append + check trung. Toan bo request dung Google Chrome (client_type="chrome")
de dam bao giong voi nguoi dung thuc te mo trinh duyet.

Flow:
  1. fetch_data()  - Crawl tat ca san pham tu shop (phan trang cursor)
  2. process_data() - Chuan hoa du lieu
  3. export_data()  - Excel + dedup + cap nhat progress

Config:
  shop_url: str (bat buoc) - URL cua shop/category tren tiki.vn, VD:
    https://tiki.vn/cua-hang/tiki-trading?t=product&cid=120473&cursor=0&category_id=316&parent_id=8322
  max_pages: int (mặc định: 0 = không giới hạn)
  delay_ms: int (mặc định: 1500)
  client_type: str (mặc định: "chrome") - kenh fetch (reqwest/chrome/cdp)
  output_dir: str (mặc định: thu muc Downloads cua user)
  project_id: str (tu dong truyen tu service)

KET QUA TRA VE (fetch_data tra ve JSON array, moi phan tu la 1 san pham):
  {
    "url": "https://tiki.vn/...-p123456.html",
    "name": "Ten san pham",
    "price": 299000,
    "old_price": 399000,
    "discount": 100000,
    "discount_rate": 25,
    "image": "https://salt.tikicdn.com/...",
    "sku": "123456",
    "description": "Mo ta san pham...",
    "specs": { "Thuong hieu": "...", "Chat lieu": "..." },
    "category": "Dien thoai > Smartphone",
    "availability": "Con hang",
    "stock": "10",
    "crawled_at": "2026-07-02T12:00:00"
  }

XUAT EXCEL/CSV:
  Cot: STT, Gia bia, Gia ban, Giam gia, Phan tram, Ton kho,
       Tinh trang, Thuong hieu, Ten san pham, Danh muc,
       Nguoi ban, So luong review, SKU, URL
"""

import json
import hashlib
import time
import os
import re
import urllib.parse
from datetime import datetime
from html import unescape
from html.parser import HTMLParser


# ── Hang so dac thu tiki.vn ─────────────────────────────────────────────
TIKI_ORIGIN = "https://tiki.vn"

# URL mac dinh: listing san pham cua mot shop/category (phan trang bang cursor).
DEFAULT_SHOP_URL = (
    "https://tiki.vn/cua-hang/tiki-trading"
    "?t=product&cid=120473&cursor=0&category_id=316&parent_id=8322"
)

# Tiki tra ve toi da 25 san pham / page (limit=25) khi phan trang bang cursor.
DEFAULT_PAGE_SIZE = 25
# Toc do phan trang: moi trang cach nhau 25 cursor.
PAGE_STEP = 25

# Regex nhan dien URL san pham tiki.vn: /<slug>-p<id>.html
TIKI_PRODUCT_URL_RE = re.compile(r'-p\d+\.html', re.IGNORECASE)


def register_presets():
    """Register preset for Tiki Shop Crawler plugin."""
    preset = {
        "id": "tiki-shop-crawler",
        "name": "Tiki Shop Crawler",
        "description": "Crawl sản phẩm từ shop/category tiki.vn (Google Chrome) với custom extraction rules và export ra Excel",
        "icon": "ShoppingCartIcon",
        "icon_color": "#189eff",
        "project_settings": {
            "name": "",
            "description": "Crawl sản phẩm từ shop/category tiki.vn",
            "enabled": True,
            "crawlDelay": 1500,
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
                "id": "ds-tiki",
                "type": "start",
                "position": {"x": 50, "y": 50},
                "data": {
                    "pluginConfig": {"shop_url": DEFAULT_SHOP_URL},
                    "pluginSourceType": "tiki-shop-crawler",
                    "sourceType": "url",
                    "sourceValue": DEFAULT_SHOP_URL,
                    "urlSettings": {
                        "httpClient": {
                            "clientType": "chrome",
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
                "id": "pre-1",
                "type": "preprocessor",
                "position": {"x": -568, "y": 38},
                "data": {
                    "csvDelimiter": ",",
                    "csvHasHeader": True,
                    "extractRules": [],
                    "inputType": "html",
                    "itemSelector": "",
                    "jsonItemPath": "",
                    "urlPatterns": [
                        {
                            "enabled": True,
                            "type": "regex",
                            "value": ".*-p\\d+\\.html",
                        }
                    ],
                },
                "deletable": True,
                "draggable": True,
                "width": 320,
                "height": 316,
                "zIndex": 0,
                "selected": False,
                "dragging": False,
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
                    "client_type": "chrome",
                    "detectionLogic": "and",
                    "detectionRules": [
                        {
                            "condition": "exists",
                            "id": "1783651265684",
                            "pattern": ".*-p\\d+\\.html",
                            "selector": "",
                            "type": "url-format",
                            "value": "",
                        }
                    ],
                },
                "deletable": True,
                "draggable": True,
                "width": 320,
                "height": 211,
                "zIndex": 0,
                "parentNode": None,
            },
            {
                "id": "ext-1",
                "type": "html-data-extractor",
                "position": {
                    "x": -492.44587280108254,
                    "y": 435.9208389715832,
                },
                "data": {
                    "customRules": [
                        {
                            "extract": "text",
                            "extractFrom": "html-element",
                            "id": "preset-tiki-html-1",
                            "name": "product_name",
                            "selector": "h1",
                        },
                        {
                            "extract": "text",
                            "extractFrom": "html-element",
                            "id": "preset-tiki-html-2",
                            "name": "price",
                            "selector": ".product-price__current-price",
                        },
                        {
                            "extract": "text",
                            "extractFrom": "html-element",
                            "id": "preset-tiki-html-3",
                            "name": "old_price",
                            "selector": ".product-price__original-price",
                        },
                        {
                            "extract": "text",
                            "extractFrom": "html-element",
                            "id": "preset-tiki-html-4",
                            "name": "discount_rate",
                            "selector": ".product-price__discount-rate",
                        },
                        {
                            "extract": "text",
                            "extractFrom": "json-ld",
                            "id": "preset-tiki-json-1",
                            "jsonPath": "sku",
                            "name": "sku",
                        },
                        {
                            "attribute": "content",
                            "extract": "attribute",
                            "extractFrom": "html-element",
                            "id": "preset-tiki-html-5",
                            "name": "description",
                            "selector": "meta[property='og:description']",
                        },
                        {
                            "attribute": "src",
                            "extract": "attribute",
                            "extractFrom": "html-element",
                            "id": "preset-tiki-html-6",
                            "name": "image_url",
                            "selector": "[data-view-id='pdp_main_view_gallery'] img",
                        },
                        {
                            "attribute": "src",
                            "extract": "attribute",
                            "extractFrom": "html-element",
                            "extractMultiple": True,
                            "id": "preset-tiki-html-7",
                            "name": "images",
                            "selector": "[data-view-id='pdp_main_view_gallery'] img",
                        },
                        {
                            "extract": "text",
                            "extractFrom": "html-element",
                            "extractMultiple": True,
                            "id": "preset-tiki-html-8",
                            "name": "category",
                            "selector": "[data-view-id='breadcrumb_container'] a",
                        },
                        {
                            "extract": "text",
                            "extractFrom": "html-element",
                            "id": "preset-tiki-html-9",
                            "name": "stock_quantity",
                            "selector": "[data-view-id='pdp_quantity_sold']",
                        },
                        {
                            "extract": "text",
                            "extractFrom": "json-ld",
                            "id": "preset-tiki-json-2",
                            "jsonPath": "brand.name",
                            "name": "brand_name",
                        },
                        {
                            "extract": "text",
                            "extractFrom": "json-ld",
                            "id": "preset-tiki-json-3",
                            "jsonPath": "offers.seller.name",
                            "name": "seller_name",
                        },
                        {
                            "extract": "text",
                            "extractFrom": "json-ld",
                            "id": "preset-tiki-json-4",
                            "jsonPath": "aggregateRating.reviewCount",
                            "name": "review_count",
                        },
                    ],
                    "presets": ["ecommerce-product"],
                    "inspectorUrl": DEFAULT_SHOP_URL,
                    "inspectorLoading": False,
                    "inspectorHtmlContent": "",
                },
                "deletable": True,
                "draggable": True,
                "width": 320,
                "height": 239,
                "zIndex": 0,
                "selected": False,
                "dragging": False,
                "positionAbsolute": {
                    "x": -492.44587280108254,
                    "y": 435.9208389715832,
                },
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
                        "fileName": "tiki_crawl_results_{{date}}.xlsx",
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
                "id": "fetch-data-ds-tiki",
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
                "id": "e-ds-pre",
                "source": "ds-tiki",
                "target": "pre-1",
                "sourceHandle": None,
                "targetHandle": None,
                "type": "smoothstep",
                "animated": False,
                "data": {},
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
                "id": "e-ext-worker",
                "source": "ext-1",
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
                "id": "e-pre-1-fetch-data-ds-tiki",
                "source": "pre-1",
                "target": "fetch-data-ds-tiki",
                "animated": True,
            },
            {
                "id": "e-fetch-data-ds-tiki-repository-node",
                "source": "fetch-data-ds-tiki",
                "target": "repository-node",
                "animated": True,
            },
            {
                "id": "e-proc-1-completion-node",
                "source": "proc-1",
                "target": "completion-node",
                "type": "smoothstep",
            },
        ],
    }
    return json.dumps([preset])


# ── Helper URL / config ─────────────────────────────────────────────────
def _cfg_get(config, *keys):
    """Lay gia tri tu config, thu ca snake_case lan camelCase."""
    for key in keys:
        val = config.get(key)
        if val is not None and str(val) != "":
            return val
    return None


def _tiki_shop_url(source_url):
    """Quy ve URL shop/category co the dung de phan trang cursor."""
    url = (source_url or "").strip()
    if not url:
        return DEFAULT_SHOP_URL
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" and parsed.scheme != "http":
        url = TIKI_ORIGIN + ("/" + url.lstrip("/") if url.startswith("/") else "/" + url)
    return url


def _tiki_listing_url(base_url, cursor):
    """Set tham so cursor vao URL listing cua tiki.vn.

    Tiki phan trang theo cursor (0, 25, 50, ...), moi trang 25 san pham.
    Giữ nguyen cac tham so khac (t, cid, category_id, parent_id, ...).
    """
    parsed = urllib.parse.urlparse(base_url)
    qd = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
    qd["cursor"] = [str(cursor)]
    new_query = urllib.parse.urlencode(qd, doseq=True)
    return urllib.parse.urlunparse((
        parsed.scheme or "https",
        parsed.netloc,
        parsed.path,
        parsed.params,
        new_query,
        parsed.fragment
    ))


TIKI_API_ORIGIN = "https://api.tiki.vn"


def _cfg_get_first(config, *keys, default=None):
    """Lay gia tri dau tien ton tai trong config theo cac key."""
    for k in keys:
        if config and k in config and config[k] is not None:
            return config[k]
    return default


def _detect_seller_id(shop_url, client_type="chrome", headless=False):
    """Deprecated: seller_id nay duoc lay tu shop HTML trong _init_tiki_session
    (Chrome 1 lan). Ham nay van mo Chrome de fetch, nen khong dung nen ca.
    """
    return None


_TIKI_COOKIES = []  # list of {"name","value","domain","path"} from init_tiki_session
_TIKI_SELLER_ID = None


def _cookies_to_header(cookies):
    """Chuyen danh sach cookies thanh Cookie header string."""
    if not cookies:
        return ""
    parts = []
    for c in cookies:
        name = c.get("name") or ""
        value = c.get("value") or ""
        if name:
            parts.append(f"{name}={value}")
    return "; ".join(parts)


def _extract_seller_id_from_html(html):
    """Lay seller_id tu HTML shop (__NEXT_DATA__ / regex)."""
    if not html:
        return None
    next_data = _extract_next_data(html)
    if isinstance(next_data, dict):
        initial_state = next_data.get("props", {}).get("initialState", {})
        for node in _iter_dicts_with_key(initial_state, "seller_id"):
            sid = node.get("seller_id")
            if sid is not None:
                return str(sid)
    import re as _re
    m = _re.search(r'"seller"\s*:\s*\{\s*"id"\s*:\s*(\d+)', html)
    if m:
        return m.group(1)
    m = _re.search(r'"sellerId"\s*:\s*(\d+)', html)
    if m:
        return m.group(1)
    m = _re.search(r'"seller_id"\s*:\s*(\d+)', html)
    if m:
        return m.group(1)
    return None


def _init_tiki_session(shop_url, collection_id, category_id):
    """Chrome 1 lan: visit shop page (lay HTML -> seller_id) + API base (lay cookies).

    Tra ve cookies vao _TIKI_COOKIES va seller_id vao _TIKI_SELLER_ID.
    Chi mo Chrome o day; cac request API sau nay dung reqwest (Python).
    """
    global _TIKI_COOKIES, _TIKI_SELLER_ID
    shop_url = _tiki_shop_url(shop_url)
    api_base_url = f"{TIKI_API_ORIGIN}/seller-store/v2/collections/{collection_id}/products"
    try:
        data = json.loads(crawlflow.init_tiki_session_full(shop_url, api_base_url))
        cookies = data.get("cookies", [])
        html = data.get("html", "")
        _TIKI_COOKIES = cookies if isinstance(cookies, list) else []
        sid = _extract_seller_id_from_html(html)
        if sid:
            _TIKI_SELLER_ID = sid
        crawlflow.log(
            f"[TikiShop] Init Chrome 1 lan: {len(_TIKI_COOKIES)} cookies, seller_id={_TIKI_SELLER_ID or 'unknown'}",
            "info",
        )
        if not _TIKI_COOKIES:
            crawlflow.log("[TikiShop] Khong lay duoc cookies tu Chrome", "warn")
    except Exception as e:
        crawlflow.log(f"[TikiShop] Loi init_tiki_session: {e}", "warn")
        _TIKI_COOKIES = []


def _tiki_api_products(seller_id, collection_id, category_id, cursor, limit, client_type="chrome", headless=False):
    """Goi Tiki API (reqwest) lay danh sach san pham cua shop/theo danh muc.

    Endpoint: GET https://api.tiki.vn/seller-store/v2/collections/{cid}/products
    Params: seller_id, cursor, category, limit

    Chi dung reqwest (Python). Cookies la session tu Chrome init truoc do.
    Khong gui Accept-Encoding de reqwest tu decompress (tran van binh).
    """
    url = f"{TIKI_API_ORIGIN}/seller-store/v2/collections/{collection_id}/products"
    params = {
        "seller_id": str(seller_id),
        "cursor": str(cursor),
        "category": str(category_id),
        "limit": str(limit),
    }
    query = urllib.parse.urlencode(params)
    full_url = f"{url}?{query}"
    crawlflow.log(
        f"[TikiShop] API {full_url}", "debug",
    )
    try:
        # Dung reqwest voi cookies tu Chrome init (khong can Chrome cho moi page).
        cookie_header = _cookies_to_header(_TIKI_COOKIES)
        def _call_api():
            headers = [
                ("User-Agent", "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"),
                ("Accept", "application/json, text/plain, */*"),
                ("Accept-Language", "en-US,en;q=0.9"),
                ("Referer", "https://tiki.vn/"),
                ("Origin", "https://tiki.vn"),
                ("x-source", "local"),
                ("Sec-Fetch-Dest", "empty"),
                ("Sec-Fetch-Mode", "cors"),
                ("Sec-Fetch-Site", "same-site"),
                ("Connection", "keep-alive"),
            ]
            if cookie_header:
                headers.append(("Cookie", cookie_header))
                headers.append(("Cookie", cookie_header))
            raw = crawlflow.fetch_url(full_url, headers, "reqwest", None)
            result = json.loads(raw) if isinstance(raw, str) else raw
            body = result.get("body", "") if isinstance(result, dict) else ""
            if not body or not body.strip():
                crawlflow.log(f"[TikiShop] API tra ve body rong (cursor={cursor})", "warn")
                return None
            try:
                data = json.loads(body) if isinstance(body, str) else body
            except (ValueError, json.JSONDecodeError) as je:
                crawlflow.log(
                    f"[TikiShop] API body khong phai JSON (cursor={cursor}): "
                    f"{body[:200]}", "warn",
                )
                return "BADJSON"
            return data

        data = _call_api()
        if data is None:
            # Body rong — thu lam moi session va goi lai
            crawlflow.log(
                f"[TikiShop] API tra ve body rong (cursor={cursor}), lam moi session",
                "warn",
            )
            _init_tiki_session(
                f"{TIKI_ORIGIN}/cua-hang/tiki-trading",
                collection_id, category_id,
            )
            data = _call_api()
            if data is None:
                crawlflow.log(
                    f"[TikiShop] API van tra ve body rong sau lam moi (cursor={cursor})",
                    "warn",
                )
                return [], False

        # Kiem tra loi session het han hoac tra ve HTML (bot challenge)
        need_refresh = False
        if isinstance(data, dict) and data.get("message") == "Request is invalid":
            need_refresh = True
        elif data == "HTML" or data == "BADJSON":
            need_refresh = True

        if need_refresh:
            crawlflow.log(
                f"[TikiShop] API session/cookie khong hop le (cursor={cursor}),"
                " lam moi cookie bang Chrome init lai", "warn",
            )
            # Lam moi session: Chrome init lai (visit shop + API base) -> lay cookies moi
            _init_tiki_session(
                f"{TIKI_ORIGIN}/cua-hang/tiki-trading",
                collection_id, category_id,
            )
            data = _call_api()
            if data is None or data == "HTML" or data == "BADJSON":
                crawlflow.log(
                    f"[TikiShop] API van tra ve du lieu khong hop le sau lam moi (cursor={cursor})",
                    "warn",
                )
                return [], False
            if isinstance(data, dict) and data.get("message") == "Request is invalid":
                crawlflow.log(
                    f"[TikiShop] API van bao 'Request is invalid' sau lam moi (cursor={cursor})",
                    "warn",
                )
                return [], False

        products = []
        if isinstance(data, dict):
            # Thu nhung vi tri co the chua danh sach san pham
            products = (
                data.get("data", {})
                if isinstance(data.get("data"), dict)
                else {}
            ).get("products", [])
            if not products:
                products = data.get("products", [])
            if not products:
                products = data.get("data", [])
            if not products:
                products = data.get("items", [])
        elif isinstance(data, list):
            products = data
        if not isinstance(products, list):
            products = []
        # Kiem tra co trang tiep theo khong (neu tra ve du limit => co the co trang tiep)
        has_more = len(products) >= limit
        crawlflow.log(
            f"[TikiShop] API cursor={cursor}: lay {len(products)} san pham (has_more={has_more})",
            "info",
        )
        return products, has_more
    except Exception as e:
        crawlflow.log(f"[TikiShop] Loi goi API tai cursor={cursor}: {e}", "error")
        return [], False


def _extract_tiki_product_from_api_item(item):
    """Chuyen doi mot item tu Tiki API sang dinh dang san pham cua CrawlFlow."""
    if not isinstance(item, dict):
        return None
    url_path = item.get("url_path") or item.get("url") or ""
    if not url_path:
        return None
    if not url_path.startswith("http"):
        full_url = urllib.parse.urljoin(TIKI_ORIGIN + "/", url_path.lstrip("/"))
    else:
        full_url = url_path
    pid = item.get("id") or item.get("product_id") or ""
    name = (item.get("name") or item.get("title") or "").strip()
    price = _safe_float(item.get("price"), 0)
    old_price = _safe_float(item.get("list_price") or item.get("original_price"), 0)
    discount = _safe_float(item.get("discount"), 0)
    discount_rate = _safe_int(item.get("discount_rate"), 0)
    sku = str(item.get("sku") or "").strip()
    image = item.get("thumbnail_url") or item.get("image") or ""
    images = []
    for img in (item.get("images") or []):
        if isinstance(img, dict):
            u = img.get("large_url") or img.get("thumbnail_url") or ""
            if u:
                images.append(u)
    if not image and images:
        image = images[0]
    brand = item.get("brand") or {}
    brand_name = (brand.get("name") or "").strip() if isinstance(brand, dict) else ""
    seller = item.get("current_seller") or item.get("seller") or {}
    seller_name = (seller.get("name") or "").strip() if isinstance(seller, dict) else ""
    seller_id_api = seller.get("id") if isinstance(seller, dict) else ""
    stock_item = item.get("stock_item") or {}
    stock_qty = stock_item.get("qty") if isinstance(stock_item, dict) else None
    stock_quantity = str(stock_qty) if stock_qty is not None else ""
    review_count = str(item.get("review_count") or "").strip()
    rating_average = str(item.get("rating_average") or "").strip()
    availability = _tiki_status(item.get("inventory_status") or "")
    category = _parse_category_from_breadcrumbs(item.get("breadcrumbs"), exclude_leaf=name)
    specs = _parse_specs_from_next_data(item)
    return {
        "url": full_url,
        "name": name,
        "price": price,
        "old_price": old_price,
        "discount": discount,
        "discount_rate": discount_rate,
        "image": image,
        "images": images,
        "sku": sku,
        "description": (item.get("description") or "").strip(),
        "specs": specs,
        "category": category,
        "availability": availability,
        "stock": stock_quantity,
        "stock_quantity": stock_quantity,
        "seller_name": seller_name,
        "seller_id": str(seller_id_api or ""),
        "brand_name": brand_name,
        "brand_id": str(item.get("brand_id") or ""),
        "review_count": review_count,
        "rating_average": rating_average,
        "quantity_sold": str(item.get("quantity_sold") or ""),
        "crawled_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "product_id": str(pid),
    }


# ── Parser __NEXT_DATA__ cua tiki (Next.js SSR) ─────────────────────────
def _extract_next_data(html):
    """Parse JSON trong script __NEXT_DATA__ cua trang tiki.vn."""
    if not html:
        return None
    match = re.search(
        r'<script\b(?=[^>]*\bid=["\']__NEXT_DATA__["\'])[^>]*>(.*?)</script>',
        html,
        re.DOTALL | re.IGNORECASE,
    )
    if not match:
        return None
    try:
        return json.loads(unescape(match.group(1)).strip())
    except (TypeError, ValueError, json.JSONDecodeError):
        return None


def _iter_dicts_with_key(node, key):
    """Duyet de quy moi dict (va nested) co chua key cho truoc."""
    if isinstance(node, dict):
        if key in node:
            yield node
        for value in node.values():
            yield from _iter_dicts_with_key(value, key)
    elif isinstance(node, list):
        for value in node:
            yield from _iter_dicts_with_key(value, key)


def _extract_next_data_products(next_data):
    """Lay danh sach san pham tu __NEXT_DATA__ cua trang listing.

    Tiki render san pham trong props.initialState.desktop.sellerStore.widgets
    (array cac dict co url_path dang '<slug>-p<id>.html').
    """
    products = []
    seen = set()
    if not isinstance(next_data, dict):
        return products
    for node in _iter_dicts_with_key(next_data, "url_path"):
        url_path = node.get("url_path") or ""
        if not url_path or not TIKI_PRODUCT_URL_RE.search(url_path):
            continue
        pid = node.get("id")
        key = (str(pid), url_path)
        if key in seen:
            continue
        seen.add(key)
        products.append(node)
    return products


def _extract_next_data_product(next_data):
    """Lay object san pham chi tiet tu __NEXT_DATA__ cua trang product.

    Duong dan: props.initialState.productv2.productData.response.data
    """
    if not isinstance(next_data, dict):
        return None
    try:
        return (
            next_data.get("props", {})
            .get("initialState", {})
            .get("productv2", {})
            .get("productData", {})
            .get("response", {})
            .get("data")
        )
    except AttributeError:
        return None


def _extract_tiki_listing_links(html, base_url):
    """Lay URL chi tiet san pham tiki.vn tu trang listing.

    Uu tien 1: __NEXT_DATA__ (SSR) - chinh xac nhat, tiki nhung day.
    Uu tien 2: the <a href> co pattern /...-p<id>.html.
    """
    links = []
    seen = set()
    origin = TIKI_ORIGIN

    next_data = _extract_next_data(html)
    if next_data:
        for prod in _extract_next_data_products(next_data):
            url_path = (prod.get("url_path") or "").strip("/")
            if not url_path:
                continue
            full = urllib.parse.urljoin(origin + "/", url_path.lstrip("/"))
            if full not in seen:
                seen.add(full)
                links.append(full)
        if links:
            return links

    # Fallback: <a href> regex
    pattern = re.compile(
        r'href=["\']((?:https?://[^"\'/][^"\']*)?/[^"\']*-p\d+\.html(?:[?#][^"\']*)?)["\']',
        re.IGNORECASE,
    )
    for match in pattern.finditer(unescape(html)):
        href = match.group(1)
        full = urllib.parse.urljoin(origin + "/", href.lstrip("/"))
        if full not in seen:
            seen.add(full)
            links.append(full)
    return links


# ── Khai bao preprocessor ───────────────────────────────────────────────
def register_preprocessors():
    """Dang ky preprocessor chuyen trang listing tiki.vn thanh danh sach san pham."""
    return json.dumps([{
        "id": "tiki-store-products",
        "name": "Tiki Store Products",
        "plugin_id": "",
        "input_type": "html",
        "platform": "tiki.vn",
        "config": {
            "input_type": "html",
            "item_selector": None,
            "url_patterns": [],
            "extract_rules": [],
            "csv_delimiter": None,
            "csv_has_header": None,
            "json_item_path": None,
            "client_type": "chrome",
            "client_timeout_secs": None,
            "client_headless": None,
            "wait_for_selector": None,
            "wait_for_content": None,
            "wait_timeout_ms": None,
        },
    }])


def preprocess_data(data_json):
    """Lay URL san pham tu Tiki API (phan trang bang cursor)
    va luu vao DB NGAY khi tim thay (de progress bar cap nhat realtime).

    Dung API: GET https://api.tiki.vn/seller-store/v2/collections/{cid}/products
    Params: seller_id, cursor, category, limit

    Tra ve [] de bao cho Rust rang item da duoc luu truc tiep vao DB
    (Rust se skip Stage B trich URL trung lap).
    """
    payload = json.loads(data_json) if isinstance(data_json, str) else data_json
    source_url = payload.get("source_url", DEFAULT_SHOP_URL)
    project_id = payload.get("project_id", "")
    db_path = payload.get("db_path", "")
    config = payload.get("config", {}) or {}
    refresh_strategy = "refresh"  # Force full crawl, ignore DB saved strategy

    if refresh_strategy == "update_only":
        crawlflow.log("[TikiShop][preprocess] update_only — skip listing crawl", "info")
        return json.dumps([])

    shop_url = _tiki_shop_url(
        _cfg_get(config, "shop_url", "shopUrl") or source_url
    )

    client_type = (_cfg_get(config, "client_type", "clientType") or "chrome").strip().lower()
    if client_type not in ("reqwest", "chrome", "cdp"):
        client_type = "chrome"
    headless = bool(_cfg_get(config, "headless"))

    max_pages = int((_cfg_get(config, "max_pages") or 0) or 0)
    if max_pages < 1:
        max_pages = 0

    done_pages = set()
    if project_id:
        try:
            done_pages = set(crawlflow.get_done_pages(project_id))
        except Exception:
            done_pages = set()

    # Trich category_id tu URL de loc danh muc tren API.
    parsed = urllib.parse.urlparse(shop_url)
    qd = urllib.parse.parse_qs(parsed.query)
    category_id = qd.get("category_id", [qd.get("category", ["0"])[0]])[0]
    # Tiki Trading dung collection_id = 5
    collection_id = "5"
    crawlflow.log(
        f"[TikiShop][preprocess] category_id={category_id}, collection_id={collection_id}",
        "info",
    )

    # Chrome init 1 lan: visit shop (HTML -> seller_id) + API base (cookies).
    # Cac request API sau nay dung reqwest (Python) khong chua Chrome.
    _init_tiki_session(shop_url, collection_id, category_id)

    seller_id = _TIKI_SELLER_ID or "1"
    crawlflow.log(f"[TikiShop][preprocess] seller_id={seller_id} (tu shop HTML)", "info")

    total_saved = 0
    page_num = 1
    cursor = 0
    limit = DEFAULT_PAGE_SIZE
    delay_ms = int((_cfg_get(config, "delay_ms") or 1000) or 1000)
    if delay_ms < 0:
        delay_ms = 0

    while True:
        if max_pages and page_num > max_pages:
            crawlflow.log(f"[TikiShop][preprocess] Da du max_pages={max_pages}", "info")
            break

        if page_num in done_pages:
            crawlflow.log(
                f"[TikiShop][preprocess] Bo qua page {page_num} (da done, resume)",
                "info",
            )
            cursor += limit
            page_num += 1
            continue

        crawlflow.log(
            f"[TikiShop][preprocess] API page {page_num}: cursor={cursor}, category={category_id}",
            "info",
        )

        try:
            api_products, has_more = _tiki_api_products(
                seller_id, collection_id, category_id, cursor, limit,
                client_type, headless,
            )
        except Exception as e:
            crawlflow.log(
                f"[TikiShop][preprocess] Loi API page {page_num}: {e}", "error"
            )
            break

        if not api_products:
            crawlflow.log(
                f"[TikiShop][preprocess] Khong con san pham, dung tai page {page_num}",
                "info",
            )
            break

        # Chuyen doi cac item API thanh URL san pham va luu vao DB.
        page_urls = []
        page_prods = []
        for item in api_products:
            prod = _extract_tiki_product_from_api_item(item)
            if not prod:
                continue
            page_prods.append(prod)
            p_url = prod.get("url", "")
            if p_url:
                page_urls.append(p_url)

        crawlflow.log(
            f"[TikiShop][preprocess] Tim thay {len(page_urls)} product URL o page {page_num}",
            "info",
        )

        if page_urls and project_id and db_path:
            raw_items = []
            for p_url in page_urls:
                raw_items.append({
                    "source_url": p_url,
                    "item_type": "url",
                    "item_hash": hashlib.sha256(p_url.encode("utf-8")).hexdigest(),
                })
            try:
                res = json.loads(crawlflow.save_raw_items(project_id, db_path, json.dumps(raw_items)))
                saved = int(res.get("inserted", 0))
                total_saved += saved
                crawlflow.log(
                    f"[TikiShop][preprocess] Da luu {saved} URL moi (tong {total_saved}) vao DB",
                    "info",
                )
            except Exception as e:
                crawlflow.log(
                    f"[TikiShop][preprocess] Loi save_raw_items: {e}", "warn"
                )

        # Ghi page vao Excel NGAY (append + dedup), khong phu thuoc export cuoi.
        if page_prods:
            try:
                excel_path, csv_path, dedup_path = _resolve_excel_paths(config, shop_url)
                seen_ids = _load_seen_ids(dedup_path)
                _append_products_to_excel(
                    page_prods, excel_path, csv_path, dedup_path, seen_ids,
                    label=page_num,
                )
            except Exception as e:
                crawlflow.log(
                    f"[TikiShop][preprocess] Loi ghi Excel page {page_num}: {e}", "warn"
                )

        if project_id:
            try:
                crawlflow.mark_page_done(project_id, shop_url, page_num, len(page_urls))
            except Exception:
                pass

        # Neu it hon limit => da het san pham.
        if len(api_products) < limit:
            crawlflow.log(
                f"[TikiShop][preprocess] Het phan trang tai page {page_num} "
                f"(chi {len(api_products)}/{limit})",
                "info",
            )
            break

        if not has_more:
            crawlflow.log(
                f"[TikiShop][preprocess] API bao khong con trang tiep theo tai page {page_num}",
                "info",
            )
            break

        cursor += limit
        page_num += 1
        if delay_ms > 0:
            time.sleep(delay_ms / 1000.0)

    crawlflow.log(
        f"[TikiShop][preprocess] Hoan tat: {total_saved} product URL da luu vao DB "
        f"(max_pages={max_pages or 'unlimited'}, bo qua {len(done_pages)} done)",
        "info",
    )
    return json.dumps([])


# ── Helpers parser chung ────────────────────────────────────────────────
class HTMLContentParser(HTMLParser):
    """Parser HTML don gian de lay text va attribute."""

    def __init__(self):
        super().__init__()
        self.text_parts = []
        self._capture = False
        self._depth = 0
        self._target_tag = None
        self._target_attrs = None
        self.result_attrs = {}

    def extract_text(self, html):
        self.text_parts = []
        self.feed(html)
        return " ".join(self.text_parts).strip()

    def handle_data(self, data):
        if self._capture:
            stripped = data.strip()
            if stripped:
                self.text_parts.append(stripped)

    def handle_starttag(self, tag, attrs):
        if self._target_tag and tag == self._target_tag:
            if self._target_attrs:
                attr_dict = dict(attrs)
                for k, v in self._target_attrs.items():
                    if attr_dict.get(k) == v:
                        self._capture = True
                        self._depth += 1
                        break
            else:
                self._capture = True
                self._depth += 1
        elif self._capture:
            self._depth += 1

    def handle_endtag(self, tag):
        if self._capture:
            self._depth -= 1
            if self._depth <= 0:
                self._capture = False
                self._target_tag = None
                self._target_attrs = None


def _get_text(html, selector):
    """Don gian: lay text content tu HTML."""
    p = HTMLContentParser()
    return p.extract_text(html)


def _spec_value(specs, *keys):
    """Lay gia tri tu specs bang nhieu key co the co."""
    for key in keys:
        val = specs.get(key)
        if val:
            return str(val).strip()
    return ""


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
    """Trich so luong ton kho tu chuoi, VD '10 sản phẩm có sẵn' -> '10'."""
    if val is None:
        return default
    m = re.search(r'\d+', str(val))
    return m.group(0) if m else default


def _clean_category(value):
    """Chuan hoa chuoi category tiki.vn:
    - Bo phan tu 'Home'/'Trang chủ' dau tien cua breadcrumb
    - Noi cac phan con lai bang '>'
    """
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
    # Bo phan tu Home/Trang chủ (ten cung khong mang y nghia danh muc)
    if cleaned and re.match(r'^(home|trang[\s_]?chủ)$', cleaned[0], re.IGNORECASE):
        cleaned = cleaned[1:]
    return ">".join(cleaned)


# Kich thuoc anh lon nhat duoc ho tro boi salt.tikicdn.com CDN
_TIKI_IMAGE_SIZE = "w1280"

# Regex bat tien to kich thuoc cache cua tikicdn (vd /cache/w780/, /cache/750x750/)
_TIKI_SIZE_PREFIX_RE = re.compile(r'^(https?://salt\.tikicdn\.com/cache/)[^/]+/(.*)$')


def _upgrade_tiki_image(url):
    """Chuyen URL anh tiki.vn tu kich thuoc nho (vd /cache/w90/) sang kich thuoc
    lon nhat (w1280). Chi ap dung voi CDN salt.tikicdn.com.
    """
    if not url:
        return url
    url = url.strip()
    if not url.startswith("https://salt.tikicdn.com/"):
        return url
    m = _TIKI_SIZE_PREFIX_RE.match(url)
    if not m:
        return url
    return f"{m.group(1)}{_TIKI_IMAGE_SIZE}/{m.group(2)}"


def _upgrade_tiki_images(value):
    """Upgrade mot hoac nhieu URL anh (chuoi cach nhau boi khoang trang hoac list)."""
    if value is None:
        return value
    if isinstance(value, list):
        return [_upgrade_tiki_image(v) for v in value]
    if isinstance(value, str):
        parts = value.split()
        upgraded = [_upgrade_tiki_image(u) for u in parts]
        if len(parts) > 1:
            return " ".join(upgraded)
        return upgraded[0] if upgraded else ""
    return value


# ── Ghi Excel theo page (append ngay khi page hoan thanh) ───────────────

_TIKI_EXPORT_HEADERS = [
    "STT", "Giá bìa", "Giá bán", "Giảm giá", "Phần trăm", "Tồn kho",
    "Tình trạng", "Thương hiệu", "Tên sản phẩm", "Danh mục",
    "Người bán", "Số lượng review", "SKU", "URL"
]


def _resolve_excel_paths(config, shop_url, fallback_name="tiki_shop"):
    """Xu ly duong dan Excel/CSV/dedup cung export_data.

    Uu tien config.output_dir/outputDir/export_dir, nen Downloads.
    Ten file uu tien projectName, sau do cuoi URL.
    """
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
    """Doc danh sach URL/SKU da ghi truoc do (de append khong trung)."""
    seen_ids = set()
    if os.path.exists(dedup_path):
        try:
            seen_ids = set(json.loads(crawlflow.read_file(dedup_path)))
        except Exception as e:
            crawlflow.log(f"[TikiShop] Loi doc dedup file: {e}", "warn")
            seen_ids = set()
    return seen_ids


def _save_seen_ids(dedup_path, seen_ids):
    try:
        crawlflow.save_file(dedup_path, json.dumps(list(seen_ids), ensure_ascii=False))
    except Exception as e:
        crawlflow.log(f"[TikiShop] Loi ghi dedup file: {e}", "warn")


def _build_export_row(item, row_number):
    """Sao chep product tu API/dulieu parse ra 1 dong Excel (cung dung cho export va ghi theo page)."""
    specs = item.get("specs", {})
    return [
        row_number,
        item.get("old_price", 0),
        item.get("price", 0),
        item.get("discount", 0),
        item.get("discount_rate", 0),
        item.get("stock_quantity") or item.get("stock", ""),
        item.get("availability", ""),
        _spec_value(specs, "Thương hiệu") or item.get("brand_name", ""),
        item.get("name") or item.get("product_name", ""),
        _clean_category(item.get("category", "")),
        item.get("seller_name", ""),
        item.get("review_count", ""),
        item.get("sku", ""),
        item.get("url", ""),
    ]


def _append_products_to_excel(products, excel_path, csv_path, dedup_path, seen_ids, label=None):
    """Append products vao Excel (hoac CSV) vao luc thoi, skip URL/SKU da co.

    Goi sau tung page de file co du lieu ngay, khong phu thuoc export cuoi.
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

    suffix = f" (page {label})" if label is not None else ""
    if has_openpyxl:
        try:
            wb = load_workbook(excel_path)
            ws = wb.active
        except Exception:
            wb = Workbook()
            ws = wb.active
            ws.title = "San pham"
            ws.append(_TIKI_EXPORT_HEADERS)
        next_row = ws.max_row
        for item in new_items:
            ws.append(_build_export_row(item, next_row))
            next_row += 1
        wb.save(excel_path)
        count = len(new_items)
        crawlflow.log(f"[TikiShop] Append {count} san pham vao Excel{suffix}: {excel_path}", "info")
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
                writer.writerow(_TIKI_EXPORT_HEADERS)
            count = existing_count
            for item in new_items:
                writer.writerow(_build_export_row(item, count + 1))
                count += 1
        crawlflow.log(f"[TikiShop] Append {count} san pham vao CSV{suffix}: {csv_path}", "info")

    if batch_keys:
        seen_ids.update(batch_keys)
    _save_seen_ids(dedup_path, seen_ids)
    return count


# ── Reusable "library" filter, registered with the backend ───────────────
# Rust invokes this automatically on every item's parsed data (the `images`
# array) — no hard-coded field surgery inside process_data.
def tiki_filter_parsed_data(data_json):
    """Filter chay tu dong tren parsed data cua tung item.

    Input: JSON string cua mot list gom 1 object item.
    Output: JSON string cua list (cung kich thuoc) voi image/images da duoc
    chuan hoa (len size w1280).
    """
    try:
        items = json.loads(data_json) if isinstance(data_json, str) else data_json
    except Exception:
        return data_json

    for item in items:
        if not isinstance(item, dict):
            continue
        if "image" in item:
            item["image"] = _upgrade_tiki_image(item.get("image", ""))
        if "image_url" in item:
            item["image_url"] = _upgrade_tiki_image(item.get("image_url", ""))
        if "images" in item:
            item["images"] = _upgrade_tiki_images(item.get("images"))
        # stock_quantity: text goc co dang "10 sản phẩm có sẵn" -> chi giu lai so.
        if "stock_quantity" in item:
            item["stock_quantity"] = _stock_number(item.get("stock_quantity"))
        # stock: dong bo voi stock_quantity neu co (uu tien so luong chinh xac).
        if "stock_quantity" in item:
            item["stock"] = item["stock_quantity"]

    return json.dumps(items)


def _extract_attr(html, attr="src"):
    """Lay attribute value tu the HTML dau tien."""
    m = re.search(rf'{attr}\s*=\s*["\']([^"\']+)["\']', html)
    return m.group(1) if m else ""


def _extract_meta_content(html):
    """Lay content tu the meta tag."""
    m = re.search(r'content\s*=\s*["\']([^"\']+)["\']', html)
    return m.group(1) if m else ""


def _extract_specs(html):
    """Lay bang thong so san pham."""
    specs = {}
    rows = re.findall(r'<tr[^>]*>(.*?)</tr>', html, re.DOTALL)
    for row in rows:
        cells = re.findall(r'<t[dh][^>]*>(.*?)</t[dh]>', row, re.DOTALL)
        if len(cells) >= 2:
            key = _get_text(cells[0], "").strip()
            val = _get_text(cells[1], "").strip()
            if key:
                specs[key] = val
    return specs


def _tiki_status(status):
    """Chuyen trang thai tieng Anh cua tiki sang tieng Viet."""
    mapping = {
        "available": "Còn hàng",
        "in_stock": "Còn hàng",
        "out_of_stock": "Hết hàng",
        "sold_out": "Hết hàng",
        "unavailable": "Hết hàng",
        "preorder": "Đặt trước",
        "discontinued": "Ngừng kinh doanh",
    }
    s = (status or "").strip().lower()
    return mapping.get(s, status or "Còn hàng")


def _parse_category_from_breadcrumbs(breadcrumbs, exclude_leaf=None):
    """Breadcrumb tiki: [{ 'name': 'Home' }, { 'name': 'Dien thoai' }, ...].

    Bo phan tu cuoi cung neu no trung voi ten san pham (tiki luon them san
    pham hien tai vao cuoi breadcrumb).
    """
    if not breadcrumbs:
        return ""
    names = []
    for item in breadcrumbs:
        if isinstance(item, dict):
            n = (item.get("name") or "").strip()
            if n:
                names.append(n)
    if exclude_leaf and names and names[-1] == exclude_leaf:
        names = names[:-1]
    return _clean_category(names)


def _parse_specs_from_next_data(product):
    """specifications tiki: [{ 'name': 'Thông số', 'specifications': [{name,value}] }]."""
    specs = {}
    groups = product.get("specifications") or []
    for group in groups:
        if not isinstance(group, dict):
            continue
        for spec in group.get("specifications", []) or []:
            if not isinstance(spec, dict):
                continue
            key = (spec.get("name") or "").strip()
            value = (spec.get("value") or "").strip()
            if key and value:
                specs[key] = value
    return specs


def _parse_product_from_html(html, url):
    """Phan tich HTML trang chi tiet san pham tiki.vn.

    Uu tien: __NEXT_DATA__ (SSR) -> props.initialState.productv2.productData.response.data
    Fallback: the <h1>, gia tri gia .product-price__*, JSON-LD schema.org.
    """
    parser = HTMLContentParser()
    text = parser.extract_text(html)

    name = ""
    price = 0
    old_price = 0
    discount = 0
    discount_rate = 0
    image = ""
    images = []
    sku = ""
    description = ""
    availability = ""
    category = ""
    specs = {}
    seller_name = ""
    seller_id = ""
    brand_name = ""
    brand_id = ""
    review_count = ""
    rating_average = ""
    stock = ""
    stock_quantity = ""
    quantity_sold = ""

    next_data = _extract_next_data(html)
    product = _extract_next_data_product(next_data)

    if isinstance(product, dict):
        name = (product.get("name") or "").strip()

        price = _safe_float(product.get("price"), 0)
        old_price = _safe_float(
            product.get("list_price") or product.get("original_price"), 0
        )
        discount = _safe_float(product.get("discount"), 0)
        discount_rate = _safe_int(product.get("discount_rate"), 0)

        sku = str(product.get("sku") or "").strip()

        brand = product.get("brand") or {}
        if isinstance(brand, dict):
            brand_id = brand.get("id")
            brand_name = (brand.get("name") or "").strip()

        # Tiki seller: field 'current_seller' (hoac 'seller') trong productv2
        seller = product.get("current_seller") or product.get("seller") or {}
        if isinstance(seller, dict):
            seller_id = seller.get("id")
            seller_name = (seller.get("name") or "").strip()

        # Mo ta la HTML -> strip the
        desc = product.get("description") or ""
        if isinstance(desc, str) and desc:
            description = _get_text(desc, "")

        # Hinh anh: images:[{ large_url, thumbnail_url }]
        img_items = product.get("images") or []
        if isinstance(img_items, list):
            for img in img_items:
                if isinstance(img, dict):
                    large = img.get("large_url") or img.get("thumbnail_url") or ""
                    if large:
                        images.append(large)
        thumb = product.get("thumbnail_url") or ""
        if images:
            image = images[0]
        elif thumb:
            image = thumb

        # Ton kho + so luong da ban
        stock_item = product.get("stock_item") or {}
        if isinstance(stock_item, dict):
            qty = stock_item.get("qty")
            if qty is not None:
                stock_quantity = str(qty)
                stock = stock_quantity
        qs = product.get("quantity_sold")
        if qs is not None:
            quantity_sold = str(qs)

        review_count = str(product.get("review_count") or "").strip() or ""
        ra = product.get("rating_average")
        rating_average = str(ra) if ra is not None else ""

        availability = _tiki_status(product.get("inventory_status") or "")

        category = _parse_category_from_breadcrumbs(product.get("breadcrumbs"), exclude_leaf=name)
        specs = _parse_specs_from_next_data(product)

    # ── Fallback khi __NEXT_DATA__ khong co du lieu ────────────────────
    if not name:
        h1_match = re.search(r'<h1[^>]*>(.*?)</h1>', html, re.DOTALL)
        if h1_match:
            name = _get_text(h1_match.group(1), "").strip()

    if not name:
        # Fallback: JSON-LD BreadcrumbList (last item = product name)
        for ld_text in re.findall(
            r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
            html, re.DOTALL | re.IGNORECASE
        ):
            try:
                ld_data = json.loads(ld_text)
                if isinstance(ld_data, dict) and ld_data.get("@type") == "BreadcrumbList":
                    items = ld_data.get("itemListElement", [])
                    if items:
                        last_item = items[-1]
                        name = (last_item.get("name") or "").strip()
                        if name:
                            break
            except (json.JSONDecodeError, AttributeError):
                pass

    # Fallback: name tu URL slug: /<slug>-p<id>.html
    if not name:
        slug_match = re.search(r'/([^/-]+(?:-[^/]+)*)-p\d+\.html', url)
        if slug_match:
            name = slug_match.group(1).replace('-', ' ').strip()

    if price == 0:
        price_patterns = [
            r'<span[^>]*class\s*=\s*["\'][^"\']*product-price__current-price[^"\']*["\'][^>]*>([^<]+)</span>',
            r'<span[^>]*class\s*=\s*["\'][^"\']*price[^"\']*["\'][^>]*>([^<]+)</span>',
        ]
        for pat in price_patterns:
            m = re.search(pat, html)
            if m:
                price = _safe_float(m.group(1))
                if price > 0:
                    break

    if old_price == 0 and price > 0:
        old_match = re.search(
            r'<span[^>]*class\s*=\s*["\'][^"\']*product-price__original-price[^"\']*["\'][^>]*>([^<]+)</span>',
            html,
        )
        if old_match:
            old_price = _safe_float(old_match.group(1))

    if discount == 0 and old_price > price:
        discount = old_price - price
    if discount_rate == 0 and old_price > price:
        discount_rate = int(round((old_price - price) / old_price * 100))

    if not image:
        og_image = re.search(
            r'<meta[^>]*property\s*=\s*["\']og:image["\'][^>]*content\s*=\s*["\']([^"\']+)["\']',
            html,
        )
        if og_image:
            image = og_image.group(1)
        if image and image not in images:
            images.insert(0, image)

    if not sku:
        try:
            product_block = None
            for ld_text in re.findall(
                r'<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
                html, re.DOTALL | re.IGNORECASE
            ):
                ld_data = json.loads(ld_text)
                nodes = []
                if isinstance(ld_data, dict):
                    nodes = ld_data.get("@graph", [ld_data])
                elif isinstance(ld_data, list):
                    nodes = ld_data
                for node in nodes:
                    if isinstance(node, dict) and node.get("@type") == "Product":
                        product_block = node
                        break
                if product_block:
                    break
            if product_block:
                sku = str(product_block.get("sku") or "").strip()
                if product_block.get("offers") and isinstance(product_block["offers"], dict):
                    offer = product_block["offers"]
                    if seller_name == "" and offer.get("seller") and isinstance(offer["seller"], dict):
                        seller_name = (offer["seller"].get("name") or "").strip()
                    if rating_average == "" and offer.get("aggregateRating") is None:
                        pass
                if not brand_name and product_block.get("brand") and isinstance(product_block["brand"], dict):
                    brand_name = (product_block["brand"].get("name") or "").strip()
                if not review_count and isinstance(product_block.get("aggregateRating"), dict):
                    review_count = str(product_block["aggregateRating"].get("reviewCount") or "")
                if not rating_average and isinstance(product_block.get("aggregateRating"), dict):
                    rating_average = str(product_block["aggregateRating"].get("ratingValue") or "")
                if not availability:
                    offer = product_block.get("offers") or {}
                    if isinstance(offer, dict):
                        availability = _tiki_status(offer.get("availability") or "")
        except (json.JSONDecodeError, AttributeError, TypeError):
            pass

    # Mo ta fallback: og:description
    if not description:
        og_desc = re.search(
            r'<meta[^>]*(?:name|property)\s*=\s*["\'](?:og:)?description["\'][^>]*content\s*=\s*["\']([^"\']+)["\']',
            html, re.IGNORECASE,
        )
        if og_desc:
            description = og_desc.group(1).strip()

    # Ton kho fallback
    if not stock:
        stock_match = re.search(r'(?:Số lượng|Tồn kho|Còn lại)\s*[:;]?\s*(\d+)', html, re.IGNORECASE)
        if stock_match:
            stock = stock_match.group(1)
    if not stock_quantity:
        stock_quantity = stock

    if not category:
        breadcrumb = re.search(r'<ul[^>]*class\s*=\s*["\'][^"\']*breadcrumb[^"\']*["\']>(.*?)</ul>', html, re.DOTALL)
        if breadcrumb:
            cats = re.findall(r'<a[^>]*>(.*?)</a>', breadcrumb.group(1))
            if len(cats) >= 2:
                category = _clean_category(_get_text(cats[-1], "").strip())

    if not specs:
        specs = _extract_specs(html)

    return {
        "url": url,
        "name": name or os.path.basename(url),
        "price": price,
        "old_price": old_price,
        "discount": discount,
        "discount_rate": discount_rate,
        "image_url": image,
        "image": image,
        "images": images,
        "sku": sku,
        "description": description[:500] if description else "",
        "specs": specs,
        "category": _clean_category(category),
        "stock": stock,
        "stock_quantity": stock_quantity,
        "quantity_sold": quantity_sold,
        "seller_name": seller_name,
        "seller_id": seller_id,
        "brand_name": brand_name,
        "brand_id": brand_id,
        "review_count": review_count,
        "rating_average": rating_average,
        "availability": availability or "Còn hàng",
        "crawled_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "raw_html": html,
    }


def on_load(config=None):
    crawlflow.log("[TikiShop] Plugin loaded", "info")
    try:
        import openpyxl
        crawlflow.log("[TikiShop] openpyxl available - will use Excel output", "info")
    except ImportError:
        crawlflow.log("[TikiShop] openpyxl not installed - will use CSV output", "warn")

    # Dang ky filter "library" chay tu dong tren parsed data cua tung item.
    # Rust se goi tiki_filter_parsed_data() moi khi co parsed data (mang images).
    try:
        crawlflow.register_filter("parsed_data", tiki_filter_parsed_data)
        crawlflow.log("[TikiShop] Registered 'parsed_data' filter", "info")
    except Exception as e:
        crawlflow.log(f"[TikiShop] register_filter failed: {e}", "warn")


def _crawl_all_products(shop_url, max_pages, delay_ms, client_type=None, headless=None, project_id=None, db_path=None, refresh_strategy="refresh", update_method="check_first_page_until_duplicate", config=None):
    """Tu crawl toan bo san pham cua shop/category tiki.vn qua Tiki API.

    Dung API: GET https://api.tiki.vn/seller-store/v2/collections/{cid}/products
    Params: seller_id, cursor, category, limit

    Flow:
      1. Chrome visit shop page -> lay seller_id + cookies
      2. Chrome visit API base -> set cookies cho api.tiki.vn
      3. Extract cookies tu Chrome session
      4. Close Chrome
      5. Dung reqwest + cookies de goi API cac trang tiep theo

    Moi page xong se duoc ghi vao Excel ngay (append + dedup), khong phu thuoc
    export cuoi. Products duoc tong lap ve cho fetch_data tra ve.
    """
    # --- Buoc 1-3: Chrome init va lay cookies ---
    base_listing_url = _tiki_shop_url(shop_url)
    crawlflow.log(
        f"[TikiShop] Listing base={base_listing_url}", "info"
    )

    # Trich category_id tu URL de loc danh muc tren API.
    parsed = urllib.parse.urlparse(base_listing_url)
    qd = urllib.parse.parse_qs(parsed.query)
    category_id = qd.get("category_id", [qd.get("category", ["0"])[0]])[0]
    # Tiki Trading dung collection_id = 5 (xem curl example: collections/5/products)
    collection_id = "5"
    crawlflow.log(
        f"[TikiShop] category_id={category_id}, collection_id={collection_id}", "info"
    )

    # Chrome init 1 lan: visit shop (lay HTML -> seller_id) + API base (lay cookies).
    # seller_id va cookies duoc lay tu dong, khong can Chrome cho nua.
    _init_tiki_session(base_listing_url, collection_id, category_id)

    seller_id = _TIKI_SELLER_ID or "1"
    crawlflow.log(f"[TikiShop] seller_id={seller_id} (tu shop HTML)", "info")

    # --- Buoc 5: Dung reqwest voi cookies (Chrome init da set session) ---
    products = []
    seen_urls = set()
    page_num = 1
    cursor = 0
    limit = DEFAULT_PAGE_SIZE

    done_pages = set()
    if project_id:
        try:
            done_pages = set(crawlflow.get_done_pages(project_id))
        except Exception:
            done_pages = set()

    while True:
        if max_pages and page_num > max_pages:
            crawlflow.log(f"[TikiShop] Da du max_pages={max_pages}", "info")
            break

        if page_num in done_pages:
            crawlflow.log(f"[TikiShop] Bo qua page {page_num} (da done, resume)", "info")
            cursor += limit
            page_num += 1
            continue

        crawlflow.log(
            f"[TikiShop] API page {page_num}: cursor={cursor}, category={category_id}",
            "info",
        )

        try:
            api_products, has_more = _tiki_api_products(
                seller_id, collection_id, category_id, cursor, limit,
                "reqwest", headless,
            )
        except Exception as e:
            crawlflow.log(f"[TikiShop] Loi API page {page_num}: {e}", "error")
            break

        if not api_products:
            crawlflow.log(f"[TikiShop] Khong con san pham, dung tai page {page_num}", "info")
            break

        # Chuyen doi cac item API thanh dinh dang san pham
        page_products = []
        for item in api_products:
            prod = _extract_tiki_product_from_api_item(item)
            if not prod:
                continue
            p_url = prod.get("url", "")
            if p_url in seen_urls:
                crawlflow.log(f"[TikiShop] Bo qua URL trung lap: {p_url}", "debug")
                continue
            seen_urls.add(p_url)
            page_products.append(prod)

        # Ghi page vao Excel NGAY (append + dedup) de file co du lieu truoc
        # khi crawl hoan thanh / export cuoi chay.
        if page_products:
            try:
                excel_path, csv_path, dedup_path = _resolve_excel_paths(
                    config or {}, base_listing_url
                )
                seen_ids = _load_seen_ids(dedup_path)
                _append_products_to_excel(
                    page_products, excel_path, csv_path, dedup_path, seen_ids,
                    label=page_num,
                )
            except Exception as e:
                crawlflow.log(
                    f"[TikiShop] Loi ghi Excel page {page_num}: {e}", "warn"
                )

        products.extend(page_products)

        # Luu tung luot product URL vao DB NGAY de progress bar cap nhat realtime.
        saved = 0
        if page_products and project_id and db_path:
            raw_items = []
            for p in page_products:
                raw_items.append({
                    "source_url": p.get("url", ""),
                    "item_type": "url",
                    "item_hash": hashlib.sha256(p.get("url", "").encode("utf-8")).hexdigest(),
                })
            try:
                res = json.loads(crawlflow.save_raw_items(project_id, db_path, json.dumps(raw_items)))
                saved = int(res.get("inserted", 0))
                crawlflow.log(
                    f"[TikiShop] Da luu {saved} URL moi vao DB (page {page_num})",
                    "info",
                )
            except Exception as e:
                crawlflow.log(f"[TikiShop] Loi save_raw_items: {e}", "warn")

        if project_id:
            try:
                crawlflow.mark_page_done(project_id, base_listing_url, page_num, len(page_products))
            except Exception as e:
                crawlflow.log(f"[TikiShop] mark_page_done loi: {e}", "warn")

        if len(api_products) < limit:
            crawlflow.log(
                f"[TikiShop] Het phan trang tai page {page_num} "
                f"(chi {len(api_products)}/{limit})",
                "info",
            )
            break

        if not has_more:
            crawlflow.log(f"[TikiShop] API bao khong con trang tiep theo tai page {page_num}", "info")
            break

        cursor += limit
        page_num += 1
        if delay_ms > 0:
            time.sleep(delay_ms / 1000.0)

    crawlflow.log(
        f"[TikiShop] Hoan tat crawl: {len(products)} san pham (tu {len(seen_urls)} URL)",
        "info",
    )
    return products


def fetch_data(config_json):
    """Crawl toan bo san pham cua shop/category tiki.vn va tra ve truc tiep
    N item 'product'.

Plugin tu quyet dinh toan bo logic: phan trang listing (cursor), trich
    product URL, parse chi tiet tu API. Rust chi can gom cac item nay vao
    raw_items (item_type='product') de worker + exporter xu ly tiep; worker
    dung du lieu da parse, khong fetch lai tung trang san pham.
   
    Config:
        shop_url (str, bat buoc): URL cua shop/category (vd:
            https://tiki.vn/cua-hang/tiki-trading?t=product&cid=120473&cursor=0&category_id=316&parent_id=8322)
        max_pages (int, mac dinh: 0): gioi han so trang (0 = khong gioi han)
        delay_ms (int, mac dinh: 1000): nghi giua cac request
        project_id (str): ID project (tu dong inject)
    """
    config = json.loads(config_json) if isinstance(config_json, str) else config_json

    shop_url = _cfg_get(config, "shop_url", "shopUrl", "source_value", "sourceValue", "source_url")
    shop_url = _tiki_shop_url(shop_url)
    crawlflow.log(f"[TikiShop][fetch_data] shop_url={shop_url}", "info")

    max_pages = int((_cfg_get(config, "max_pages") or 0) or 0)
    if max_pages < 1:
        max_pages = 0  # 0 = unlimited
    delay_ms = int((_cfg_get(config, "delay_ms") or 1000) or 1000)
    if delay_ms < 0:
        delay_ms = 0

    # Chon kenh fetch: mac dinh dung Chrome (toan bo plugin dung chrome).
    # Doc tu config (clientType) hoac urlSettings.httpClient.clientType cua node.
    client_type = (_cfg_get(config, "clientType", "client_type")
                   or (config.get("urlSettings") or {}).get("httpClient", {}).get("clientType")
                   or "chrome")
    client_type = str(client_type).strip().lower()
    if client_type not in ("reqwest", "chrome", "cdp"):
        client_type = "chrome"
    headless = bool(_cfg_get(config, "headless")
                    or (config.get("urlSettings") or {}).get("httpClient", {}).get("headless", False))

    crawlflow.log(
        f"[TikiShop][fetch_data] Bat dau crawl shop={shop_url} (max_pages={max_pages}, client={client_type})",
        "info",
    )

    refresh_strategy = "refresh"  # Force full crawl, ignore DB saved strategy
    update_method = config.get("update_method") or "check_first_page_until_duplicate"
    crawlflow.log(
        f"[TikiShop][fetch_data] refresh_strategy={refresh_strategy} (forced), update_method={update_method}",
        "info",
    )

    products = _crawl_all_products(
        shop_url, max_pages, delay_ms, client_type, headless,
        config.get("project_id"), config.get("db_path"), refresh_strategy, update_method,
        config=config,
    )

    # Dung dinh dang item ma Rust/worker hieu: item_type='product' voi
    # cac field da trich xuat tu API. Worker se unwrap JSON nay truc tiep,
    # khong fetch lai tung trang san pham bang Chrome.
    items = []
    for p in products:
        item_url = p.get("url", "")
        item_hash = (
            hashlib.sha256(item_url.encode("utf-8")).hexdigest()
            if item_url
            else hashlib.sha256(json.dumps(p, ensure_ascii=False).encode("utf-8")).hexdigest()
        )
        item = {
            "source_url": item_url,
            "item_type": "product",
            "item_hash": item_hash,
            "url": item_url,
            "product_name": p.get("name", ""),
            "name": p.get("name", ""),
            "image_url": p.get("image", ""),
            "extracted_url": item_url,
        }
        # Flatten toan bo field tu API (price, specs, category, seller, ...)
        for k, v in p.items():
            item.setdefault(k, v)
        items.append(item)

    crawlflow.log(
        f"[TikiShop][fetch_data] Hoan tat: {len(items)} san pham",
        "info",
    )
    return json.dumps(items)


def process_data(data_json, config_json):
    """Chuan hoa du lieu san pham."""
    data = json.loads(data_json) if isinstance(data_json, str) else data_json
    config = json.loads(config_json) if isinstance(config_json, str) else config_json

    total = len(data)
    crawlflow.log(f"[TikiShop][process] Bat dau chuan hoa {total} san pham", "info")

    normalized = []
    for idx, item in enumerate(data, 1):
        norm = {
            "url": item.get("url", ""),
            "name": (item.get("name") or item.get("product_name") or "").strip(),
            "price": _safe_float(item.get("price", 0)),
            "old_price": _safe_float(item.get("old_price", 0)),
            "discount": _safe_float(item.get("discount", 0)),
            "discount_rate": _safe_int(item.get("discount_rate", 0)),
            "image": item.get("image", ""),
            "image_url": item.get("image_url", ""),
            "images": item.get("images"),
            "sku": item.get("sku", "").strip(),
            "description": (item.get("description", "") or "").strip(),
            "category": _clean_category(item.get("category", "")),
            "availability": _tiki_status(item.get("availability", "")),
            "stock": item.get("stock", ""),
            "stock_quantity": item.get("stock_quantity", ""),
            "quantity_sold": item.get("quantity_sold", ""),
            "seller_name": item.get("seller_name", ""),
            "seller_id": item.get("seller_id", ""),
            "brand_name": item.get("brand_name", ""),
            "brand_id": item.get("brand_id", ""),
            "review_count": item.get("review_count", ""),
            "rating_average": item.get("rating_average", ""),
            "crawled_at": item.get("crawled_at", datetime.now().strftime("%Y-%m-%dT%H:%M:%S")),
            "specs": item.get("specs", {}),
        }
        name = norm["name"] or "(khong ten)"
        price_str = f" | gia: {norm['price']}" if norm["price"] else ""
        crawlflow.log(
            f"[TikiShop][process] [{idx}/{total}] \"{name}\"{price_str} | {norm['url']}",
            "debug",
        )
        normalized.append(norm)

    crawlflow.log(f"[TikiShop][process] Hoan tat chuan hoa {len(normalized)}/{total} san pham", "info")
    return json.dumps(normalized)


def export_data(data_json, config_json):
    """Xuat du lieu ra Excel/CSV voi co che append + check trung.

    Dinh dang cot: STT, Gia bia, Gia ban, Giam gia, Phan tram, Ton kho,
                   Tinh trang, Thuong hieu, Ten san pham, Danh muc,
                   Nguoi ban, So luong review, SKU, URL

    Ghi log vao file dedup de tranh trung lap.
    Luon append vao file Excel (doc file cu, them rows moi, ghi de).
    """
    data = json.loads(data_json) if isinstance(data_json, str) else data_json
    config = json.loads(config_json) if isinstance(config_json, str) else config_json

    project_id = config.get("project_id", "default")
    output_dir = config.get("output_dir")
    if not output_dir:
        # Mac dinh dung thu muc Downloads cua user hien tai
        output_dir = os.path.join(os.path.expanduser("~"), "Downloads")
    os.makedirs(output_dir, exist_ok=True)

    # Lay ten shop: uu tien projectName tu config (neu co), sau do lay tu URL
    project_name = config.get("projectName", "")
    shop_url = config.get("shop_url", "")
    shop_name = "tiki_shop"

    if project_name:
        # Dung project name neu duoc cung cap
        shop_name = project_name.replace("?", "_").replace("&", "_").replace("/", "_").replace("\\", "_")
    elif shop_url:
        # Neu khong co project name, lay tu URL
        parts = shop_url.rstrip("/").split("/")
        if parts:
            shop_name = parts[-1].replace("?", "_").replace("&", "_")

    started_at = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    total_items = len(data)

    crawlflow.log(f"[TikiShop] Bat dau export {total_items} san pham", "info")

    # ── Dedup: doc file dedup ────────────────────────────────────────
    dedup_path = os.path.join(output_dir, f".{shop_name}_dedup.json")
    seen_ids = set()
    if os.path.exists(dedup_path):
        try:
            content = crawlflow.read_file(dedup_path)
            seen_ids = set(json.loads(content))
            crawlflow.log(f"[TikiShop] Da doc {len(seen_ids)} ID da xu ly tu file dedup", "info")
        except Exception as e:
            crawlflow.log(f"[TikiShop] Loi doc dedup file: {e}", "warn")

    # Loc san pham moi
    new_products = []
    for item in data:
        dedup_key = item.get("url", "") or item.get("sku", "")
        if dedup_key and dedup_key in seen_ids:
            continue
        new_products.append(item)

    crawlflow.log(f"[TikiShop] Sau dedup: {len(new_products)} san pham moi (da bo qua {len(data) - len(new_products)} san pham trung)", "info")

    if not new_products:
        crawlflow.log("[TikiShop] Khong co san pham moi de export", "info")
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

    # ── Xuat Excel (append ngay, dedup theo URL/SKU) ───────────────────────
    excel_path = os.path.join(output_dir, f"{shop_name}_products.xlsx")
    csv_path = os.path.join(output_dir, f"{shop_name}_products.csv")

    try:
        from openpyxl import Workbook, load_workbook  # noqa: F401
        has_openpyxl = True
    except ImportError:
        has_openpyxl = False

    count = _append_products_to_excel(
        new_products, excel_path, csv_path, dedup_path, seen_ids
    )
    crawlflow.log(f"[TikiShop] Da ghi {count} san pham moi vao Excel/CSV", "info")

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
        "message": f"Export hoan thanh: {count} san pham moi",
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
    """Ghi san pham vao file Excel (append neu file da ton tai)."""
    from openpyxl import Workbook, load_workbook

    try:
        wb = load_workbook(filepath)
        ws = wb.active
        crawlflow.log(f"[TikiShop] Mo file Excel co san: {filepath}", "info")
    except Exception:
        wb = Workbook()
        ws = wb.active
        ws.title = "San pham"
        headers = [
            "STT", "Giá bìa", "Giá bán", "Giảm giá", "Phần trăm", "Tồn kho",
            "Tình trạng", "Thương hiệu", "Tên sản phẩm", "Danh mục",
            "Người bán", "Số lượng review", "SKU", "URL"
        ]
        ws.append(headers)
        crawlflow.log(f"[TikiShop] Tao file Excel moi: {filepath}", "info")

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
            item.get("discount", 0),
            item.get("discount_rate", 0),
            item.get("stock_quantity") or item.get("stock", ""),
            item.get("availability", ""),
            _spec_value(specs, "Thương hiệu") or item.get("brand_name", ""),
            item.get("name") or item.get("product_name", ""),
            _clean_category(item.get("category", "")),
            item.get("seller_name", ""),
            item.get("review_count", ""),
            item.get("sku", ""),
            item.get("url", ""),
        ]
        ws.append(row)
        count += 1

    wb.save(filepath)
    crawlflow.log(f"[TikiShop] Da them {count} dong vao Excel", "info")
    return count


def _export_csv(products, filepath):
    """Fallback: ghi CSV."""
    import csv

    mode = "a" if os.path.exists(filepath) else "w"
    has_header = mode == "w"

    # Count existing data rows to continue STT
    existing_count = 0
    if mode == "a" and os.path.exists(filepath):
        with open(filepath, "r", encoding="utf-8-sig") as f:
            existing_count = sum(1 for _ in f) - 1  # subtract header row

    with open(filepath, mode, newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        if has_header:
            writer.writerow([
                "STT", "Giá bìa", "Giá bán", "Giảm giá", "Phần trăm", "Tồn kho",
                "Tình trạng", "Thương hiệu", "Tên sản phẩm", "Danh mục",
                "Người bán", "Số lượng review", "SKU", "URL"
            ])

        count = existing_count
        for item in products:
            specs = item.get("specs", {})

            writer.writerow([
                count + 1,
                item.get("old_price", 0),
                item.get("price", 0),
                item.get("discount", 0),
                item.get("discount_rate", 0),
                item.get("stock_quantity") or item.get("stock", ""),
                item.get("availability", ""),
                _spec_value(specs, "Thương hiệu") or item.get("brand_name", ""),
                item.get("name") or item.get("product_name", ""),
                _clean_category(item.get("category", "")),
                item.get("seller_name", ""),
                item.get("review_count", ""),
                item.get("sku", ""),
                item.get("url", ""),
            ])
            count += 1

    crawlflow.log(f"[TikiShop] Da them {count} dong vao CSV", "info")
    return count


def _update_progress(project_id, data):
    """Cap nhat progress vao Rust backend."""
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
        crawlflow.log(f"[TikiShop] Loi update progress: {e}", "error")


def on_unload():
    crawlflow.log("[TikiShop] Plugin unloaded", "info")