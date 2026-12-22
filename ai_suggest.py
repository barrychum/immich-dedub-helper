#!/usr/bin/env python3
"""Ask a local Ollama model which photos to keep in each Immich duplicate group -> ai_results.json
Needs IMMICH_URL, IMMICH_API_KEY (IMMICH_CA_FILE, OLLAMA_URL, AI_MODEL optional).
Usage: python3 ai_suggest.py [number_of_groups]
"""
import base64, json, os, re, ssl, sys, urllib.request

#CRITERIA = """Keep the single best photo: sharpest, well exposed, eyes open, faces not cut off.
#If equal, prefer higher resolution and the copy with the most metadata.
#Keep more than one only if they are clearly different moments."""
CRITERIA = """
You are given a group of duplicate or near-duplicate photos. Select the single best photo to keep and mark the rest as duplicates to archive or delete.

Rank candidates strictly in this priority order (use the next rule only when tied):
1. Earliest true capture date: Prefer EXIF DateTimeOriginal or CreateDate over file-system modified/created dates. Ignore obviously invalid dates (e.g., 1970-01-01, future dates, or missing timestamps) when comparing against valid ones.
2. Largest dimension: Compare total pixel area (width × height), breaking ties by longest edge. Do not reward upscaled files if a lower-resolution original has cleaner detail or intact EXIF.
3. Most EXIF attributes: Count populated, non-empty metadata tags (excluding purely generated thumbnail/cache tags if comparing camera originals).
4. Shortest path depth: Count directory levels from the root (e.g., /Photos/2024/a.jpg = 3 levels, shallower wins).
"""

# Read KEY=value lines from .env next to this script; variables already set take priority.
ENV_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
if os.path.exists(ENV_FILE):
    with open(ENV_FILE, encoding="utf-8-sig") as f:
        for line in f:
            name, sep, value = line.strip().removeprefix("export ").partition("=")
            if sep and not name.startswith("#"):
                os.environ.setdefault(name.strip(), os.path.expanduser(value.strip().strip("\"'")))

MODEL = os.environ.get("AI_MODEL", "gemma4:12b")
URL = os.environ["IMMICH_URL"].rstrip("/")
BASE = (URL[:-4] if URL.endswith("/api") else URL) + "/api"
AI_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434").rstrip("/") + "/api/chat"
OUT = "ai_results.json"
TLS = ssl.create_default_context()
if os.environ.get("IMMICH_CA_FILE"):
    TLS.load_verify_locations(os.environ["IMMICH_CA_FILE"])

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None
OPENER = urllib.request.build_opener(NoRedirect, urllib.request.HTTPSHandler(context=TLS))

def fetch(url, headers, body=None):
    req = urllib.request.Request(url, data=body, headers={"User-Agent": "immich-dupes/1.1", **headers})
    with OPENER.open(req, timeout=300) as r:
        return r.read()

def immich(path):
    return fetch(BASE + path, {"x-api-key": os.environ["IMMICH_API_KEY"]})

def ask(assets):
    notes, images = [], []
    for n, a in enumerate(assets, 1):
        x = a.get("exifInfo") or {}
        info = {k: x.get(k) for k in ("exifImageWidth", "exifImageHeight", "fileSizeInByte",
                                      "dateTimeOriginal", "model", "latitude")}
        notes.append(f"Photo {n} (image {n}): {json.dumps(info)}")
        images.append(base64.b64encode(immich(f"/assets/{a['id']}/thumbnail?size=preview")).decode())
    prompt = ("\n".join(notes) + "\n\n" + CRITERIA +
              '\nReply with JSON only: {"keep": [photo numbers], "reason": "one short sentence"}')
    schema = {"type": "object", "required": ["keep", "reason"], "properties": {
        "keep": {"type": "array", "items": {"type": "integer"}}, "reason": {"type": "string"}}}
    body = {"model": MODEL, "stream": False, "think": False, "format": schema,
            "options": {"num_ctx": 16384, "temperature": 0},
            "messages": [{"role": "user", "content": prompt, "images": images}]}
    reply = json.loads(fetch(AI_URL, {"content-type": "application/json"}, json.dumps(body).encode()))
    text = reply["message"]["content"]
    answer = json.loads(re.search(r"\{.*\}", text, re.S).group())
    nums = answer["keep"]
    if not nums or not all(isinstance(n, int) and 1 <= n <= len(assets) for n in nums):
        raise ValueError(f"bad answer: {text}")
    return [assets[n - 1]["id"] for n in nums], str(answer.get("reason", ""))

results = json.load(open(OUT)) if os.path.exists(OUT) else {}
limit = int(sys.argv[1]) if len(sys.argv) > 1 else None
todo = []
for g in json.loads(immich("/duplicates")):
    ids = sorted(a["id"] for a in g["assets"])
    if results.get(g["duplicateId"], {}).get("assets") != ids and len(ids) <= 20:
        todo.append((g, ids))

for i, (g, ids) in enumerate(todo[:limit], 1):
    try:
        keep, reason = ask(g["assets"])
    except Exception as e:
        print(f"{i}: skipped ({e})")
        continue
    results[g["duplicateId"]] = {"assets": ids, "keep": keep, "reason": reason}
    with open(OUT + ".tmp", "w") as f:
        json.dump(results, f, indent=1)
    os.replace(OUT + ".tmp", OUT)
    print(f"{i}/{len(todo[:limit])}: keep {len(keep)} of {len(ids)} - {reason}")
