#!/usr/bin/env python3
"""Always-on Salesforce pool auto-claimer for Caitlin Willard (Rillet).

Claims only top-tier fit accounts out of John Higgins's pool:
  * allowlisted accounts: exact-second burst at Pool_Cooldown_Until__c, or instantly if green
  * new-finance-feed matches: top priority, same handling
  * non-allowlisted new green arrivals: strong ICP + strong signal + score >= threshold
  * fit-only: a really good fit (fitgate.really_good_fit) that newly arrived in the pool after the fit-only
    path went live (FIT_SINCE on the disk) and within fit_only_arrival_window_days; claimed at cooldown end
  * duplicates of an account another rep owns (same domain or exact name) are never auto-claimed
The only write it ever performs is PATCH Account.OwnerId (John Higgins -> Caitlin), guarded by
If-Unmodified-Since so it can never take an account someone else just claimed.
"""
import argparse, csv, datetime as dt, email.utils, json, os, re, sys, threading, time, traceback
from zoneinfo import ZoneInfo

BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)
from sfapi import SF, API, CallCounter
import fitgate

PT = ZoneInfo("America/Los_Angeles"); UTC = dt.timezone.utc
JH = "005Uu00000AaIzxIAF"; CAITLIN = "005jo000000SQ7dAAG"; KRISTEN = "005Uu00000EJWNVIA5"
P = lambda *a: os.path.join(BASE, *a)
# Render: all mutable files live on the persistent disk at DATA_DIR; code + config stay read-only in BASE.
DATA_DIR = os.environ.get("DATA_DIR", "/var/data")
os.makedirs(DATA_DIR, exist_ok=True)
D = lambda *a: os.path.join(DATA_DIR, *a)
CLAIMS, SKIPS, STATUS, STATE, STOP, LOG = D("claims.jsonl"), D("skipped.jsonl"), D("status.json"), D("state.json"), D("STOP"), D("claimer.log")
ALLOW, FEED, CONFIG = D("allowlist.csv"), D("new-finance-feed.csv"), P("config.json")
FIT_SINCE = D("fit_path_since.json")   # when the fit-only path first went live; kept across redeploys
STATUS_WEBHOOK_URL = os.environ.get("STATUS_WEBHOOK_URL", "").strip()
SNAPSHOT_EVERY_S = int(os.environ.get("SNAPSHOT_EVERY_S", "300"))
LOG_MAX_BYTES = 20 * 1024 * 1024; JSONL_MAX_BYTES = 50 * 1024 * 1024

FEED_HEADER = ["account_id", "company", "domain", "person", "title", "start_date", "source_url"]

def merge_feed(repo_path, data_path):
    """Union the repo feed into the disk feed by account_id (rows without an id dedupe on the whole row).
    Disk rows are kept as-is, except that a repo row marked "double points" upgrades a disk row for the same
    account that is not; repo rows not yet on disk are appended. Returns the number of rows added or upgraded."""
    def rows(path):
        if not os.path.exists(path): return [], None
        with open(path, newline="") as f:
            rd = csv.DictReader(f); return list(rd), rd.fieldnames
    disk, dh = rows(data_path); repo, rh = rows(repo_path)
    header = list(dh or rh or FEED_HEADER)
    for h in (rh or []):
        if h and h not in header: header.append(h)
    key = lambda r: ("id", (r.get("account_id") or "").strip()[:15]) if (r.get("account_id") or "").strip()         else ("row", tuple(sorted((k, (v or "").strip()) for k, v in r.items() if k)))
    seen = {key(r) for r in disk}; add = []; upgraded = 0
    pos = {key(r): n for n, r in enumerate(disk) if key(r)[0] == "id"}
    dbl = lambda r: "double points" in (r.get("title") or "").lower()
    for r in repo:
        k = key(r)
        if k in pos and dbl(r) and not dbl(disk[pos[k]]):
            disk[pos[k]] = r; upgraded += 1; continue
        if k in seen or not any((v or "").strip() for v in r.values() if isinstance(v, str)): continue
        seen.add(k); add.append(r)
    if add or upgraded or not os.path.exists(data_path) or header != list(dh or []):
        tmp = data_path + ".tmp"
        with open(tmp, "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=header, extrasaction="ignore"); w.writeheader()
            for r in disk + add: w.writerow({k: r.get(k, "") for k in header})
        os.replace(tmp, data_path)
    return len(add) + upgraded

def _seed_data_dir():
    """Every start: seed the allowlist on an empty disk, and merge the repo feed into the disk feed.
    (allowlist_overrides.csv needs no merge: build_allowlist reads it straight from the repo.)"""
    import shutil
    if not os.path.exists(D("allowlist.csv")) and os.path.exists(P("allowlist.csv")):
        shutil.copyfile(P("allowlist.csv"), D("allowlist.csv"))
    try:
        n = merge_feed(P("new-finance-feed.csv"), D("new-finance-feed.csv"))
        print("feed merge: %d new row(s) from repo" % n, flush=True)
    except Exception as e:
        print("feed merge error: %s" % e, flush=True)
_seed_data_dir()

def _rotate(path, limit):
    try:
        if os.path.getsize(path) > limit: os.replace(path, path + ".1")
    except OSError:
        pass

DEFAULT_CONFIG = {
    "daily_claim_cap": 40,
    "score_threshold": 85,            # top tier only (rubric tier 5 = 85+)
    "feed_min_score": 0,              # feed matches need strong ICP fit; raise to also require a score
    "require_strong_signal_for_non_allowlisted": True,
    "poll_interval_s": 2.0,
    "hot_poll_interval_s": 1.0,
    "hot_windows_pt": [["00:55", "02:15"], ["05:55", "06:15"], ["14:55", "15:15"]],
    "api_daily_budget": 60000,
    "api_reserve": 3000,
    "scheduler_refresh_s": 300,
    "burst_lead_ms": 300, "burst_interval_ms": 150, "burst_after_s": 10,
    "validation_backoff_s": 3600,
    "core_claim_start_pt": "2027-01-04T00:00:00",
    "blocked_countries_reason": "UK/Ireland accounts can only be claimed by the UK team",
    "block_uk_ie": True,
    "blocked_segments": ["Strategic", "Non Core"],
    "new_arrival_log_window_s": 900,
    "upcoming_gate_window_s": 900,
    "fit_only_enabled": True,
    "fit_only_arrival_window_days": 7,   # fit-only path: arrived after FIT_SINCE and at most this many days ago
    "fit_only_min_markers": 2,
    "recent_cooldown_catchup_s": 1800,   # scheduler also re-checks accounts whose cooldown ended this recently
    "dup_check_cache_s": 3600,
}

FIELDS = ("Id,Name,OwnerId,SystemModstamp,LastModifiedDate,Owner_Last_Updated__c,Pool_Cooldown_Until__c,Pool_Status__c,"
          "Pool_Cooldown_From__c,Pool_Return_Reason__c,Rillet_Segment__c,Type,Is_Partner__c,Public_Company__c,Qualification_Status__c,"
          "Clay_ICP_Status__c,Industry,Industry_Category__c,Clay_Industry_Category__c,Industry_Final__c,Is_Software_Tech__c,"
          "NumberOfEmployees,Clay_Employee_Count__c,BillingCountry,ShippingCountry,HQ_Country__c,Clay_HQ_Country__c,"
          "Clay_Flagged_ERP__c,Legacy_ERP__c,Tech_Stack__c,Tech_Stack_Enrichment__c,Tech_Stack_Other__c,Latest_Funding_Stage__c,"
          "Strategic_Priority__c,FinTech_Stack_Billing__c,FinTech_Stack_Credit_Card__c,FinTech_Stack_CRM__c,FinTech_Stack_Rimbursements__c,"
          "Multi_Entity__c,Website,Domain__c,CreatedDate")
# textarea fields cannot be filtered but can be selected; all fine for SELECT

def now_utc(): return dt.datetime.now(UTC)
def pt(t=None): return (t or now_utc()).astimezone(PT)
def pts(t=None): return pt(t).isoformat(timespec="milliseconds")
def parse_sf(s):
    if not s: return None
    return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%S.%f%z").astimezone(UTC)
def sf_lit(t): return t.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

_log_lock = threading.Lock()
def log(msg):
    line = "%s %s" % (pts(), msg)
    with _log_lock:
        print(line, flush=True)  # Render keeps stdout as the service log
        try:
            _rotate(LOG, LOG_MAX_BYTES)
            with open(LOG, "a") as f: f.write(line + "\n")
        except OSError:
            pass
def append_jsonl(path, obj):
    with _log_lock:
        _rotate(path, JSONL_MAX_BYTES)
        with open(path, "a") as f: f.write(json.dumps(obj, default=str) + "\n")

def _tail_jsonl(path, n):
    try:
        with open(path, "rb") as f:
            f.seek(0, 2); size = f.tell(); f.seek(max(0, size - 256 * 1024))
            lines = f.read().decode("utf-8", "replace").splitlines()[-n:]
        out = []
        for l in lines:
            try: out.append(json.loads(l))
            except Exception: pass
        return out
    except OSError:
        return []

def snapshot_loop(stop_evt):
    """Every SNAPSHOT_EVERY_S: one-line HEARTBEAT to stdout, plus an optional POST to STATUS_WEBHOOK_URL.
    Carries status.json, the last 50 claims and skipped rows newer than the previous snapshot. No tokens."""
    import requests
    last_skip_ts = ""
    while not stop_evt.wait(SNAPSHOT_EVERY_S):
        try:
            try: status = json.load(open(STATUS))
            except Exception: status = {}
            claims = _tail_jsonl(CLAIMS, 50)
            skips = [r for r in _tail_jsonl(SKIPS, 500) if r.get("ts_pt", "") > last_skip_ts][-200:]
            if skips: last_skip_ts = skips[-1].get("ts_pt", last_skip_ts)
            hb = {k: status.get(k) for k in ("heartbeat_pt", "mode", "stopped", "claims_today", "cap", "api_calls_today_by_me",
                                               "poll_p50_ms", "scheduled", "last_poll_rows")}
            hb["claims_total_recent"] = sum(1 for r in claims if r.get("result") == "claimed")
            hb["new_skips"] = len(skips)
            with _log_lock: print("%s HEARTBEAT %s" % (pts(), json.dumps(hb, default=str)), flush=True)
            if STATUS_WEBHOOK_URL:
                payload = {"source": "pool-claimer-render", "sent_pt": pts(), "status": status,
                           "recent_claims": claims, "new_skipped": skips}
                r = requests.post(STATUS_WEBHOOK_URL, json=payload, timeout=15)
                if r.status_code >= 300: log("status webhook HTTP %s" % r.status_code)
        except Exception as e:
            log("snapshot error %s: %s" % (type(e).__name__, str(e)[:200]))

def load_fit_since(path=None):
    """Time the fit-only path first went live. Written once; redeploys keep the original value."""
    path = path or FIT_SINCE
    try:
        return dt.datetime.fromisoformat(json.load(open(path))["since_utc"]).astimezone(UTC)
    except Exception:
        t = dt.datetime.now(UTC).replace(microsecond=0)
        tmp = path + ".tmp"
        with open(tmp, "w") as f: json.dump({"since_utc": t.isoformat(), "since_pt": t.astimezone(PT).isoformat()}, f)
        os.replace(tmp, path)
        return t

def norm_name(n):
    n = (n or "").lower()
    n = re.sub(r"[^a-z0-9 ]+", " ", n)
    n = re.sub(r"\b(inc|llc|ltd|limited|corp|corporation|co|company|gmbh|plc|the|hq|technologies|technology|labs|group)\b", " ", n)
    return re.sub(r"\s+", " ", n).strip()
def norm_domain(d):
    d = (d or "").strip().lower()
    d = re.sub(r"^https?://", "", d); d = d.split("/")[0]; d = re.sub(r"^www\.", "", d)
    return d

class Claimer:
    def __init__(self, dry_run):
        self.dry = dry_run
        self.counter = CallCounter()
        self.sf = SF(self.counter)          # poller / scheduler
        self.sf_burst = SF(self.counter)    # dedicated hot connection for claims
        self.lock = threading.RLock()
        self.cfg = dict(DEFAULT_CONFIG); self.cfg_mtime = None
        self.allow = {}; self.allow_mtime = None
        self.feed = []; self.feed_idx = {"id": {}, "dom": {}, "name": {}}; self.feed_mtime = None
        self.pod_segments = set(); self.pod_seg_at = 0
        self.schedule = {}       # id -> {target, rec, priority, score, kind, started}
        self.backoff = {}        # id -> unix ts until which not to retry
        self.done = set()        # claimed or lost ids (don't retry)
        self.inflight = set(); self.dry_done = set()
        self.last_seen = None; self.boundary = set()
        self.poll_lat = []; self.claim_lat = []
        self.api_day = None; self.api_base = 0
        self.claims_today = 0; self.claims_day = None
        self.last_sched_refresh = 0; self.errors = []
        self.dup_cache = {}      # id -> (checked_at, owner name or "")
        self.fit_since = load_fit_since()
        self.load_state()

    # ---------- persistence ----------
    def load_state(self):
        try:
            s = json.load(open(STATE))
            self.last_seen = parse_sf(s.get("last_seen")) if s.get("last_seen") else None
            self.backoff = {k: v for k, v in s.get("backoff", {}).items() if v > time.time()}
            self.done = set(s.get("done", []))
            self.api_day = s.get("api_day"); self.api_base = s.get("api_calls_day", 0)
        except Exception:
            pass
        self.recount_claims_today()

    def save_state(self):
        s = {"last_seen": self.last_seen.strftime("%Y-%m-%dT%H:%M:%S.000+0000") if self.last_seen else None,
             "backoff": self.backoff, "done": sorted(self.done)[-5000:],
             "api_day": self.api_day, "api_calls_day": self.api_calls_today()}
        tmp = STATE + ".tmp"; json.dump(s, open(tmp, "w")); os.replace(tmp, STATE)

    def recount_claims_today(self):
        day = pt().date().isoformat(); n = 0
        if os.path.exists(CLAIMS):
            for line in open(CLAIMS):
                try: j = json.loads(line)
                except Exception: continue
                if j.get("result") == "claimed" and not j.get("dry_run") and j.get("ts_pt", "").startswith(day): n += 1
        self.claims_today, self.claims_day = n, day

    def api_calls_today(self):
        day = pt().date().isoformat()
        if self.api_day != day:
            self.api_day = day; self.api_base = -self.counter.n
        return self.api_base + self.counter.n

    # ---------- config / inputs (hot reload) ----------
    def reload_inputs(self):
        try:
            m = os.path.getmtime(CONFIG)
            if m != self.cfg_mtime:
                c = dict(DEFAULT_CONFIG); c.update(json.load(open(CONFIG))); self.cfg = c; self.cfg_mtime = m
                log("config loaded: cap=%s threshold=%s" % (c["daily_claim_cap"], c["score_threshold"]))
        except FileNotFoundError:
            json.dump(DEFAULT_CONFIG, open(CONFIG, "w"), indent=2)
        except Exception as e:
            log("config error: %s" % e)
        # allowlist rebuild if sources changed
        try:
            import build_allowlist
            if build_allowlist.sources_changed():
                n = build_allowlist.build(); log("allowlist rebuilt from sources: %d rows" % n)
        except Exception as e:
            log("allowlist build error: %s" % e)
        try:
            m = os.path.getmtime(ALLOW)
            if m != self.allow_mtime:
                a = {}
                for r in csv.DictReader(open(ALLOW)):
                    i = (r.get("account_id") or "").strip()
                    if re.match(r"^001[A-Za-z0-9]{15}$", i):
                        try: sc = float(r.get("score") or 0)
                        except ValueError: sc = 0
                        a[i] = {"name": r.get("name"), "score": sc, "reason": r.get("reason"), "source": r.get("source"),
                                "action": (r.get("action") or "auto").strip().lower(), "note": r.get("note") or ""}
                with self.lock: self.allow = a; self.allow_mtime = m
                log("allowlist loaded: %d accounts (%d at/above threshold)" % (len(a), sum(1 for v in a.values() if v["score"] >= self.cfg["score_threshold"])))
                self.last_sched_refresh = 0
        except FileNotFoundError:
            pass
        try:
            if not os.path.exists(FEED):
                with open(FEED, "w") as f: f.write("account_id,company,domain,person,title,start_date,source_url\n")
            m = os.path.getmtime(FEED)
            if m != self.feed_mtime:
                rows = []
                for raw in csv.DictReader(open(FEED)):
                    r = {}
                    for k, v in raw.items():
                        if k is None: continue
                        kk = re.sub(r"[^a-z]+", "_", k.strip().lower()).strip("_")
                        kk = {"account": "account_id", "accountid": "account_id", "id": "account_id", "sf_id": "account_id",
                              "company_name": "company", "name": "company", "account_name": "company", "website": "domain",
                              "company_domain": "domain", "start": "start_date", "url": "source_url", "source": "source_url",
                              "new_leader": "person", "leader": "person", "role": "title"}.get(kk, kk)
                        if isinstance(v, str) and v.strip(): r.setdefault(kk, v.strip())
                    if r: rows.append(r)
                idx = {"id": {}, "dom": {}, "name": {}}
                for r in rows:
                    if (r.get("account_id") or "").strip(): idx["id"][r["account_id"].strip()[:18]] = r
                    if (r.get("domain") or "").strip(): idx["dom"][norm_domain(r["domain"])] = r
                    if (r.get("company") or "").strip(): idx["name"][norm_name(r["company"])] = r
                with self.lock: self.feed, self.feed_idx, self.feed_mtime = rows, idx, m
                log("new-finance feed loaded: %d rows" % len(rows))
                self.last_sched_refresh = 0
        except Exception as e:
            log("feed error: %s" % e)

    def feed_match(self, rec):
        idx = self.feed_idx
        r = idx["id"].get(rec["Id"]) or idx["id"].get(rec["Id"][:15])
        if r: return r
        for d in (norm_domain(rec.get("Website")), norm_domain(rec.get("Domain__c"))):
            if d and d in idx["dom"]: return idx["dom"][d]
        n = norm_name(rec.get("Name"))
        return idx["name"].get(n) if n else None

    def refresh_pod_segments(self):
        if time.time() - self.pod_seg_at < 900 and self.pod_segments: return
        try:
            rows = self.sf.query("SELECT Sales_Pod__r.Segment_s__c, Sales_Pod__r.Active__c FROM Pod_Member__c WHERE User__c='%s'" % CAITLIN)
            segs = set()
            for r in rows:
                sp = r.get("Sales_Pod__r") or {}
                if sp.get("Active__c"): segs |= {s.strip() for s in (sp.get("Segment_s__c") or "").split(";") if s.strip()}
            if segs:
                if segs != self.pod_segments: log("pod segments: %s" % sorted(segs))
                self.pod_segments = segs
            self.pod_seg_at = time.time()
        except Exception as e:
            log("pod segment refresh failed: %s" % e)

    def segment_ok(self, rec):
        # Caitlin's rules hold even if the pod's segment list changes: never Strategic or Non Core,
        # and Core only from core_claim_start_pt.
        seg = (rec.get("Rillet_Segment__c") or "").strip()
        if seg in self.cfg.get("blocked_segments", ["Strategic", "Non Core"]): return False, "segment %s never auto-claimed" % seg
        if seg == "Core":
            start = dt.datetime.fromisoformat(self.cfg["core_claim_start_pt"]).replace(tzinfo=PT)
            if (getattr(self, "as_of", None) or now_utc()) >= start: return True, ""
            return False, "Core segment not claimable until %s PT" % self.cfg["core_claim_start_pt"]
        if not seg or seg in self.pod_segments: return True, ""
        return False, "segment %s not in pod" % seg

    # ---------- evaluation ----------
    def arrived_at(self, rec):
        return parse_sf(rec.get("Owner_Last_Updated__c")) or parse_sf(rec.get("CreatedDate"))

    def is_new_arrival(self, rec):
        """Arrived in the pool after the fit-only path went live, and recently enough (cooldown waits included)."""
        at = self.arrived_at(rec)
        if at is None or at < self.fit_since: return False
        now = getattr(self, "as_of", None) or now_utc()
        return (now - at).total_seconds() <= self.cfg["fit_only_arrival_window_days"] * 86400

    def duplicate_owner(self, rec):
        """Name of another rep who owns an account with the same domain or exact name, else ''."""
        i = rec["Id"]; hit = self.dup_cache.get(i)
        if hit and time.time() - hit[0] < self.cfg["dup_check_cache_s"]: return hit[1]
        conds = []
        d = norm_domain(rec.get("Domain__c") or rec.get("Website"))
        if d and re.match(r"^[a-z0-9.-]+\.[a-z]{2,}$", d): conds.append("Domain__c = '%s'" % d)
        nm = (rec.get("Name") or "").replace("\\", "").replace("'", "\\'")
        if nm: conds.append("Name = '%s'" % nm)
        owner = ""
        if conds:
            try:
                rows = self.sf.query("SELECT Id, OwnerId, Owner.Name FROM Account WHERE Id != '%s' AND OwnerId NOT IN ('%s','%s','%s') AND (%s) LIMIT 3"
                                     % (i, JH, CAITLIN, KRISTEN, " OR ".join(conds)))
                if rows: owner = (rows[0].get("Owner") or {}).get("Name") or rows[0].get("OwnerId") or "another owner"
            except Exception as e:
                log("duplicate check failed %s: %s" % (i, str(e)[:160])); return "unknown (duplicate check failed)"
        self.dup_cache[i] = (time.time(), owner)
        return owner

    def evaluate(self, rec):
        dec, info = self._evaluate(rec)
        if dec == "claim" and info.get("kind") in ("fit", "rule", "feed"):
            dup = self.duplicate_owner(rec)
            if dup: return "skip", dict(info, reason="possible duplicate owned by %s" % dup)
        return dec, info

    def _evaluate(self, rec):
        """Return (decision, info). decision in claim|skip|review."""
        i = rec["Id"]; thr = self.cfg["score_threshold"]
        fm = self.feed_match(rec)
        live = fitgate.score_live(rec, fm)
        info = {"live": live, "feed": dict(fm) if fm else None}
        if rec.get("OwnerId") != JH: return "skip", dict(info, reason="not owned by John Higgins")
        ok, why = self.segment_ok(rec)
        if not ok: return "skip", dict(info, reason=why)
        cc, _ = fitgate.country_class(rec)
        if self.cfg.get("block_uk_ie") and cc in ("UK", "IE"): return "skip", dict(info, reason=self.cfg["blocked_countries_reason"])
        a = self.allow.get(i)
        if live["dq"]: return "skip", dict(info, reason="disqualified: " + "; ".join(live["dq"]))
        if a and a.get("action") == "review":
            return "review", dict(info, score=a["score"], reason="allowlist marked review: " + (a.get("note") or "manual review"))
        if a and live["soft"] and not fm:
            return "review", dict(info, score=a["score"], reason="allowlisted but Salesforce data conflicts: " + "; ".join(live["soft"]))
        if live["soft"]:
            return "skip", dict(info, score=live["score"], reason="not ICP per Salesforce: " + "; ".join(live["soft"]))
        if fm:
            if live["strong_icp"] or a:
                score = max(live["score"], (a or {}).get("score", 0))
                if score >= self.cfg["feed_min_score"]:
                    # double-points job posts (mention AI, ERP or an implementation) go first
                    return "claim", dict(info, kind="feed", priority=-1 if live["double"] else 0, score=score,
                                         reason="new-finance feed match; " + "; ".join(live["signals"]))
            return "review", dict(info, reason="feed match but ICP not confirmed strong from Salesforce fields")
        fit_ok, fit_why = (False, [])
        if self.cfg.get("fit_only_enabled", True) and self.is_new_arrival(rec):
            fit_ok, fit_why = fitgate.really_good_fit(rec, live, self.cfg["fit_only_min_markers"])
        fit_claim = lambda: ("claim", dict(info, kind="fit", priority=1, score=max(live["score"], (a or {}).get("score", 0)),
                                           reason="really good fit, new to the pool: " + "; ".join(live["why"] + fit_why)))
        if a:
            score = max(live["score"], a["score"])
            if score >= thr: return "claim", dict(info, kind="allowlist", priority=1, score=score, reason=a.get("reason") or "allowlisted")
            if fit_ok: return fit_claim()
            return "skip", dict(info, score=score, reason="allowlisted but score %.0f < threshold %s" % (score, thr))
        if fit_ok: return fit_claim()
        if not live["strong_icp"]:
            return "skip", dict(info, score=live["score"], reason="not a clear strong ICP fit (%s)" % ", ".join(live["why"]) )
        if self.cfg["require_strong_signal_for_non_allowlisted"] and not live["signals"]:
            return "review", dict(info, score=live["score"], reason="ICP fit but no strong signal")
        if live["score"] < thr:
            return "review", dict(info, score=live["score"], reason="ICP fit + signal but score %d < %s" % (live["score"], thr))
        return "claim", dict(info, kind="rule", priority=1, score=live["score"], reason="rule fit: " + "; ".join(live["signals"] + live["why"]))

    # ---------- claim execution ----------
    def cap_left(self):
        if self.claims_day != pt().date().isoformat(): self.recount_claims_today()
        return self.cfg["daily_claim_cap"] - self.claims_today - len(self.inflight)

    def stopped(self): return os.path.exists(STOP)

    def claim(self, rec, info, target=None):
        """Burst-claim one account. target = cooldown end (UTC) or None for already green."""
        i = rec["Id"]
        with self.lock:
            if i in self.done or i in self.dry_done or i in self.inflight or self.backoff.get(i, 0) > time.time(): return
            if self.cap_left() <= 0:
                append_jsonl(CLAIMS, {"ts_pt": pts(), "id": i, "name": rec.get("Name"), "result": "cap_reached", "dry_run": self.dry})
                return
            self.inflight.add(i)
        try:
            self._claim(rec, info, target)
        except Exception as e:
            log("claim thread error %s: %s" % (i, e)); traceback.print_exc()
        finally:
            with self.lock: self.inflight.discard(i)

    def _claim(self, rec, info, target):
        i, name = rec["Id"], rec.get("Name")
        cfg = self.cfg; sf = self.sf_burst
        base = {"id": i, "name": name, "kind": info.get("kind"), "score": info.get("score"), "priority": info.get("priority"),
                "reason": info.get("reason"), "segment": rec.get("Rillet_Segment__c"), "dry_run": self.dry,
                "cooldown_end_pt": pts(target) if target else None}
        if target:
            # pre-check about 5s before
            wait = (target - now_utc()).total_seconds() - 5
            if wait > 0: time.sleep(wait)
        if self.stopped(): append_jsonl(CLAIMS, dict(base, ts_pt=pts(), result="stopped")); return
        try:
            # green arrivals: the record was read moments ago, skip the extra round trip
            cur = [rec] if (target is None and info.get("_detected") and (now_utc() - info["_detected"]).total_seconds() < 5)                 else sf.query("SELECT %s FROM Account WHERE Id='%s'" % (FIELDS, i))
        except Exception as e:
            append_jsonl(CLAIMS, dict(base, ts_pt=pts(), result="precheck_error", error=str(e)[:300])); return
        if not cur or cur[0]["OwnerId"] != JH:
            append_jsonl(CLAIMS, dict(base, ts_pt=pts(), result="lost_before_burst", owner=(cur[0]["OwnerId"] if cur else None)))
            with self.lock: (self.dry_done if self.dry else self.done).add(i)
            return
        cur = cur[0]
        lmd = parse_sf(cur["LastModifiedDate"]); ius = email.utils.format_datetime(lmd, usegmt=True)
        cd = parse_sf(cur.get("Pool_Cooldown_Until__c"))
        if cd and cd > now_utc() + dt.timedelta(seconds=1): target = cd
        if self.dry:
            append_jsonl(CLAIMS, dict(base, ts_pt=pts(), result="would_claim", cooldown_end_pt=pts(target) if target else None))
            log("DRY-RUN would claim %s (%s) at %s" % (name, i, pts(target) if target else "now"))
            with self.lock: self.dry_done.add(i)
            return
        if target is not None: sf.warm()
        start_at = (target - dt.timedelta(milliseconds=cfg["burst_lead_ms"])) if target else now_utc()
        end_at = (target or now_utc()) + dt.timedelta(seconds=cfg["burst_after_s"])
        while now_utc() < start_at - dt.timedelta(seconds=1.5): time.sleep(0.2)
        if target is not None: sf.warm()
        while now_utc() < start_at: time.sleep(0.002)
        result = {"r": None}; rlock = threading.Lock(); attempts = []
        pre = {"ius": ius, "refreshes": 0}
        def refresh_precondition():
            # 412 = record changed since our read. Re-read: if still John Higgins, continue with the new
            # LastModifiedDate; if someone else owns it, stop (never take it from another rep).
            if pre["refreshes"] >= 3: return False
            pre["refreshes"] += 1
            try:
                c2 = sf.query("SELECT OwnerId, LastModifiedDate FROM Account WHERE Id='%s'" % i)[0]
            except Exception:
                return False
            if c2["OwnerId"] != JH: return False
            pre["ius"] = email.utils.format_datetime(parse_sf(c2["LastModifiedDate"]), usegmt=True)
            return True
        def one(n):
            t0 = now_utc()
            try:
                r = sf.patch_owner(i, CAITLIN, unmodified_since=pre["ius"], timeout=8)
                code, body = r.status_code, (r.text or "")[:400]
            except Exception as e:
                code, body = -1, str(e)[:200]
            t1 = now_utc()
            attempts.append({"n": n, "_t0": t0, "_t1": t1, "sent_pt": pts(t0), "rtt_ms": int((t1 - t0).total_seconds() * 1000), "code": code,
                             "vs_cooldown_ms": int((t0 - target).total_seconds() * 1000) if target else None})
            with rlock:
                if result["r"] is not None: return
                if code == 204:
                    result["r"] = ("claimed", t0, t1, body)
                elif code == 412:
                    if not (now_utc() < end_at and refresh_precondition()):
                        result["r"] = ("precondition_failed", t0, t1, body)
                elif code == 400 and "cooling-off" in body and now_utc() < end_at:
                    pass  # still cooling: keep bursting
                elif code in (-1, 500, 502, 503) and now_utc() < end_at:
                    pass
                else:
                    result["r"] = ("error", t0, t1, body)
        threads = []; n = 0
        while result["r"] is None and now_utc() < end_at and not self.stopped():
            if (target is None) and n >= 3: break   # green already: up to 3 sequential tries
            n += 1
            th = threading.Thread(target=one, args=(n,), daemon=True); th.start(); threads.append(th)
            if target is None: th.join(timeout=10)
            else: time.sleep(cfg["burst_interval_ms"] / 1000.0)
        for th in threads: th.join(timeout=10)
        res = result["r"] or ("timeout", None, None, "")
        wins = [a for a in attempts if a["code"] == 204]
        if wins and res[0] != "claimed":
            res = ("claimed", wins[0]["_t0"], wins[0]["_t1"], "")
        out = dict(base, ts_pt=pts(), attempts=len(attempts), first_sent_pt=attempts[0]["sent_pt"] if attempts else None)
        status, t0, t1, body = res
        if status == "claimed":
            lat = (t1 - target).total_seconds() if target else None
            out.update(result="claimed", winning_request_sent_pt=pts(t0), confirmed_pt=pts(t1),
                       latency_vs_cooldown_s=round(lat, 3) if lat is not None else None,
                       latency_vs_detect_s=round((t1 - info.get("_detected", t1)).total_seconds(), 3) if info.get("_detected") else None)
            if lat is not None: self.claim_lat.append(lat)
            with self.lock: self.claims_today += 1; self.done.add(i)
            log("CLAIMED %s (%s) latency_vs_cooldown=%s" % (name, i, out.get("latency_vs_cooldown_s")))
            out["verify"] = self.verify(i)
        else:
            # find out who has it now
            try:
                o = sf.query("SELECT OwnerId, Owner.Name, Assigned_AE__c FROM Account WHERE Id='%s'" % i)[0]
                out["owner_now"] = (o.get("Owner") or {}).get("Name")
                if o["OwnerId"] != JH:
                    status = "lost" if o.get("Assigned_AE__c") != CAITLIN else "claimed_elsewhere_ok"
                    with self.lock: self.done.add(i)
            except Exception:
                pass
            out.update(result=status, error=body[:300] if status != "lost" else None,
                       codes=sorted({a["code"] for a in attempts}))
            if status in ("error", "timeout", "precondition_failed"):
                with self.lock: self.backoff[i] = time.time() + cfg["validation_backoff_s"]
            log("claim %s %s (%s): %s" % (status, name, i, body[:160]))
        out["attempt_detail"] = [{k: v for k, v in a.items() if not k.startswith("_")} for a in attempts[:80]]
        append_jsonl(CLAIMS, out)
        self.save_state()

    def verify(self, i):
        res = {}
        for delay in (2, 8):
            time.sleep(delay)
            try:
                r = self.sf.query("SELECT OwnerId, Owner.Name, Assigned_AE__c, Pod_Claimed_At__c FROM Account WHERE Id='%s'" % i)[0]
                ok = r["OwnerId"] in (CAITLIN, KRISTEN) or r.get("Assigned_AE__c") == CAITLIN
                res = {"owner": (r.get("Owner") or {}).get("Name"), "assigned_ae_is_caitlin": r.get("Assigned_AE__c") == CAITLIN,
                       "pod_claimed_at": r.get("Pod_Claimed_At__c"), "ok": ok}
                if ok and r["OwnerId"] == KRISTEN: break
            except Exception as e:
                res = {"error": str(e)[:200]}
        return res

    def fire(self, items):
        """items: list of (rec, info, target). Spawn claim threads in priority order."""
        items.sort(key=lambda x: (x[1].get("priority", 9), -(x[1].get("score") or 0)))
        for rec, info, target in items:
            threading.Thread(target=self.claim, args=(rec, info, target), daemon=True).start()
            time.sleep(0.01)

    # ---------- scheduler ----------
    def refresh_schedule(self):
        self.refresh_pod_segments()
        ids = set(self.allow) | set(self.feed_idx["id"])
        recs = []
        idl = sorted(ids)
        for k in range(0, len(idl), 150):
            chunk = "','".join(idl[k:k + 150])
            recs += self.sf.query("SELECT %s FROM Account WHERE OwnerId='%s' AND Id IN ('%s')" % (FIELDS, JH, chunk))
        # feed rows by domain/name: resolve against the pool
        for d in list(self.feed_idx["dom"])[:100]:
            if not re.match(r"^[a-z0-9.-]+$", d): continue
            recs += self.sf.query("SELECT %s FROM Account WHERE OwnerId='%s' AND (Domain__c='%s' OR Website LIKE '%%%s%%') LIMIT 5" % (FIELDS, JH, d, d))
        for nm, r in list(self.feed_idx["name"].items())[:100]:
            comp = (r.get("company") or "").replace("\\", "").replace("'", "\\'")
            if comp: recs += self.sf.query("SELECT %s FROM Account WHERE OwnerId='%s' AND Name='%s' LIMIT 5" % (FIELDS, JH, comp))
        # non-allowlisted accounts whose cooldown ends soon: gate them too
        soon = now_utc() + dt.timedelta(seconds=self.cfg["upcoming_gate_window_s"])
        # (plus cooldowns that ended recently, so a restart or missed poll cannot drop a claimable account)
        back = now_utc() - dt.timedelta(seconds=self.cfg["recent_cooldown_catchup_s"])
        recs += self.sf.query("SELECT %s FROM Account WHERE OwnerId='%s' AND Pool_Cooldown_Until__c > %s AND Pool_Cooldown_Until__c <= %s"
                              % (FIELDS, JH, sf_lit(back), sf_lit(soon)))
        seen = {}
        for r in recs: seen[r["Id"]] = r
        greens, sched = [], {}
        core_start = dt.datetime.fromisoformat(self.cfg["core_claim_start_pt"]).replace(tzinfo=PT).astimezone(UTC)
        core_soon = 0 < (core_start - now_utc()).total_seconds() <= self.cfg["upcoming_gate_window_s"]
        for r in seen.values():
            dec, info = self.evaluate(r)
            cd = parse_sf(r.get("Pool_Cooldown_Until__c"))
            if dec != "claim" and core_soon and (info.get("reason") or "").startswith("Core segment"):
                # Core opens for this pod within the window: schedule for the exact second it opens
                self.as_of = core_start + dt.timedelta(seconds=1)
                try: dec, info = self.evaluate(r)
                finally: self.as_of = None
                if dec == "claim" and (cd is None or cd < core_start): cd = core_start
                if dec == "claim": sched[r["Id"]] = {"target": cd, "rec": r, "info": info}
                continue
            if dec != "claim":
                continue
            if cd and cd > now_utc():
                sched[r["Id"]] = {"target": cd, "rec": r, "info": info}
            elif r["Id"] not in self.done and self.backoff.get(r["Id"], 0) <= time.time():
                info["_detected"] = now_utc(); greens.append((r, info, None))
        with self.lock:
            for k, v in sched.items():
                old = self.schedule.get(k)
                v["started"] = bool(old and old.get("started") and old["target"] == v["target"])
                self.schedule[k] = v
            for k in list(self.schedule):
                if k not in sched and not self.schedule[k].get("started"): del self.schedule[k]
        if greens:
            log("scheduler: %d green claimable now" % len(greens)); self.fire(greens)
        self.last_sched_refresh = time.time()

    def dispatch_due(self):
        due = []
        with self.lock:
            for k, v in self.schedule.items():
                if not v.get("started") and (v["target"] - now_utc()).total_seconds() <= 8:
                    v["started"] = True; v["info"]["_detected"] = now_utc(); due.append((v["rec"], v["info"], v["target"]))
        if due: self.fire(due)
        with self.lock:
            for k in [k for k, v in self.schedule.items() if v.get("started") and now_utc() > v["target"] + dt.timedelta(seconds=60)]:
                del self.schedule[k]

    # ---------- poller ----------
    def interval(self):
        cfg = self.cfg; n = pt(); hm = n.strftime("%H:%M")
        base = cfg["poll_interval_s"]
        for a, b in cfg["hot_windows_pt"]:
            if a <= hm < b: base = cfg["hot_poll_interval_s"]
        used = self.api_calls_today()
        midnight = (n + dt.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        rem_s = (midnight - n).total_seconds()
        left = cfg["api_daily_budget"] - cfg["api_reserve"] - used
        need = rem_s / max(1, left) if left > 0 else 60
        return max(base, need)

    def poll(self):
        # Delta poll on the indexed SystemModstamp with a 30s overlap (late-committing batch transactions),
        # newest first; page backwards only when a burst of >200 changes lands in one interval.
        if self.last_seen is None: self.last_seen = now_utc() - dt.timedelta(minutes=2)
        lo = self.last_seen - dt.timedelta(seconds=30)
        base_q = "SELECT %s FROM Account WHERE OwnerId='%s' AND SystemModstamp >= %s" % (FIELDS, JH, sf_lit(lo))
        t0 = time.time(); recs = self.sf.query(base_q + " ORDER BY SystemModstamp DESC LIMIT 200", timeout=10); lat = time.time() - t0
        self.poll_lat.append(lat); self.poll_lat = self.poll_lat[-2000:]
        pages = 0
        while len(recs) >= 200 * (pages + 1) and pages < 10:
            oldest = min(r["SystemModstamp"] for r in recs)
            more = self.sf.query(base_q + " AND SystemModstamp < %s ORDER BY SystemModstamp DESC LIMIT 200" % sf_lit(parse_sf(oldest)), timeout=10)
            pages += 1; recs += more
            if len(more) < 200: break
        if not hasattr(self, "processed"): self.processed = {}
        new = [r for r in recs if self.processed.get(r["Id"]) != r["SystemModstamp"]]
        for r in new: self.processed[r["Id"]] = r["SystemModstamp"]
        if recs:
            mx = max(parse_sf(r["SystemModstamp"]) for r in recs)
            if mx > self.last_seen: self.last_seen = mx
        cutoff = sf_lit(self.last_seen - dt.timedelta(minutes=5)).replace("Z", "")
        if len(self.processed) > 5000:
            self.processed = {k: v for k, v in self.processed.items() if v[:19] >= cutoff}
        greens = []
        win = self.cfg["new_arrival_log_window_s"]
        for r in new:
            cd = parse_sf(r.get("Pool_Cooldown_Until__c"))
            olu = parse_sf(r.get("Owner_Last_Updated__c"))
            is_new_arrival = olu is not None and (now_utc() - olu).total_seconds() < win
            green = cd is None or cd <= now_utc()
            dec, info = self.evaluate(r)
            if dec == "claim":
                if green:
                    info["_detected"] = now_utc(); greens.append((r, info, None))
                else:
                    with self.lock:
                        if r["Id"] not in self.schedule:
                            self.schedule[r["Id"]] = {"target": cd, "rec": r, "info": info, "started": False}
                            log("scheduled %s for %s (%s)" % (r.get("Name"), pts(cd), info.get("kind")))
            elif is_new_arrival:
                append_jsonl(SKIPS, {"ts_pt": pts(), "id": r["Id"], "name": r.get("Name"), "decision": dec,
                                     "reason": info.get("reason"), "score": info.get("score", info["live"]["score"]),
                                     "green": green, "cooldown_end_pt": pts(cd) if cd else None,
                                     "segment": r.get("Rillet_Segment__c"), "return_reason": r.get("Pool_Return_Reason__c"),
                                     "signals": info["live"]["signals"], "dq": info["live"]["dq"],
                                     "employees": info["live"]["employees"], "country": info["live"]["country"]})
        if greens: self.fire(greens)
        return len(recs), lat

    def heartbeat(self, extra):
        lat = sorted(self.poll_lat[-500:])
        up = sorted(self.schedule.values(), key=lambda v: v["target"])[:10]
        s = {"heartbeat_pt": pts(), "pid": os.getpid(), "mode": "DRY-RUN" if self.dry else "LIVE",
             "stopped": self.stopped(), "allowlist": len(self.allow),
             "allowlist_at_threshold": sum(1 for v in self.allow.values() if v["score"] >= self.cfg["score_threshold"]),
             "feed_rows": len(self.feed), "pod_segments": sorted(self.pod_segments),
             "fit_only_since_pt": pts(self.fit_since) if getattr(self, "fit_since", None) else None,
             "claims_today": self.claims_today, "cap": self.cfg["daily_claim_cap"], "inflight": sorted(self.inflight),
             "api_calls_today_by_me": self.api_calls_today(), "poll_interval_s": round(self.interval(), 2),
             "poll_p50_ms": int(lat[len(lat) // 2] * 1000) if lat else None,
             "poll_p95_ms": int(lat[int(len(lat) * .95)] * 1000) if lat else None,
             "last_seen": self.last_seen.isoformat() if self.last_seen else None,
             "scheduled": len(self.schedule),
             "next_scheduled": [{"id": k["rec"]["Id"], "name": k["rec"].get("Name"), "at_pt": pts(k["target"]),
                                 "kind": k["info"].get("kind"), "score": k["info"].get("score"), "segment": k["rec"].get("Rillet_Segment__c")} for k in up],
             "recent_errors": self.errors[-5:]}
        s.update(extra)
        tmp = STATUS + ".tmp"; json.dump(s, open(tmp, "w"), indent=1, default=str); os.replace(tmp, STATUS)

    def run(self):
        log("claimer starting pid=%s mode=%s" % (os.getpid(), "DRY-RUN" if self.dry else "LIVE"))
        last_save = 0; dispatcher_stop = threading.Event()
        def dispatcher():
            while not dispatcher_stop.is_set():
                try:
                    if not self.stopped(): self.dispatch_due()
                except Exception as e: log("dispatch error %s" % e)
                time.sleep(0.1)
        threading.Thread(target=dispatcher, daemon=True).start()
        threading.Thread(target=snapshot_loop, args=(dispatcher_stop,), daemon=True).start()
        while True:
            loop_t = time.time(); extra = {}
            try:
                self.reload_inputs()
                if self.stopped():
                    extra["note"] = "STOP file present: idle"
                    self.heartbeat(extra); time.sleep(5); continue
                if time.time() - self.last_sched_refresh >= self.cfg["scheduler_refresh_s"]:
                    self.refresh_schedule()
                n, lat = self.poll(); extra["last_poll_rows"] = n
            except Exception as e:
                msg = "%s: %s" % (type(e).__name__, str(e)[:300]); log("loop error " + msg)
                self.errors.append({"ts_pt": pts(), "error": msg}); self.errors = self.errors[-20:]
                time.sleep(3)
            try:
                self.heartbeat(extra)
                if time.time() - last_save > 30: self.save_state(); last_save = time.time()
            except Exception as e:
                log("heartbeat error %s" % e)
            time.sleep(max(0.05, self.interval() - (time.time() - loop_t)))

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    dry = a.dry_run or os.path.exists(D("DRY_RUN")) or os.environ.get("DRY_RUN", "").strip().lower() in ("1", "true", "yes")
    Claimer(dry).run()

if __name__ == "__main__":
    main()
