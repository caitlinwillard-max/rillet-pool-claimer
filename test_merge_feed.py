#!/usr/bin/env python3
"""Tests for claimer.merge_feed. Run: DATA_DIR=/tmp/x python3 test_merge_feed.py"""
import csv, os, sys, tempfile
os.environ.setdefault("DATA_DIR", tempfile.mkdtemp())
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import claimer
H = "account_id,company,domain,person,title,start_date,source_url\n"
def w(p, body): open(p, "w").write(H + body)
def ids(p): return [r["account_id"] for r in csv.DictReader(open(p))]
ok = 0; fails = 0
def check(name, cond):
    global ok, fails
    print(("PASS " if cond else "FAIL ") + name); ok += cond; fails += (not cond)
d = tempfile.mkdtemp(); repo, disk = os.path.join(d, "repo.csv"), os.path.join(d, "disk.csv")
w(repo, "001AAAAAAAAAAAAAAA,A,a.com,P,CFO,2026-12-01,u\n"); 
check("first boot copies repo rows", claimer.merge_feed(repo, disk) == 1 and ids(disk) == ["001AAAAAAAAAAAAAAA"])
check("rerun adds nothing", claimer.merge_feed(repo, disk) == 0 and ids(disk) == ["001AAAAAAAAAAAAAAA"])
w(repo, "001AAAAAAAAAAAAAAA,A,a.com,P,CFO,2026-12-01,u\n001BBBBBBBBBBBBBBB,B,b.com,Q,VP Finance,2026-12-02,u\n")
check("new repo row appended", claimer.merge_feed(repo, disk) == 1 and ids(disk) == ["001AAAAAAAAAAAAAAA", "001BBBBBBBBBBBBBBB"])
with open(disk, "a") as f: f.write("001CCCCCCCCCCCCCCC,C,c.com,R,Controller,2026-12-03,u\n")
check("disk-only rows kept", claimer.merge_feed(repo, disk) == 0 and len(ids(disk)) == 3)
w(repo, "001AAAAAAAAAAAAAAAXYZ,A2,a.com,P,CFO,2026-12-01,u\n,NoId,n.com,S,CFO,2026-12-04,u\n,NoId,n.com,S,CFO,2026-12-04,u\n,,,,,,\n")
check("15-char id prefix dedupes; id-less row added once; blank row skipped", claimer.merge_feed(repo, disk) == 1 and len(ids(disk)) == 4)
w(repo, "")
check("header-only repo is a no-op", claimer.merge_feed(repo, disk) == 0 and len(ids(disk)) == 4)
d2 = tempfile.mkdtemp(); repo2, disk2 = os.path.join(d2, "repo.csv"), os.path.join(d2, "disk.csv")
w(repo2, "001AAAAAAAAAAAAAAA,A,a.com,,Job post: CFO,2026-12-01,u\n"); claimer.merge_feed(repo2, disk2)
w(repo2, "001AAAAAAAAAAAAAAA,A,a.com,,\"Job post: CFO, double points\",2026-12-02,u2\n")
titles = lambda p: [r["title"] for r in csv.DictReader(open(p))]
check("double-points repo row upgrades disk row", claimer.merge_feed(repo2, disk2) == 1 and titles(disk2) == ["Job post: CFO, double points"])
check("upgrade is idempotent", claimer.merge_feed(repo2, disk2) == 0)
w(repo2, "001AAAAAAAAAAAAAAA,A,a.com,,Job post: Controller,2026-12-03,u3\n")
check("weaker repo row does not downgrade", claimer.merge_feed(repo2, disk2) == 0 and titles(disk2) == ["Job post: CFO, double points"])
print("%d/%d passed" % (ok, ok + fails)); sys.exit(1 if fails else 0)
