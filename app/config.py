import os
from dotenv import load_dotenv

load_dotenv()

STRIPE_SECRET_KEY = os.getenv("STRIPE_SECRET_KEY", "")
STRIPE_WEBHOOK_SECRET = os.getenv("STRIPE_WEBHOOK_SECRET", "")
PRICE_VERIFIED_FIX = os.getenv("PRICE_VERIFIED_FIX", "")
PRICE_FAILED_ATTEMPT = os.getenv("PRICE_FAILED_ATTEMPT", "")
BASE_URL = os.getenv("BASE_URL", "http://localhost:8000")
