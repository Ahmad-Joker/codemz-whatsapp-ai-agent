"""Each of the ten tools against the real backend, plus error handling."""

from __future__ import annotations

import inspect

import pytest

import tools
from conftest import HEADPHONES, KEYBOARD, MONITOR, MOUSE, SPEAKER, product


def test_all_ten_tools_have_type_hints_and_docstrings():
    expected = ["list_categories", "search_products", "get_product_details", "get_customer_cart",
                "add_item_to_cart", "remove_cart_item", "clear_customer_cart", "checkout_cart",
                "track_order", "cancel_order"]
    assert [fn.__name__ for fn in tools.ALL_TOOLS] == expected
    for fn in tools.ALL_TOOLS:
        assert fn.__doc__ and len(fn.__doc__.strip()) > 30, fn.__name__
        sig = inspect.signature(fn)
        assert sig.return_annotation is not inspect.Signature.empty, fn.__name__
        for param in sig.parameters.values():
            assert param.annotation is not inspect.Parameter.empty, (fn.__name__, param.name)


# 1
def test_list_categories(api):
    r = tools.list_categories()
    assert r["success"] and r["count"] == 3
    assert {c["name"] for c in r["categories"]} == {"Electronics", "Accessories", "Audio"}


# 2
def test_search_products_by_keyword(api):
    r = tools.search_products(keyword="mechanical keyboard")
    assert r["success"] and r["count"] == 1
    kb = r["products"][0]
    assert (kb["id"], kb["price"], kb["stock"], kb["in_stock"]) == (KEYBOARD, 89.99, 12, True)


def test_search_products_multiword_fallback(api):
    r = tools.search_products(keyword="gaming keyboard")  # no product has this exact phrase
    assert r["success"] and r["matched_by"] == "individual_words"
    names = [p["name"] for p in r["products"]]
    assert "Mechanical Keyboard" in names and "Wireless Gaming Mouse" in names


def test_search_products_by_category_and_stock(api):
    audio = tools.search_products(category_id=3)
    assert {p["id"] for p in audio["products"]} == {HEADPHONES, SPEAKER}
    in_stock = tools.search_products(category_id=3, in_stock_only=True)
    assert [p["id"] for p in in_stock["products"]] == [HEADPHONES]


def test_search_products_no_match(api):
    r = tools.search_products(keyword="refrigerator")
    assert r["success"] and r["count"] == 0 and "No products" in r["message"]


# 3
def test_get_product_details(api):
    r = tools.get_product_details(MOUSE)
    assert r["success"] and r["product"]["name"] == "Wireless Gaming Mouse" and r["product"]["price"] == 49.99


def test_get_product_details_unknown_and_invalid(api):
    assert tools.get_product_details(999)["error_type"] == "not_found"
    assert tools.get_product_details(-1)["error_type"] == "validation"
    assert tools.get_product_details("abc")["error_type"] == "validation"  # type: ignore[arg-type]


# 4 + 5
def test_add_item_and_get_customer_cart(api):
    added = tools.add_item_to_cart("201000000001", KEYBOARD, 2)
    assert added["success"] and added["cart_item"]["quantity"] == 2 and added["cart_item"]["subtotal"] == 179.98
    assert added["cart_after_add"]["total_price"] == 179.98  # whole cart returned with the add
    cart = tools.get_customer_cart("201000000001")
    assert cart["success"] and cart["total_items"] == 2 and cart["total_price"] == 179.98 and not cart["is_empty"]
    other = tools.get_customer_cart("201000000002")
    assert other["is_empty"]  # carts are per customer
    second = tools.add_item_to_cart("201000000001", MOUSE)
    assert second["cart_after_add"]["total_items"] == 3 and second["cart_after_add"]["total_price"] == 229.97
    assert second["cart_after_add"] == {k: tools.get_customer_cart("201000000001")[k]
                                        for k in ("items", "total_items", "total_price")}


def test_add_item_accepts_float_quantity_from_model(api):
    assert tools.add_item_to_cart("c", MOUSE, 2.0)["cart_item"]["quantity"] == 2  # type: ignore[arg-type]


def test_add_item_rejects_insufficient_stock_without_mutation(api):
    r = tools.add_item_to_cart("c", MONITOR, 5)
    assert not r["success"] and r["error_type"] == "insufficient_stock" and r["available_stock"] == 4
    assert tools.get_customer_cart("c")["is_empty"]
    assert tools.add_item_to_cart("c", SPEAKER)["error_type"] == "insufficient_stock"


def test_add_item_rejects_bad_input(api):
    assert tools.add_item_to_cart("c", 999)["error_type"] == "not_found"
    assert tools.add_item_to_cart("c", MOUSE, -1)["error_type"] == "validation"
    assert tools.add_item_to_cart("c", MOUSE, 0)["error_type"] == "validation"
    assert tools.add_item_to_cart("", MOUSE)["error_type"] == "validation"
    assert tools.add_item_to_cart("a/b", MOUSE)["error_type"] == "validation"


# 6
def test_remove_cart_item(api):
    item_id = tools.add_item_to_cart("c", MOUSE)["cart_item"]["id"]
    r = tools.remove_cart_item(item_id, customer_name="c")
    assert r["success"] and tools.get_customer_cart("c")["is_empty"]
    assert tools.remove_cart_item(item_id)["error_type"] == "not_found"


def test_remove_cart_item_of_another_customer_forbidden(api):
    item_id = tools.add_item_to_cart("victim", MOUSE)["cart_item"]["id"]
    r = tools.remove_cart_item(item_id, customer_name="attacker")
    assert r["error_type"] == "forbidden"
    assert not tools.get_customer_cart("victim")["is_empty"]


# 7
def test_clear_customer_cart(api):
    tools.add_item_to_cart("c", MOUSE)
    tools.add_item_to_cart("c", KEYBOARD)
    tools.add_item_to_cart("someone_else", KEYBOARD)
    assert tools.clear_customer_cart("c")["success"]
    assert tools.get_customer_cart("c")["is_empty"]
    assert not tools.get_customer_cart("someone_else")["is_empty"]


# 8
def test_checkout_cart_success(api):
    tools.add_item_to_cart("c", KEYBOARD)
    tools.add_item_to_cart("c", MOUSE)
    r = tools.checkout_cart("c", "القاهرة - المعادي", customer_phone="201000000001")
    assert r["success"]
    order = r["order"]
    assert order["total_price"] == 139.98 and order["shipping_address"] == "القاهرة - المعادي"
    assert order["customer_phone"] == "201000000001"
    assert product(api, KEYBOARD)["stock"] == 11 and product(api, MOUSE)["stock"] == 24


def test_checkout_requires_address_and_items(api):
    tools.add_item_to_cart("c", MOUSE)
    assert tools.checkout_cart("c", "")["error_type"] == "validation"
    assert tools.checkout_cart("c", "  ")["error_type"] == "validation"
    assert product(api, MOUSE)["stock"] == 25  # nothing happened
    assert tools.checkout_cart("empty_customer", "Cairo")["error_type"] == "empty_cart"


# 9
def test_track_order(api):
    tools.add_item_to_cart("c", KEYBOARD)
    order_id = tools.checkout_cart("c", "Giza")["order"]["id"]
    r = tools.track_order(order_id, customer_name="c")
    assert r["success"] and r["order"]["status"] == "pending" and r["order"]["shipping_address"] == "Giza"
    assert tools.track_order(order_id, customer_name="intruder")["error_type"] == "forbidden"


def test_track_invalid_order(api):
    assert tools.track_order(424242)["error_type"] == "not_found"
    assert tools.track_order(0)["error_type"] == "validation"


# 10
def test_cancel_order_restores_inventory(api):
    tools.add_item_to_cart("c", KEYBOARD, 2)
    order_id = tools.checkout_cart("c", "Giza")["order"]["id"]
    assert product(api, KEYBOARD)["stock"] == 10
    r = tools.cancel_order(order_id, customer_name="c")
    assert r["success"] and r["order"]["status"] == "cancelled"
    assert product(api, KEYBOARD)["stock"] == 12
    second = tools.cancel_order(order_id, customer_name="c")
    assert not second["success"] and "already cancelled" in second["error"]
    assert product(api, KEYBOARD)["stock"] == 12


def test_cancel_order_of_another_customer_forbidden(api):
    tools.add_item_to_cart("owner", KEYBOARD)
    order_id = tools.checkout_cart("owner", "Giza")["order"]["id"]
    assert tools.cancel_order(order_id, customer_name="intruder")["error_type"] == "forbidden"
    assert tools.track_order(order_id)["order"]["status"] == "pending"


def test_backend_down_is_reported_not_hidden(api):
    tools.configure(base_url="http://127.0.0.1:9")  # nothing listens there
    try:
        for result in (tools.list_categories(), tools.search_products("mouse"),
                       tools.get_customer_cart("c"), tools.checkout_cart("c", "Cairo")):
            assert result == {"success": False, "error": result["error"], "error_type": "backend_unavailable"}
    finally:
        tools.configure(base_url=api)


@pytest.mark.parametrize("fn,args", [
    (tools.get_product_details, (True,)),
    (tools.track_order, ("1; DROP TABLE orders",)),
    (tools.cancel_order, (None,)),
])
def test_invalid_ids_never_reach_backend(api, fn, args):
    assert fn(*args)["error_type"] == "validation"


def test_phone_numbers_are_masked_in_logs(api, caplog):
    import logging

    caplog.set_level(logging.INFO, logger="tools")
    tools.get_customer_cart("201001234567")
    assert "201001234567" not in caplog.text and "201***567" in caplog.text
    assert tools._mask_path("/products/12") == "/products/12"  # ids untouched
