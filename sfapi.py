"""Minimal Salesforce REST client. Never prints or logs token values."""
import json, os, threading
import requests

import hashlib
BASE = os.path.dirname(os.path.abspath(__file__))
# Token sources, in order: the refreshed copy on the persistent disk (DATA_DIR/sf_token.json), unless the seed
# in SF_TOKEN_JSON / SF_TOKEN_FILE changed since it was written (a re-uploaded token wins).
DATA_DIR = os.environ.get("DATA_DIR", "/var/data")
TOKEN_PATH = os.path.join(DATA_DIR, "sf_token.json")

def _seed():
    raw = os.environ.get("SF_TOKEN_JSON", "").strip()
    if not raw and os.environ.get("SF_TOKEN_FILE"):
        with open(os.environ["SF_TOKEN_FILE"]) as f: raw = f.read().strip()
    if not raw: return None, None
    return json.loads(raw), hashlib.sha256(raw.encode()).hexdigest()
API = "v61.0"

class CallCounter:
    def __init__(self):
        self.lock = threading.Lock(); self.n = 0
    def inc(self):
        with self.lock: self.n += 1

_token_lock = threading.Lock()

class SF:
    def __init__(self, counter=None):
        self.counter = counter or CallCounter()
        self._load()
        self.s = requests.Session()
        a = requests.adapters.HTTPAdapter(pool_connections=4, pool_maxsize=16, max_retries=0)
        self.s.mount("https://", a)

    def _load(self):
        seed, seed_sha = _seed()
        disk = None
        try:
            with open(TOKEN_PATH) as f: disk = json.load(f)
        except (OSError, ValueError):
            pass
        if disk and (seed_sha is None or disk.get("_seed_sha") == seed_sha):
            self.tok = disk
        elif seed:
            self.tok = dict(seed); self.tok["_seed_sha"] = seed_sha
        else:
            raise RuntimeError("no Salesforce token: set SF_TOKEN_JSON or SF_TOKEN_FILE")
        self.instance = self.tok["instance_url"].rstrip("/")

    def _save(self):
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp = TOKEN_PATH + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(self.tok, f)
        os.replace(tmp, TOKEN_PATH); os.chmod(TOKEN_PATH, 0o600)

    def refresh(self, stale_access=None):
        with _token_lock:
            # another client may already have refreshed: reload from disk first
            try:
                self._load()
            except Exception:
                pass
            if stale_access is not None and self.tok.get("access_token") != stale_access:
                return
            if os.environ.get("SF_DISABLE_REFRESH"):  # local tests: never rotate the shared refresh token
                raise RuntimeError("token refresh disabled (SF_DISABLE_REFRESH)")
            r = requests.post(self.instance + "/services/oauth2/token", data={
                "grant_type": "refresh_token", "client_id": "PlatformCLI",
                "refresh_token": self.tok["refresh_token"]}, timeout=20)
            if r.status_code != 200:
                raise RuntimeError("token refresh failed: HTTP %s" % r.status_code)
            j = r.json()
            self.tok["access_token"] = j["access_token"]
            if j.get("instance_url"): self.tok["instance_url"] = j["instance_url"]
            if j.get("refresh_token"): self.tok["refresh_token"] = j["refresh_token"]
            self._save()

    def req(self, method, path, timeout=15, headers=None, count=True, **kw):
        url = path if path.startswith("http") else self.instance + path
        r = None
        for attempt in (0, 1):
            access = self.tok["access_token"]
            h = {"Authorization": "Bearer " + access, "Accept": "application/json"}
            if "json" in kw: h["Content-Type"] = "application/json"
            if headers: h.update(headers)
            if count: self.counter.inc()
            r = self.s.request(method, url, headers=h, timeout=timeout, **kw)
            if r.status_code == 401 and attempt == 0:
                self.refresh(stale_access=access); continue
            return r
        return r

    def query(self, soql, timeout=15):
        r = self.req("GET", "/services/data/%s/query" % API, params={"q": soql}, timeout=timeout)
        if r.status_code != 200:
            raise RuntimeError("SOQL HTTP %s: %s" % (r.status_code, r.text[:300]))
        j = r.json(); recs = j["records"]
        while not j.get("done", True) and j.get("nextRecordsUrl"):
            r = self.req("GET", j["nextRecordsUrl"]); j = r.json(); recs += j["records"]
        return recs

    def warm(self):
        # /services/data/ (version list) keeps the TLS connection hot and is not an API-limited call
        try: self.req("GET", "/services/data/", timeout=5, count=False)
        except Exception: pass

    def patch_owner(self, acct_id, owner_id, unmodified_since=None, timeout=10):
        h = {"If-Unmodified-Since": unmodified_since} if unmodified_since else None
        return self.req("PATCH", "/services/data/%s/sobjects/Account/%s" % (API, acct_id),
                        json={"OwnerId": owner_id}, headers=h, timeout=timeout)
