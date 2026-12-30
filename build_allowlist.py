#!/usr/bin/env python3
"""Builds DATA_DIR/allowlist.csv from the Core claim list outputs.

Sources:
  * sources/top-300.csv   (when it exists; 0-100 score or 1-5 fit score)
  * sources/in-higgins-pool.csv rows with fit score 4-5
  * rows already in allowlist.csv with source=manual are preserved (add your own there)
Score is normalized to 0-100 (1-5 fit maps 5->90, 4->77, 3->62, 2->47, 1->30).
"""
import csv, json, os, re
BASE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("DATA_DIR", "/var/data")
OUT = os.path.join(DATA_DIR, "allowlist.csv")
STAMP = os.path.join(DATA_DIR, "allowlist_sources.json")
TOP = os.path.join(BASE, "sources", "top-300.csv")
POOL = os.path.join(BASE, "sources", "in-higgins-pool.csv")
OVR = os.path.join(BASE, "allowlist_overrides.csv")
SRC = [TOP, POOL, OVR]
FIVE = {5: 90, 4: 77, 3: 62, 2: 47, 1: 30}
IDRE = re.compile(r"(001[A-Za-z0-9]{15})")

def _mt():
    return {p: os.path.getmtime(p) for p in SRC if os.path.exists(p)}

def sources_changed():
    try: old = json.load(open(STAMP))
    except Exception: old = None
    return old != _mt() or not os.path.exists(OUT)

def _id(row):
    for k in ("account_id", "Account Id", "Account ID", "Id", "id", "SF Id", "Salesforce Id"):
        v = (row.get(k) or "").strip()
        m = IDRE.search(v)
        if m: return m.group(1)
    for v in row.values():
        m = IDRE.search(v or "")
        if m: return m.group(1)
    return None

def _score(row):
    keys = {k.lower().strip(): k for k in row if k}
    for cand in ("score", "fit score (0-100)", "total score", "score (0-100)", "fit_score_100"):
        if cand in keys:
            try:
                v = float(row[keys[cand]])
                return v if v > 5 else FIVE.get(int(round(v)), 0)
            except (ValueError, TypeError): pass
    for k in keys:
        if "1-5" in k:
            try: return FIVE.get(int(float(row[keys[k]])), 0)
            except (ValueError, TypeError): pass
    return 0

def _name(row):
    for k in ("Account", "Account Name", "name", "Name", "Company"):
        if row.get(k): return row[k]
    return ""

def _reason(row):
    parts = [row.get(k) for k in ("Why it fits", "Trigger", "reason", "Reason") if row.get(k)]
    return " | ".join(parts)[:300]

def build():
    rows = {}
    if os.path.exists(OUT):
        for r in csv.DictReader(open(OUT)):
            if (r.get("source") or "") == "manual" and r.get("account_id"):
                rows[r["account_id"]] = r
    if os.path.exists(POOL):
        for r in csv.DictReader(open(POOL)):
            i = _id(r)
            if not i: continue
            try: fs = int(float(r.get("Fit score (1-5)") or 0))
            except ValueError: fs = 0
            if fs >= 4 and i not in rows:
                rows[i] = {"account_id": i, "name": _name(r), "score": FIVE[fs], "reason": _reason(r), "source": "in-higgins-pool"}
    if os.path.exists(TOP):
        for r in csv.DictReader(open(TOP)):
            i = _id(r)
            if not i: continue
            sc = _score(r)
            prev = rows.get(i)
            if prev and prev.get("source") == "manual": continue
            if not prev or sc >= float(prev.get("score") or 0):
                rows[i] = {"account_id": i, "name": _name(r), "score": sc, "reason": _reason(r), "source": "top-300"}
    if os.path.exists(OVR):
        ov = list(csv.DictReader(open(OVR)))
        for o in ov:
            act = (o.get("action") or "").strip().lower()
            oid = (o.get("account_id") or "").strip()
            onm = (o.get("name") or "").strip().lower()
            for k in list(rows):
                if k == oid or (onm and (rows[k].get("name") or "").strip().lower() == onm):
                    if act == "exclude": del rows[k]
                    elif act == "review": rows[k]["action"] = "review"; rows[k]["note"] = o.get("note") or ""
    tmp = OUT + ".tmp"
    with open(tmp, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["account_id", "name", "score", "reason", "source", "action", "note"])
        w.writeheader()
        for r in sorted(rows.values(), key=lambda x: -float(x.get("score") or 0)):
            w.writerow({k: (r.get(k) or ("auto" if k == "action" else "")) for k in w.fieldnames})
    os.replace(tmp, OUT)
    json.dump(_mt(), open(STAMP, "w"))
    return len(rows)

if __name__ == "__main__":
    print("allowlist rows:", build())
