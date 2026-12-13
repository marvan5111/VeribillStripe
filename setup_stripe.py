import re
import stripe
from app.config import STRIPE_SECRET_KEY

stripe.api_key = STRIPE_SECRET_KEY

PRODUCT_NAME = "veribill_fix_service"

# event_name -> display name
METERS = {
    "veribill_verified_fix": "VeriBill verified fix",
    "veribill_failed_attempt": "VeriBill failed attempt",
}

# event_name -> (price lookup key, amount in cents, .env variable)
PRICES = {
    "veribill_verified_fix": ("veribill_verified_fix_v2", 10000, "PRICE_VERIFIED_FIX"),
    "veribill_failed_attempt": ("veribill_failed_attempt_v2", 100, "PRICE_FAILED_ATTEMPT"),
}


def get_or_create_meter(event_name, display_name):
    for m in stripe.billing.Meter.list(limit=100).auto_paging_iter():
        if m.event_name == event_name and m.status == "active":
            print(f"meter exists:   {event_name} -> {m.id}")
            return m
    m = stripe.billing.Meter.create(
        display_name=display_name,
        event_name=event_name,
        default_aggregation={"formula": "sum"},
        customer_mapping={"event_payload_key": "stripe_customer_id", "type": "by_id"},
        value_settings={"event_payload_key": "value"},
    )
    print(f"meter created:  {event_name} -> {m.id}")
    return m


def get_or_create_product():
    for p in stripe.Product.list(limit=100, active=True).auto_paging_iter():
        if p.name == PRODUCT_NAME:
            print(f"product exists: {p.id}")
            return p
    p = stripe.Product.create(name=PRODUCT_NAME)
    print(f"product created: {p.id}")
    return p


def get_or_create_price(product, meter, lookup_key, cents):
    found = stripe.Price.list(lookup_keys=[lookup_key], active=True)
    if found.data:
        print(f"price exists:   {lookup_key} -> {found.data[0].id}")
        return found.data[0]
    price = stripe.Price.create(
        product=product.id,
        currency="usd",
        unit_amount=cents,
        lookup_key=lookup_key,
        nickname=lookup_key,
        recurring={"interval": "month", "usage_type": "metered", "meter": meter.id},
    )
    print(f"price created:  {lookup_key} -> {price.id}")
    return price


def update_env(name, value):
    text = open(".env").read()
    if re.search(rf"^{name}=.*$", text, flags=re.M):
        text = re.sub(rf"^{name}=.*$", lambda m: f"{name}={value}", text, flags=re.M)
    else:
        text += f"\n{name}={value}\n"
    open(".env", "w").write(text)


if __name__ == "__main__":
    product = get_or_create_product()
    for event_name, display_name in METERS.items():
        meter = get_or_create_meter(event_name, display_name)
        lookup_key, cents, env_name = PRICES[event_name]
        price = get_or_create_price(product, meter, lookup_key, cents)
        update_env(env_name, price.id)
    print("\nDone. Price IDs saved to .env")
