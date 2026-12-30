import json
import os
import urllib.parse
import urllib.request

from dotenv import load_dotenv

load_dotenv(".env")
token = os.getenv("BOT_TOKEN", "").strip()


def api(method: str, params: dict | None = None) -> dict:
    url = f"https://api.telegram.org/bot{token}/{method}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url)
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())


me = api("getMe")
print("=== getMe ===")
print(json.dumps(me, ensure_ascii=False, indent=2))

updates = api(
    "getUpdates",
    {
        "limit": 100,
        "allowed_updates": json.dumps(
            [
                "message",
                "business_connection",
                "business_message",
                "edited_business_message",
                "deleted_business_messages",
            ]
        ),
    },
)
print("\n=== getUpdates ===")
result = updates.get("result", [])
print(f"count={len(result)}")
for u in result:
    kind = [k for k in u.keys() if k != "update_id"]
    print(f"update_id={u['update_id']} keys={kind}")
    print(json.dumps(u, ensure_ascii=False)[:1500])

print("\n=== .env ===")
print("BOT_TOKEN set:", bool(token))
print("OWNER_ID:", os.getenv("OWNER_ID", "").strip() or "(NOT SET)")
