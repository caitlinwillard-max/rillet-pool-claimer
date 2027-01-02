import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fitgate
base = {"Name": "Acme", "Type": "Prospect", "Industry_Category__c": "SaaS", "Clay_Employee_Count__c": 120,
        "BillingCountry": "United States", "Clay_ICP_Status__c": "Qualified", "Pool_Status__c": "\U0001F7E2 Available to claim"}
def S(**kw):
    r = dict(base); r.update(kw); return fitgate.score_live(r, kw.pop("_feed", None) if "_feed" in kw else None)
cases = []
def check(name, cond):
    cases.append((name, cond)); print(("PASS " if cond else "FAIL ") + name)
r = fitgate.score_live(base); check("baseline strong icp", r["strong_icp"] and not r["dq"])
check("baseline has clay signal", "Clay ICP Qualified" in r["signals"])
check("baseline below top tier", r["score"] < 85)
r = fitgate.score_live(dict(base, Clay_Employee_Count__c=800)); check(">500 employees not disqualified", not r["dq"] and r["strong_icp"])
base_300 = fitgate.score_live(dict(base, Clay_Employee_Count__c=400))
check(">500 employees same score as 300-500", r["score"] == base_300["score"])
r = fitgate.score_live(dict(base, Clay_Employee_Count__c=30)); check("<50 employees blocks strong ICP (soft)", any("<50" in d for d in r["soft"]) and not r["strong_icp"])
r = fitgate.score_live(dict(base, BillingCountry="Germany")); check("Germany blocks strong ICP (soft)", any("HQ" in d for d in r["soft"]) and not r["strong_icp"])
r = fitgate.score_live(dict(base, BillingCountry="Canada")); check("Canada ok", r["strong_icp"])
r = fitgate.score_live(dict(base, Industry_Category__c="Manufacturing & Industrials", Clay_Industry_Category__c=None)); check("manufacturing disqualified", not r["strong_icp"] and r["dq"])
r = fitgate.score_live(dict(base, Industry_Category__c="Professional Services")); check("services/accountancy disqualified", any("accountancy" in d for d in r["dq"]))
r = fitgate.score_live(dict(base, Name="DualEntry Inc")); check("competitor disqualified", "competitor" in r["dq"])
r = fitgate.score_live(dict(base, Type="Partner")); check("partner disqualified", r["dq"])
r = fitgate.score_live(dict(base, Qualification_Status__c="Disqualified")); check("Disqualified status", "Disqualified" in r["dq"])
r = fitgate.score_live(dict(base, Clay_ICP_Status__c=None)); check("no signal -> no signals", not r["signals"])
top = dict(base, Clay_Flagged_ERP__c="QuickBooks Online", Strategic_Priority__c="\U0001F405 Tiger", Latest_Funding_Stage__c="Series A", Tech_Stack__c="Stripe, Ramp, HubSpot")
r = fitgate.score_live(top); print("  top score", r["score"], r["icp"], r["fin"], r["fund"]); check("ICP max without finance trigger stays below top tier (rubric)", r["score"] < 85 and r["icp"] == 60)
r = fitgate.score_live(top, {"title": "CFO"}); check("ICP max + new CFO is top tier", r["score"] >= 85)
r = fitgate.score_live(dict(top, Clay_Flagged_ERP__c="NetSuite", Strategic_Priority__c=None)); check("NetSuite without priority falls below top tier", r["score"] < 85)
feed = {"person": "Jane Doe", "title": "Chief Financial Officer"}
r = fitgate.score_live(base, feed); print("  feed score", r["score"]); check("new CFO feed adds 25", r["fin"] == 25 and r["signals"][0].startswith("new finance leader"))
r = fitgate.score_live(base, {"title": "Corporate Controller"}); check("controller adds 20", r["fin"] == 20)
r = fitgate.score_live(dict(base, Industry_Category__c=None, Clay_Industry_Category__c=None, Industry_Final__c=None)); check("unknown industry not strong", not r["strong_icp"])
r = fitgate.score_live(dict(base, Pool_Status__c="\U0001F534 Not claimable")); check("red pool status dq", "pool status red" in r["dq"])
# claimer.evaluate integration (no network): stub
import claimer
c = claimer.Claimer.__new__(claimer.Claimer)
c.cfg = dict(claimer.DEFAULT_CONFIG); c.allow = {}; c.feed_idx = {"id": {}, "dom": {}, "name": {}}; c.pod_segments = {"Enterprise", "AI-native", "Non Core (Ent Size)"}
import datetime as _dt
c.dup_cache = {}; c.fit_since = _dt.datetime(2027, 1, 1, tzinfo=_dt.timezone.utc)
class _NoDupSF:
    def query(self, q): return []
c.sf = _NoDupSF()
rec = dict(top, Id="001000000000001AAA", OwnerId=claimer.JH, Rillet_Segment__c="Enterprise")
check("evaluate: strong ICP+signals but no finance trigger -> review", c.evaluate(rec)[0] == "review")
c.feed_idx = {"id": {rec["Id"]: {"title": "VP Finance"}}, "dom": {}, "name": {}}
check("evaluate: same + feed -> claim", c.evaluate(rec)[0] == "claim")
c.feed_idx = {"id": {}, "dom": {}, "name": {}}
check("evaluate: Core before Jan 4 skipped", c.evaluate(dict(rec, Rillet_Segment__c="Core"))[0] == "skip")
check("evaluate: Strategic segment skipped", c.evaluate(dict(rec, Rillet_Segment__c="Strategic"))[0] == "skip")
check("evaluate: UK skipped (UK team)", c.evaluate(dict(rec, BillingCountry="United Kingdom"))[0] == "skip")
check("evaluate: ICP fit no signal -> review", c.evaluate(dict(base, Id="001000000000002AAA", OwnerId=claimer.JH, Clay_ICP_Status__c=None))[0] == "review")
check("evaluate: ICP + signal but low score -> review", c.evaluate(dict(base, Id="001000000000003AAA", OwnerId=claimer.JH))[0] == "review")
check("evaluate: not JH owner skipped", c.evaluate(dict(rec, OwnerId=claimer.CAITLIN))[0] == "skip")
c.feed_idx = {"id": {}, "dom": {"acme.io": feed}, "name": {}}
d, info = c.evaluate(dict(base, Id="001000000000004AAA", OwnerId=claimer.JH, Website="https://www.acme.io/", Clay_ICP_Status__c=None))
check("evaluate: feed match by domain claims top priority", d == "claim" and info["priority"] == 0)
c.feed_idx = {"id": {}, "dom": {}, "name": {"acme": feed}}
d, info = c.evaluate(dict(base, Id="001000000000005AAA", OwnerId=claimer.JH, Name="Acme, Inc."))
check("evaluate: feed match by normalized name", d == "claim" and info["kind"] == "feed")
d, info = c.evaluate(dict(base, Id="001000000000006AAA", OwnerId=claimer.JH, Name="Acme, Inc.", Clay_Employee_Count__c=900))
check("evaluate: feed match with >500 emp claims", d == "claim")
c.feed_idx = {"id": {}, "dom": {}, "name": {}}
c.allow = {"001000000000007AAA": {"score": 90, "reason": "x"}, "001000000000008AAA": {"score": 77, "reason": "y"}}
check("evaluate: allowlisted 90 claims", c.evaluate(dict(base, Id="001000000000007AAA", OwnerId=claimer.JH))[0] == "claim")
check("evaluate: allowlisted 77 below threshold", c.evaluate(dict(base, Id="001000000000008AAA", OwnerId=claimer.JH))[0] == "skip")
check("evaluate: allowlisted with 600 emp claims", c.evaluate(dict(base, Id="001000000000007AAA", OwnerId=claimer.JH, Clay_Employee_Count__c=600))[0] == "claim")
check("evaluate: allowlisted 600 emp manufacturer still skipped", c.evaluate(dict(base, Id="001000000000007AAA", OwnerId=claimer.JH, Clay_Employee_Count__c=600, Industry_Category__c="Manufacturing & Industrials"))[0] == "skip")
c.allow["001000000000009AAA"] = {"score": 95, "reason": "z", "action": "review"}
check("evaluate: allowlist action=review -> review", c.evaluate(dict(base, Id="001000000000009AAA", OwnerId=claimer.JH))[0] == "review")
check("evaluate: allowlisted with SF <50 emp conflict -> review", c.evaluate(dict(base, Id="001000000000007AAA", OwnerId=claimer.JH, Clay_Employee_Count__c=16))[0] == "review")
check("evaluate: non-allowlisted Germany -> skip", c.evaluate(dict(base, Id="001000000000010AAA", OwnerId=claimer.JH, BillingCountry="Germany"))[0] == "skip")
c.pod_segments = {"Non Core", "Core", "Enterprise", "AI-native", "Non Core (Ent Size)"}
rec2 = dict(top, Id="001000000000040AAA", OwnerId=claimer.JH)
c.allow = {"001000000000040AAA": {"score": 95, "reason": "x"}}
check("pod incl. Core: Core still blocked before Jan 4", c.evaluate(dict(rec2, Rillet_Segment__c="Core"))[0] == "skip")
check("pod incl. Non Core: Non Core still skipped", c.evaluate(dict(rec2, Rillet_Segment__c="Non Core"))[0] == "skip")
check("Non Core (Ent Size) in pod claims", c.evaluate(dict(rec2, Rillet_Segment__c="Non Core (Ent Size)"))[0] == "claim")
check("Enterprise claims", c.evaluate(dict(rec2, Rillet_Segment__c="Enterprise"))[0] == "claim")
import datetime as _dt2
c.as_of = _dt2.datetime(2027, 1, 4, 8, 0, 1, tzinfo=_dt2.timezone.utc)
check("Core claims after Jan 4 00:00 PT", c.evaluate(dict(rec2, Rillet_Segment__c="Core"))[0] == "claim")
c.as_of = None; c.allow = {}

# ---- Jan 1, 2027 rules: financial services, double points, fit-only new arrivals, duplicates ----
fs = dict(base, Industry_Category__c="Financial Services", Clay_Industry_Category__c="Financial Services", Industry="Financial Services")
r = fitgate.score_live(fs); check("financial services strong fit allowed", r["strong_icp"] and not r["dq"] and r["industry"] == "financial_services")
r = fitgate.score_live(dict(fs, Clay_Employee_Count__c=2500)); check("financial services 2500 emp still strong", r["strong_icp"])
r = fitgate.score_live(dict(fs, Industry="Banking")); check("bank still disqualified", not r["strong_icp"] and r["dq"])
r = fitgate.score_live(dict(fs, Industry="Other")); check("fin services filed under Other industry not a fit", r["dq"])
r = fitgate.score_live(dict(fs, Industry="Other", Is_Software_Tech__c=True)); check("fin services + software flag ok", not r["dq"])
r = fitgate.score_live(dict(fs, Name="Hawaii State FCU", Industry="Finance")); check("credit union (FCU) disqualified", r["dq"])
r = fitgate.score_live(dict(fs, Name="Finance Factors", Industry="Finance")); check("'Finance' industry (banks/lenders) disqualified", r["dq"])
r = fitgate.score_live(dict(fs, Name="NFM Lending")); check("lender disqualified", r["dq"])
r = fitgate.score_live(dict(fs, Name="Castle & Cooke", Website="castlecookemortgage.com")); check("mortgage domain disqualified", r["dq"])
r = fitgate.score_live(dict(fs, Name="Denali Bancorporation")); check("bancorporation disqualified", r["dq"])
r = fitgate.score_live(dict(fs, Name="Lawyers Title")); check("title company disqualified", r["dq"])
r = fitgate.score_live(dict(fs, Name="Acme Mortgage")); check("mortgage lender disqualified", r["dq"])
r = fitgate.score_live(dict(fs, Name="LendingPad", Industry="Computer Software")); check("lending software ok", not r["dq"])
r = fitgate.score_live(dict(fs, Industry="Insurance")); check("insurer still disqualified", r["dq"])
r = fitgate.score_live(dict(fs, Name="Smith & Co CPAs")); check("CPA firm still disqualified", r["dq"])
r = fitgate.score_live(dict(fs, Name="Harbor Wealth Partners")); check("wealth manager still disqualified", r["dq"])
r = fitgate.score_live(dict(fs, Name="Acme Accounting")); check("accounting firm still disqualified", r["dq"])
r = fitgate.score_live(dict(fs, Clay_Industry_Category__c="Professional Services")); check("fin services + professional services stays disqualified", r["dq"])
r = fitgate.score_live(dict(base, Industry_Category__c="Investment & Asset Management", Clay_Industry_Category__c=None)); check("investment & asset management still disqualified", r["dq"])
r = fitgate.score_live(dict(fs, Name="Campfire Finance")); check("competitor in fin services disqualified", "competitor" in r["dq"])
r = fitgate.score_live(base, {"title": "Job post: CFO, double points"}); check("double-points CFO job post = 50", r["fin"] == 50 and r["double"] and "double points" in r["signals"][0])
r = fitgate.score_live(base, {"title": "Job post: Corporate Controller, double points"}); check("double-points controller job post = 40", r["fin"] == 40)
r = fitgate.score_live(base, {"title": "Job post: Head of Finance"}); check("head of finance = 25", r["fin"] == 25 and r["signals"][0].startswith("finance job post"))
r = fitgate.score_live(base, {"title": "Job post: Head of Accounting / Controller"}); check("head of accounting/controller = 20", r["fin"] == 20)
r = fitgate.score_live(base, {"title": "Job post: VP, Finance"}); check("VP, Finance = 25", r["fin"] == 25)
r = fitgate.score_live(dict(base, Clay_Employee_Count__c=None), {"title": "Job post: CFO, double points"}); check("double points: unknown size gets benefit of doubt", r["strong_icp"])
r = fitgate.score_live(dict(base, Clay_Employee_Count__c=None), {"title": "Job post: CFO"}); check("single points: unknown size not strong", not r["strong_icp"])
r = fitgate.score_live(dict(base, Clay_Employee_Count__c=20), {"title": "Job post: CFO, double points"}); check("double points: <50 emp still not strong", not r["strong_icp"])
c.feed_idx = {"id": {"001000000000020AAA": {"title": "Job post: CFO, double points"}, "001000000000021AAA": {"title": "Job post: CFO"},
                     "001000000000022AAA": {"title": "Chief Financial Officer"}}, "dom": {}, "name": {}}
d, info = c.evaluate(dict(base, Id="001000000000020AAA", OwnerId=claimer.JH)); check("evaluate: double-points feed claims with priority -1", d == "claim" and info["priority"] == -1)
d, info = c.evaluate(dict(base, Id="001000000000021AAA", OwnerId=claimer.JH)); check("evaluate: single feed claims priority 0", d == "claim" and info["priority"] == 0)
d, info = c.evaluate(dict(fs, Id="001000000000022AAA", OwnerId=claimer.JH)); check("evaluate: financial services + new CFO claims", d == "claim")
c.feed_idx = {"id": {}, "dom": {}, "name": {}}
c.allow = {"001000000000023AAA": {"score": 90, "reason": "x"}}
check("evaluate: allowlisted financial services claims", c.evaluate(dict(fs, Id="001000000000023AAA", OwnerId=claimer.JH))[0] == "claim")
check("evaluate: allowlisted bank still skipped", c.evaluate(dict(fs, Id="001000000000023AAA", OwnerId=claimer.JH, Industry="Banking"))[0] == "skip")
# fit-only path
good = dict(base, Clay_ICP_Status__c=None, Latest_Funding_Stage__c="Series B", Tech_Stack__c="Stripe, HubSpot", Owner_Last_Updated__c=None)
now = claimer.now_utc(); iso = lambda t: t.strftime("%Y-%m-%dT%H:%M:%S.000+0000")
arr = lambda **kw: {**good, "Id": "001000000000030AAA", "OwnerId": claimer.JH, "Owner_Last_Updated__c": iso(now - _dt.timedelta(hours=2)), **kw}
c.fit_since = now - _dt.timedelta(days=1)
d, info = c.evaluate(arr()); check("fit-only: really good fit new arrival claims", d == "claim" and info["kind"] == "fit")
d, info = c.evaluate(arr(Clay_Employee_Count__c=4000)); check("fit-only: 4000 employees still claims (enterprise)", d == "claim")
d, info = c.evaluate(arr(Industry_Category__c="Financial Services", Clay_Industry_Category__c="Financial Services", Industry="Financial Services")); check("fit-only: financial services claims", d == "claim")
d, info = c.evaluate(arr(Latest_Funding_Stage__c=None)); check("fit-only: 1 marker not enough (mediocre)", d != "claim")
d, info = c.evaluate(arr(Legacy_ERP__c="NetSuite")); check("fit-only: NetSuite shop not claimed", d != "claim")
d, info = c.evaluate(arr(Latest_Funding_Stage__c="Merger / Acquisition", Strategic_Priority__c="\U0001F525 High")); check("fit-only: acquired not claimed", d != "claim")
d, info = c.evaluate(arr(Clay_Employee_Count__c=None)); check("fit-only: unknown size not claimed", d != "claim")
d, info = c.evaluate(arr(BillingCountry="Germany")); check("fit-only: non US/CA/AU not claimed", d != "claim")
d, info = c.evaluate(arr(Rillet_Segment__c="Core")); check("fit-only: Core before Jan 4 skipped", d == "skip")
d, info = c.evaluate(arr(Rillet_Segment__c="Non Core")); check("fit-only: Non Core skipped", d == "skip")
d, info = c.evaluate(arr(Owner_Last_Updated__c=iso(c.fit_since - _dt.timedelta(minutes=5)))); check("fit-only: arrived before go-live not claimed", d != "claim")
c.fit_since = now - _dt.timedelta(days=30)
d, info = c.evaluate(arr(Owner_Last_Updated__c=iso(now - _dt.timedelta(days=8)))); check("fit-only: arrived 8 days ago not claimed", d != "claim")
d, info = c.evaluate(arr(Owner_Last_Updated__c=None, CreatedDate=iso(now - _dt.timedelta(minutes=3)))); check("fit-only: newly created pool account counts as arrival", d == "claim")
c.allow = {"001000000000030AAA": {"score": 77, "reason": "y"}}
d, info = c.evaluate(arr()); check("fit-only: allowlisted below threshold but really good new arrival claims", d == "claim" and info["kind"] == "fit")
c.allow = {}
class _DupSF:
    def query(self, q): return [{"Id": "001000000000099AAA", "OwnerId": "005x", "Owner": {"Name": "Other Rep"}}]
c.sf = _DupSF(); c.dup_cache = {}
d, info = c.evaluate(arr()); check("duplicate owned by another rep skipped", d == "skip" and "Other Rep" in info["reason"])
c.sf = _NoDupSF(); c.dup_cache = {}
import tempfile as _tf
fp = os.path.join(_tf.mkdtemp(), "since.json"); t1 = claimer.load_fit_since(fp); import time as _t; _t.sleep(1.1); t2 = claimer.load_fit_since(fp)
check("fit-only go-live time persists across restarts", t1 == t2)
print("%d/%d passed" % (sum(1 for _, x in cases if x), len(cases)))
sys.exit(0 if all(x for _, x in cases) else 1)
