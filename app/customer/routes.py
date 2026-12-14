"""Customer-facing pages (no login): the menu, the location check, the PIN and orders."""
from math import ceil

from flask import (
    Blueprint, abort, current_app, jsonify, make_response, render_template, request,
)

from ..extensions import db, limiter
from ..services import (
    grant_service, order_service, pin_guard, pin_service, public_menu_service,
    realtime, table_service,
)
from ..services.grant_service import NEEDS_LOCATION, NEEDS_PIN, VERIFIED, Grant
from ..services.location_service import evaluate_access, log_access

bp = Blueprint("customer", __name__)

NOT_AVAILABLE = "This table is not available right now. Please ask a member of staff for help."


def _json(ok, state, message, status=200, **extra):
    response = jsonify(ok=ok, state=state, message=message, **extra)
    response.status_code = status
    return response


def _check_required():
    """Is the Wi-Fi / GPS / PIN check switched on? (REQUIRE_LOCATION_CHECK)"""
    return bool(current_app.config.get("REQUIRE_LOCATION_CHECK"))


def _usable_table(token):
    """(table, restaurant) for a valid, active table, otherwise None."""
    found = table_service.find_by_qr_token(token)
    if found is None:
        return None
    table, restaurant = found
    if not table.is_active or restaurant.settings is None:
        return None
    return table, restaurant


def _body():
    payload = request.get_json(silent=True)
    return payload if isinstance(payload, dict) else {}


def _device_or_ip():
    """Rate-limit key: one phone, or the IP address if the phone has no cookie yet."""
    return grant_service.peek_device_id() or request.remote_addr or "unknown"


@bp.get("/t/<token>")
@limiter.limit("60 per minute")
def table_landing(token):
    found = table_service.find_by_qr_token(token)
    if found is None:
        abort(404)   # unknown or regenerated token -> friendly customer page
    table, restaurant = found

    if not table.is_active:
        return render_template(
            "customer/message.html",
            restaurant=restaurant,
            title=f"Table {table.table_number}",
            message=NOT_AVAILABLE,
        )

    settings = restaurant.settings
    groups = public_menu_service.public_menu(restaurant.id)
    currency = settings.currency_code if settings else "NPR"
    menu_data = public_menu_service.js_payload(
        groups, cart_key=f"cart:{restaurant.id}:{table.id}", currency=currency
    )

    require_check = _check_required()
    grant = grant_service.request_grant(restaurant.id)
    if not require_check:
        access_state = VERIFIED
    elif settings is None:
        access_state = NEEDS_LOCATION
    else:
        access_state = grant_service.access_state(grant, settings)

    response = make_response(render_template(
        "customer/menu.html",
        restaurant=restaurant,
        table=table,
        groups=groups,
        currency=currency,
        menu_data=menu_data,
        access_state=access_state,
        require_check=require_check,
    ))

    if not require_check and grant is None:
        # No check: just give this phone an anonymous device id. It keeps order
        # retries duplicate-safe and lets the rate limit tell phones apart.
        grant_service.set_grant_cookie(response, Grant(
            restaurant_id=restaurant.id, method="open",
            device_id=grant_service.new_device_id(),
            issued_at=grant_service.now_ts(), pin_period=None))
    return response


@bp.post("/t/<token>/access")
@limiter.limit("20 per minute")
def verify_access(token):
    """Wi-Fi OR GPS check. The browser may send coordinates; the IP is read by the server."""
    found = _usable_table(token)
    if found is None:
        return _json(False, NEEDS_LOCATION, NOT_AVAILABLE, 404, code="not_available")
    table, restaurant = found
    settings = restaurant.settings

    payload = _body()
    latitude = payload.get("latitude")
    longitude = payload.get("longitude")
    accuracy = payload.get("accuracy")
    coords_sent = latitude is not None or longitude is not None

    ip = request.remote_addr          # what the SERVER sees, never a value from the browser
    decision = evaluate_access(settings, ip, latitude, longitude, accuracy)

    # The silent Wi-Fi probe on page load is only logged when it succeeds.
    if decision.allowed or coords_sent:
        log_access(restaurant.id, table.id, ip, decision)
        db.session.commit()

    if not decision.allowed:
        return _json(False, NEEDS_LOCATION, decision.message, code=decision.code)

    old = grant_service.request_grant(restaurant.id)
    grant = Grant(
        restaurant_id=restaurant.id,
        method=decision.method,
        device_id=old.device_id if old else grant_service.new_device_id(),
        issued_at=grant_service.now_ts(),
        pin_period=old.pin_period if old else None,   # a PIN already accepted is remembered
    )
    state = grant_service.access_state(grant, settings)
    message = ("Location verified. You can order now." if state == VERIFIED
               else "Location verified. Enter today's PIN to continue.")
    response = _json(True, state, message, code="ok", method=decision.method)
    grant_service.set_grant_cookie(response, grant)
    return response


@bp.post("/t/<token>/pin")
@limiter.limit("20 per minute")
def verify_pin(token):
    found = _usable_table(token)
    if found is None:
        return _json(False, NEEDS_LOCATION, NOT_AVAILABLE, 404, code="not_available")
    table, restaurant = found
    settings = restaurant.settings

    grant = grant_service.request_grant(restaurant.id)
    if not grant_service.location_valid(grant, settings):
        return _json(False, NEEDS_LOCATION,
                     "Please verify your location first.", code="no_location")
    if grant_service.pin_satisfied(grant, settings):
        return _json(True, VERIFIED, "No PIN is needed right now.", code="ok",
                     method=grant.method)

    ip = request.remote_addr
    wait = pin_guard.lockout_seconds(restaurant.id, ip, grant.device_id)
    if wait:
        minutes = ceil(wait / 60)
        response = _json(
            False, NEEDS_PIN,
            f"Too many wrong PIN attempts. Please try again in {minutes} "
            f"minute{'s' if minutes != 1 else ''}, or ask a member of staff.",
            429, code="pin_locked", retry_after=wait)
        response.headers["Retry-After"] = str(wait)
        return response    # attempts during a lock are NOT logged, so the lock cannot grow

    submitted = _body().get("pin")
    if not isinstance(submitted, str):
        submitted = ""

    if pin_service.verify_pin(settings, restaurant.id, submitted):
        pin_guard.record_success(restaurant.id, table.id, ip)
        db.session.commit()
        accepted = Grant(grant.restaurant_id, grant.method, grant.device_id,
                         grant.issued_at, pin_service.pin_period(settings))
        response = _json(True, VERIFIED, "PIN accepted. You can order now.",
                         code="ok", method=grant.method)
        grant_service.set_grant_cookie(response, accepted)
        return response

    pin_guard.record_failure(restaurant.id, table.id, ip, grant.device_id)
    db.session.commit()
    return _json(False, NEEDS_PIN,
                 "That PIN is not correct. Check the PIN shown inside the cafe and try again.",
                 code="pin_wrong")


@bp.post("/t/<token>/orders")
@limiter.limit("10 per minute", key_func=_device_or_ip)
@limiter.limit("60 per minute")
def place_order(token):
    """Place an order. The table comes from the QR token, never from the request body."""
    found = _usable_table(token)
    if found is None:
        return _json(False, NEEDS_LOCATION, NOT_AVAILABLE, 404, code="not_available")
    table, restaurant = found
    settings = restaurant.settings

    grant = grant_service.request_grant(restaurant.id)
    if _check_required():
        # The server re-checks verification on EVERY order (the cookie is signed and expires).
        state = grant_service.access_state(grant, settings)
        if state != VERIFIED:
            message = ("Please verify your location first." if state == NEEDS_LOCATION
                       else "Please enter today's PIN first.")
            return _json(False, state, message, 403, code="not_verified")
    else:
        # No location check, but the "ordering switched off" setting still applies.
        if not settings.ordering_enabled:
            return _json(False, NEEDS_LOCATION,
                         "Ordering is switched off right now. Please ask a member of staff.",
                         403, code="ordering_disabled")
        if grant is None:
            return _json(False, VERIFIED,
                         "Please allow cookies for this site, reload the page and try again.",
                         400, code="no_device")

    payload = _body()
    try:
        order, replayed = order_service.place_order(
            restaurant.id, table.id, grant.method, grant.device_id,
            payload.get("items"), payload.get("idempotency_key"),
        )
    except order_service.OrderError as error:
        return _json(False, VERIFIED, error.message, error.status,
                     code=error.code, **error.extra)

    if not replayed:
        realtime.notify(restaurant.id, "new_order")   # wakes the counter screens

    return _json(
        True, VERIFIED,
        "Order received. We are on it!" if not replayed else "This order was already received.",
        200 if replayed else 201,
        code="ok", replayed=replayed, order=order, table=table.table_number,
    )