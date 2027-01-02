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
print("%d/%d passed" % (sum(1 for _, x in cases if x), len(cases)))
sys.exit(0 if all(x for _, x in cases) else 1)
