"""Backend data-correctness tests (real FastAPI + SQLite over HTTP)."""

from __future__ import annotations

import sqlite3
import threading

import requests

from conftest import CABLE, KEYBOARD, MONITOR, MOUSE, SPEAKER, product


def _add(api, customer, pid, qty=1):
    return requests.post(f"{api}/cart/items", json={"customer_name": customer, "product_id": pid, "quantity": qty})


def _checkout(api, customer, address="Maadi, Cairo"):
    return requests.post(f"{api}/orders/checkout", json={"customer_name": customer, "shipping_address": address})


def test_seeded_catalog_is_real(api):
    products = requests.get(f"{api}/products").json()
    assert len(products) == 7
    kb = product(api, KEYBOARD)
    assert (kb["name"], kb["price"], kb["stock"]) == ("Mechanical Keyboard", 89.99, 12)


def test_checkout_creates_order_decrements_stock_and_clears_cart(api):
    assert _add(api, "alice", KEYBOARD).status_code == 201
    assert _add(api, "alice", MOUSE, 2).status_code == 201
    r = _checkout(api, "alice", "Cairo - Maadi")
    assert r.status_code == 201, r.text
    order = r.json()
    assert order["total_price"] == round(89.99 + 2 * 49.99, 2)
    assert order["shipping_address"] == "Cairo - Maadi"
    assert order["status"] == "pending"
    assert order["created_at"]
    assert product(api, KEYBOARD)["stock"] == 11
    assert product(api, MOUSE)["stock"] == 23
    assert requests.get(f"{api}/cart/alice").json()["items"] == []
    # persisted: re-read the order
    assert requests.get(f"{api}/orders/{order['id']}").json()["total_price"] == order["total_price"]


def test_empty_cart_cannot_checkout(api):
    r = _checkout(api, "nobody")
    assert r.status_code == 400
    assert "empty" in r.json()["detail"].lower()
    assert requests.get(f"{api}/orders").json() == []


def test_negative_and_zero_quantities_rejected(api):
    assert _add(api, "bob", MOUSE, -3).status_code == 400
    assert _add(api, "bob", MOUSE, 0).status_code == 400
    assert requests.get(f"{api}/cart/bob").json()["items"] == []


def test_out_of_stock_product_cannot_be_added(api):
    r = _add(api, "bob", SPEAKER)
    assert r.status_code == 400 and "stock" in r.json()["detail"].lower()


def test_failed_checkout_leaves_inventory_and_cart_untouched(api):
    # Both customers put the last 4 monitors in their carts; the cart does not reserve stock.
    assert _add(api, "c1", CABLE, 5).status_code == 201
    assert _add(api, "c1", MONITOR, 4).status_code == 201
    assert _add(api, "c2", MONITOR, 4).status_code == 201
    assert _checkout(api, "c2").status_code == 201  # c2 buys all monitors
    cable_before = product(api, CABLE)["stock"]

    r = _checkout(api, "c1")  # cable line would succeed, monitor line must fail
    assert r.status_code == 400 and "Gaming Monitor" in r.json()["detail"]
    # The successful cable deduction inside the failed transaction was rolled back.
    assert product(api, CABLE)["stock"] == cable_before == 50
    assert product(api, MONITOR)["stock"] == 0
    assert len(requests.get(f"{api}/cart/c1").json()["items"]) == 2
    assert len(requests.get(f"{api}/orders").json()) == 1


def test_cancel_restores_stock_exactly_once(api):
    _add(api, "dina", KEYBOARD, 3)
    order_id = _checkout(api, "dina").json()["id"]
    assert product(api, KEYBOARD)["stock"] == 9

    r = requests.put(f"{api}/orders/{order_id}/cancel")
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    assert product(api, KEYBOARD)["stock"] == 12

    again = requests.put(f"{api}/orders/{order_id}/cancel")
    assert again.status_code == 400
    assert product(api, KEYBOARD)["stock"] == 12  # not restored twice


def test_concurrent_cancels_restore_once(api):
    _add(api, "eve", KEYBOARD, 2)
    order_id = _checkout(api, "eve").json()["id"]
    results = []

    def cancel():
        results.append(requests.put(f"{api}/orders/{order_id}/cancel").status_code)

    threads = [threading.Thread(target=cancel) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count(200) == 1
    assert product(api, KEYBOARD)["stock"] == 12


def test_cancelled_order_cannot_be_reactivated(api):
    _add(api, "fay", MOUSE)
    order_id = _checkout(api, "fay").json()["id"]
    requests.put(f"{api}/orders/{order_id}/cancel")
    r = requests.patch(f"{api}/orders/{order_id}/status", json={"status": "pending"})
    assert r.status_code == 400
    assert product(api, MOUSE)["stock"] == 25


def test_shipped_order_cannot_be_cancelled(api):
    _add(api, "gus", MOUSE)
    order_id = _checkout(api, "gus").json()["id"]
    assert requests.patch(f"{api}/orders/{order_id}/status", json={"status": "shipped"}).status_code == 200
    r = requests.put(f"{api}/orders/{order_id}/cancel")
    assert r.status_code == 400 and "shipped" in r.json()["detail"]
    assert product(api, MOUSE)["stock"] == 24


def test_concurrent_checkouts_never_oversell(api):
    customers = [f"buyer{i}" for i in range(8)]
    for c in customers:  # 8 carts x 1 monitor, only 4 in stock
        assert _add(api, c, MONITOR).status_code == 201
    codes: list[int] = []
    barrier = threading.Barrier(len(customers))

    def buy(c):
        barrier.wait()
        codes.append(_checkout(api, c).status_code)

    threads = [threading.Thread(target=buy, args=(c,)) for c in customers]
    [t.start() for t in threads]
    [t.join() for t in threads]
    sold = codes.count(201)
    assert sold == 4, codes
    assert product(api, MONITOR)["stock"] == 0
    orders = requests.get(f"{api}/orders").json()
    assert sum(i["quantity"] for o in orders for i in o["items"]) == 4


def test_ownership_checks(api):
    _add(api, "owner", KEYBOARD)
    item_id = requests.get(f"{api}/cart/owner").json()["items"][0]["id"]
    assert requests.delete(f"{api}/cart/items/{item_id}", params={"customer_name": "intruder"}).status_code == 403
    assert len(requests.get(f"{api}/cart/owner").json()["items"]) == 1

    order_id = _checkout(api, "owner").json()["id"]
    assert requests.get(f"{api}/orders/{order_id}", params={"customer_name": "intruder"}).status_code == 403
    assert requests.put(f"{api}/orders/{order_id}/cancel", params={"customer_name": "intruder"}).status_code == 403
    assert requests.get(f"{api}/orders/{order_id}").json()["status"] == "pending"
    assert product(api, KEYBOARD)["stock"] == 11


def test_unknown_ids_return_404(api):
    assert requests.get(f"{api}/products/999").status_code == 404
    assert requests.get(f"{api}/orders/999").status_code == 404
    assert requests.put(f"{api}/orders/999/cancel").status_code == 404
    assert requests.delete(f"{api}/cart/items/999").status_code == 404


def test_trailing_slash_paths_from_spec_still_work(api):
    # The PDF lists paths with a trailing slash; FastAPI redirects them to the real routes.
    assert requests.get(f"{api}/categories/").status_code == 200
    assert requests.get(f"{api}/products/1/").json()["id"] == 1


def test_ensure_schema_migrates_original_database(tmp_path):
    """A DB created by the ORIGINAL starter code (no shipping_address column) is upgraded."""
    import importlib
    import os

    old_db = tmp_path / "old.db"
    con = sqlite3.connect(old_db)
    con.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, customer_name VARCHAR NOT NULL, "
                "customer_phone VARCHAR, total_price FLOAT NOT NULL, status VARCHAR NOT NULL)")
    con.commit()
    con.close()

    from sqlalchemy import create_engine, inspect

    import database

    original_engine = database.engine
    try:
        database.engine = create_engine(f"sqlite:///{old_db}")
        database.ensure_schema()
        cols = {c["name"] for c in inspect(database.engine).get_columns("orders")}
        assert {"shipping_address", "created_at"} <= cols
    finally:
        database.engine.dispose()
        database.engine = original_engine
    assert os.path.exists(old_db)
    importlib.invalidate_caches()
