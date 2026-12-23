# 一時的な診断（main には入れない）。番号・残り回数・理由の分類だけを出し、URL・ID・本文は出さない
import json, os, urllib.error, urllib.request
gid = os.environ["PAPERTRADE_DASH_GIST_ID"].strip().lstrip(chr(0xFEFF))
tok = os.environ.get("GITHUB_TOKEN", "").strip()
owner = os.environ["GITHUB_REPOSITORY_OWNER"]
F = "papertrade_dashboard.json"
def go(name, url, token=""):
    h = {"User-Agent": "pc-silence-watch"}
    if token:
        h["Authorization"] = "Bearer " + token
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=30) as r:
            d = json.loads(r.read().decode("utf-8")); code = r.status; hd = r.headers
            why = "generated_at " + ("ari" if "generated_at" in d else "nashi")
    except urllib.error.HTTPError as e:
        b = e.read().decode("utf-8", "replace").lower(); code = e.code; hd = e.headers
        why = "rate-limit" if "rate limit" in b else "integration" if "not accessible by integration" in b else "other"
    except Exception as e:
        print("DIAG", name, type(e).__name__); return
    print("DIAG", name, code, why, "limit", hd.get("x-ratelimit-limit"), "remaining", hd.get("x-ratelimit-remaining"))
for i in range(2):
    go("api-anon", f"https://api.github.com/gists/{gid}")
    go("api-token", f"https://api.github.com/gists/{gid}", tok)
    go("raw-anon", f"https://gist.githubusercontent.com/{owner}/{gid}/raw/{F}")
