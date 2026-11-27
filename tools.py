"""TOOLS layer: the ten store tools the Gemini agent can call.

Every function talks to the original FastAPI backend over HTTP. Nothing here
touches SQLite directly and nothing is ever invented: each result is built from
the backend's JSON response.

Return contract (always a JSON-serialisable ``dict``)::

    {"success": True,  ...backend data...}
    {"success": False, "error": "<human readable>", "error_type": "<category>"}

``error_type`` is one of ``validation``, ``not_found``, ``insufficient_stock``,
``empty_cart``, ``forbidden``, ``backend_unavailable``, ``backend_error``.

Paths are called without a trailing slash because that is how the starter
backend declares its routes (``/categories/`` would only 307-redirect to
``/categories``).
"""

from __future__ import annotations

import logging
import re
from typing import Any, Optional

import requests

from config import settings

logger = logging.getLogger("tools")

_session = requests.Session()
_base_url: str = settings.backend_url
_timeout: float = settings.http_timeout


def configure(base_url: Optional[str] = None, timeout: Optional[float] = None) -> None:
    """Point the tools at another backend (used by tests and the simulator)."""
    global _base_url, _timeout
    if base_url:
        _base_url = base_url.rstrip("/")
    if timeout:
        _timeout = timeout


def get_backend_url() -> str:
    """Return the backend base URL the tools currently use."""
    return _base_url


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _fail(error: str, error_type: str, **extra: Any) -> dict[str, Any]:
    return {"success": False, "error": error, "error_type": error_type, **extra}


def _classify(status: int, detail: str) -> str:
    lowered = detail.lower()
    if status == 404:
        return "not_found"
    if status == 403:
        return "forbidden"
    if "stock" in lowered:
        return "insufficient_stock"
    if "cart is empty" in lowered:
        return "empty_cart"
    if status in (400, 409, 422):
        return "validation"
    return "backend_error"


def _request(method: str, path: str, **kwargs: Any) -> tuple[bool, Any]:
    """Perform one HTTP call. Returns ``(True, json)`` or ``(False, failure_dict)``."""
    url = f"{_base_url}{path}"
    try:
        response = _session.request(method, url, timeout=_timeout, **kwargs)
    except requests.Timeout:
        logger.warning("backend timeout %s %s", method, path)
        return False, _fail("The store backend did not respond in time.", "backend_unavailable")
    except requests.RequestException as exc:
        logger.warning("backend unreachable %s %s: %s", method, path, exc.__class__.__name__)
        return False, _fail("The store backend is unreachable right now.", "backend_unavailable")

    try:
        payload = response.json()
    except ValueError:
        payload = None

    if response.ok:
        logger.info("backend %s %s -> %s", method, _mask_path(path), response.status_code)
        return True, payload

    detail = payload.get("detail") if isinstance(payload, dict) else None
    if isinstance(detail, list):  # FastAPI/Pydantic validation error list
        detail = "; ".join(str(d.get("msg", d)) for d in detail)
    detail = str(detail or f"Backend returned HTTP {response.status_code}")
    logger.info("backend %s %s -> %s (%s)", method, _mask_path(path), response.status_code, detail)
    return False, _fail(detail, _classify(response.status_code, detail), status_code=response.status_code)


def _mask_path(path: str) -> str:
    """Hide customer phone numbers in log lines (e.g. /cart/201001234567 -> /cart/201***567)."""
    return re.sub(r"\d{7,}", lambda m: f"{m.group()[:3]}***{m.group()[-3:]}", path)


def _positive_int(value: Any, name: str) -> Optional[int]:
    """Coerce model-provided numbers (Gemini may send ``3.0``) to a positive int."""
    if isinstance(value, bool):
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, str) and value.strip().isdigit():
        value = int(value.strip())
    if isinstance(value, int) and value > 0:
        return value
    return None


def _clean_customer(customer_name: Any) -> Optional[str]:
    if not isinstance(customer_name, str):
        return None
    cleaned = customer_name.strip()
    if not cleaned or len(cleaned) > 100 or "/" in cleaned:
        return None
    return cleaned


def _product_view(product: dict[str, Any]) -> dict[str, Any]:
    stock = int(product.get("stock", 0))
    return {
        "id": product["id"],
        "name": product["name"],
        "description": product.get("description"),
        "price": product["price"],
        "stock": stock,
        "in_stock": stock > 0,
        "category_id": product.get("category_id"),
    }


# ---------------------------------------------------------------------------
# 1. list_categories  ->  GET /categories
# ---------------------------------------------------------------------------

def list_categories() -> dict[str, Any]:
    """List every product category in the store.

    Use this when the customer asks what the store sells or which sections exist,
    or to find a ``category_id`` for :func:`search_products`.

    Returns:
        ``{"success": True, "categories": [{"id", "name", "description"}], "count": n}``
    """
    ok, data = _request("GET", "/categories")
    if not ok:
        return data
    return {"success": True, "categories": data, "count": len(data)}


# ---------------------------------------------------------------------------
# 2. search_products  ->  GET /products
# ---------------------------------------------------------------------------

def search_products(
    keyword: str = "",
    category_id: Optional[int] = None,
    in_stock_only: bool = False,
) -> dict[str, Any]:
    """Search the catalog by product name and/or category.

    Product names in the catalog are in English, so pass an English keyword
    (e.g. "keyboard", "gaming mouse"). If the full phrase matches nothing, each
    significant word is searched separately and results are ranked by how many
    words they match, so "gaming keyboard" still finds "Mechanical Keyboard".

    Args:
        keyword: Words to look for in the product name. Empty = all products.
        category_id: Restrict to one category (from :func:`list_categories`).
        in_stock_only: If true, hide products whose stock is 0.

    Returns:
        ``{"success": True, "products": [{"id", "name", "price", "stock", "in_stock", ...}], "count": n}``
        Every price and stock value comes straight from the database.
    """
    params: dict[str, Any] = {"limit": 100}
    if category_id is not None:
        cid = _positive_int(category_id, "category_id")
        if cid is None:
            return _fail("category_id must be a positive integer.", "validation")
        params["category_id"] = cid
    if in_stock_only:
        params["in_stock_only"] = "true"

    keyword = (keyword or "").strip() if isinstance(keyword, str) else ""
    if len(keyword) > 100:
        return _fail("keyword is too long.", "validation")

    ok, data = _request("GET", "/products", params={**params, **({"search": keyword} if keyword else {})})
    if not ok:
        return data

    matched_by = "full_phrase"
    if not data and keyword:
        words = [w for w in re.split(r"[\s\-_,]+", keyword) if len(w) >= 3]
        if len(words) > 1:
            scores: dict[int, int] = {}
            found: dict[int, dict[str, Any]] = {}
            for word in words:
                ok, partial = _request("GET", "/products", params={**params, "search": word})
                if not ok:
                    return partial
                for product in partial:
                    found[product["id"]] = product
                    scores[product["id"]] = scores.get(product["id"], 0) + 1
            data = sorted(found.values(), key=lambda p: (-scores[p["id"]], p["id"]))
            matched_by = "individual_words"

    products = [_product_view(p) for p in data]
    result: dict[str, Any] = {"success": True, "products": products, "count": len(products)}
    if keyword:
        result["matched_by"] = matched_by
    if not products:
        result["message"] = "No products matched this search."
    return result


# ---------------------------------------------------------------------------
# 3. get_product_details  ->  GET /products/{id}
# ---------------------------------------------------------------------------

def get_product_details(product_id: int) -> dict[str, Any]:
    """Get the full, current details of one product: description, price and stock.

    Args:
        product_id: Product ID (from :func:`search_products`).

    Returns:
        ``{"success": True, "product": {...}}`` or a ``not_found`` failure.
    """
    pid = _positive_int(product_id, "product_id")
    if pid is None:
        return _fail("product_id must be a positive integer.", "validation")
    ok, data = _request("GET", f"/products/{pid}")
    if not ok:
        return data
    return {"success": True, "product": _product_view(data)}


# ---------------------------------------------------------------------------
# 4. get_customer_cart  ->  GET /cart/{name}
# ---------------------------------------------------------------------------

def get_customer_cart(customer_name: str) -> dict[str, Any]:
    """Show the items, quantities and total of a customer's cart.

    Args:
        customer_name: The customer's identifier (their WhatsApp number).

    Returns:
        ``{"success": True, "items": [{"id" (cart item id), "product_name", "unit_price",
        "quantity", "subtotal"}], "total_items": n, "total_price": x, "is_empty": bool}``
    """
    customer = _clean_customer(customer_name)
    if customer is None:
        return _fail("A valid customer identifier is required.", "validation")
    ok, data = _request("GET", f"/cart/{customer}")
    if not ok:
        return data
    return {
        "success": True,
        "items": data["items"],
        "total_items": data["total_items"],
        "total_price": data["total_price"],
        "is_empty": not data["items"],
    }


# ---------------------------------------------------------------------------
# 5. add_item_to_cart  ->  POST /cart/items
# ---------------------------------------------------------------------------

def add_item_to_cart(customer_name: str, product_id: int, quantity: int = 1) -> dict[str, Any]:
    """Add a quantity of a product to the customer's cart (stock is checked first).

    The product is looked up before the cart is changed, so an unknown product
    or insufficient stock is reported without mutating anything.

    Args:
        customer_name: The customer's identifier (their WhatsApp number).
        product_id: Product ID returned by :func:`search_products`.
        quantity: How many units to add (positive integer, default 1).

    Returns:
        ``{"success": True, "cart_item": {"id", "product_name", "unit_price", "quantity", "subtotal"}}``
        or a failure such as ``insufficient_stock`` / ``not_found``.
    """
    customer = _clean_customer(customer_name)
    if customer is None:
        return _fail("A valid customer identifier is required.", "validation")
    pid = _positive_int(product_id, "product_id")
    if pid is None:
        return _fail("product_id must be a positive integer.", "validation")
    qty = _positive_int(quantity, "quantity")
    if qty is None:
        return _fail("quantity must be a positive whole number.", "validation")

    product = get_product_details(pid)
    if not product["success"]:
        return product
    if product["product"]["stock"] < qty:
        p = product["product"]
        return _fail(
            f"Not enough stock for '{p['name']}': requested {qty}, available {p['stock']}.",
            "insufficient_stock",
            product_id=pid,
            product_name=p["name"],
            available_stock=p["stock"],
        )

    ok, data = _request("POST", "/cart/items", json={"customer_name": customer, "product_id": pid, "quantity": qty})
    if not ok:
        return data
    result: dict[str, Any] = {"success": True, "cart_item": data}
    # Include the whole cart after the change so the model can confirm the cart
    # before checkout without spending another Gemini round on get_customer_cart.
    cart = get_customer_cart(customer)
    if cart["success"]:
        result["cart_after_add"] = {k: cart[k] for k in ("items", "total_items", "total_price")}
    return result


# ---------------------------------------------------------------------------
# 6. remove_cart_item  ->  DELETE /cart/items/{id}
# ---------------------------------------------------------------------------

def remove_cart_item(item_id: int, customer_name: Optional[str] = None) -> dict[str, Any]:
    """Remove one line from the cart by its cart item ID.

    Args:
        item_id: The cart line ``id`` shown by :func:`get_customer_cart`
            (not the product id).
        customer_name: Owner of the cart. When given, the backend refuses to
            delete a line that belongs to someone else (the agent always sets it).

    Returns:
        ``{"success": True, "message": ...}`` or a ``not_found`` / ``forbidden`` failure.
    """
    iid = _positive_int(item_id, "item_id")
    if iid is None:
        return _fail("item_id must be a positive integer.", "validation")
    params = {}
    if customer_name is not None:
        customer = _clean_customer(customer_name)
        if customer is None:
            return _fail("A valid customer identifier is required.", "validation")
        params["customer_name"] = customer
    ok, data = _request("DELETE", f"/cart/items/{iid}", params=params)
    if not ok:
        return data
    return {"success": True, "removed_item_id": iid, "message": data.get("message", "Item removed from cart")}


# ---------------------------------------------------------------------------
# 7. clear_customer_cart  ->  DELETE /cart/{name}
# ---------------------------------------------------------------------------

def clear_customer_cart(customer_name: str) -> dict[str, Any]:
    """Empty the customer's whole cart so they can start over.

    Args:
        customer_name: The customer's identifier (their WhatsApp number).

    Returns:
        ``{"success": True, "message": ...}``
    """
    customer = _clean_customer(customer_name)
    if customer is None:
        return _fail("A valid customer identifier is required.", "validation")
    ok, data = _request("DELETE", f"/cart/{customer}")
    if not ok:
        return data
    return {"success": True, "message": data.get("message", "Cart cleared")}


# ---------------------------------------------------------------------------
# 8. checkout_cart  ->  POST /orders/checkout
# ---------------------------------------------------------------------------

def checkout_cart(
    customer_name: str,
    shipping_address: str,
    customer_phone: Optional[str] = None,
) -> dict[str, Any]:
    """Place the order: confirm the cart, deduct real stock and create an order ID.

    Refuses to run without a usable shipping address. An empty cart or missing
    stock is reported by the backend and nothing is changed.

    Args:
        customer_name: The customer's identifier (their WhatsApp number).
        shipping_address: Full delivery address given by the customer.
        customer_phone: Optional contact phone stored on the order.

    Returns:
        ``{"success": True, "order": {"id", "total_price", "status", "shipping_address", "items": [...]}}``
    """
    customer = _clean_customer(customer_name)
    if customer is None:
        return _fail("A valid customer identifier is required.", "validation")
    address = shipping_address.strip() if isinstance(shipping_address, str) else ""
    if len(address) < 3:
        return _fail("A shipping address is required before checkout.", "validation")
    if len(address) > 300:
        return _fail("The shipping address is too long.", "validation")

    body: dict[str, Any] = {"customer_name": customer, "shipping_address": address}
    if customer_phone:
        body["customer_phone"] = str(customer_phone)[:32]
    ok, data = _request("POST", "/orders/checkout", json=body)
    if not ok:
        return data
    return {"success": True, "order": data}


# ---------------------------------------------------------------------------
# 9. track_order  ->  GET /orders/{id}
# ---------------------------------------------------------------------------

def track_order(order_id: int, customer_name: Optional[str] = None) -> dict[str, Any]:
    """Look up an order's current status, items, total and shipping address.

    Args:
        order_id: The order number.
        customer_name: When given, only the owner's orders are visible (the agent always sets it).

    Returns:
        ``{"success": True, "order": {...}}`` or a ``not_found`` / ``forbidden`` failure.
    """
    oid = _positive_int(order_id, "order_id")
    if oid is None:
        return _fail("order_id must be a positive integer.", "validation")
    params = {}
    if customer_name is not None:
        customer = _clean_customer(customer_name)
        if customer is None:
            return _fail("A valid customer identifier is required.", "validation")
        params["customer_name"] = customer
    ok, data = _request("GET", f"/orders/{oid}", params=params)
    if not ok:
        return data
    return {"success": True, "order": data}


# ---------------------------------------------------------------------------
# 10. cancel_order  ->  PUT /orders/{id}/cancel
# ---------------------------------------------------------------------------

def cancel_order(order_id: int, customer_name: Optional[str] = None) -> dict[str, Any]:
    """Cancel an active order; the backend returns its quantities to stock.

    Only ``pending``/``processing`` orders can be cancelled, and an order can be
    cancelled only once (stock is never restored twice).

    Args:
        order_id: The order number.
        customer_name: When given, the backend refuses to cancel another customer's order.

    Returns:
        ``{"success": True, "order": {... "status": "cancelled"}}`` or a failure.
    """
    oid = _positive_int(order_id, "order_id")
    if oid is None:
        return _fail("order_id must be a positive integer.", "validation")
    params = {}
    if customer_name is not None:
        customer = _clean_customer(customer_name)
        if customer is None:
            return _fail("A valid customer identifier is required.", "validation")
        params["customer_name"] = customer
    ok, data = _request("PUT", f"/orders/{oid}/cancel", params=params)
    if not ok:
        return data
    return {"success": True, "order": data}


ALL_TOOLS = [
    list_categories,
    search_products,
    get_product_details,
    get_customer_cart,
    add_item_to_cart,
    remove_cart_item,
    clear_customer_cart,
    checkout_cart,
    track_order,
    cancel_order,
]
