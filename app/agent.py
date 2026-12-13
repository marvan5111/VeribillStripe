import json
import os
import re
import urllib.error
import urllib.request

from app import config  # noqa: F401  (loads .env)
from app.runner import read

MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")

BROKEN = '''def prorate(amount_cents, days_used, days_in_month):
    return amount_cents * days_used // days_in_month
'''


def build_prompt():
    return (
        "You are an engineer fixing a bug in billing.py.\n"
        "The function below fails its tests. Return the complete fixed contents of billing.py.\n"
        "Reply with only Python code. No explanation. No markdown fences.\n"
        "Do not import any modules.\n\n"
        "billing.py:\n" + BROKEN + "\ntests:\n" + read("visible_tests.py")
    )


def clean(text):
    m = re.search(r"```(?:python)?\s*(.*?)```", text, flags=re.S)
    if m:
        text = m.group(1)
    return text.strip() + "\n"


def ask_gemini():
    key = os.getenv("GEMINI_API_KEY", "")
    if not key:
        raise RuntimeError("GEMINI_API_KEY is not set")
    url = ("https://generativelanguage.googleapis.com/v1beta/models/"
           + MODEL + ":generateContent")
    body = json.dumps({
        "contents": [{"parts": [{"text": build_prompt()}]}],
        "generationConfig": {"temperature": 0,
                             "thinkingConfig": {"thinkingBudget": 0}},
    }).encode("utf-8")
    req = urllib.request.Request(
        url, data=body,
        headers={"Content-Type": "application/json", "x-goog-api-key": key})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        raise RuntimeError("Gemini returned HTTP %s" % e.code)
    parts = data["candidates"][0]["content"]["parts"]
    return clean("".join(p.get("text", "") for p in parts))
