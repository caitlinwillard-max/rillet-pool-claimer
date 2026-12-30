"""Fit scoring for Caitlin's pool claimer (Rillet BDR deck rubric).

Score = ICP fit (0-60) + new-finance-leader trigger (0-25) + funding trigger (0-15) = 0-100.
Tier 5 (top tier) = 85+.
"""
import re

SOFTWARE = {"software", "saas", "ai", "data infrastructure"}
SOFTWARE_LED = {"fintech & payments", "digital health & health tech", "e-commerce, marketplaces, d2c"}
ACCOUNTANCY_LIKE = {"professional services", "financial services", "investment & asset management"}
COMPETITORS = re.compile(r"\b(campfire|dualentry|dual entry|acumatica)\b", re.I)

US = {"united states", "usa", "us", "u.s.", "u.s.a.", "united states of america", "america"}
CA_AU = {"canada", "ca", "australia", "au"}
UK = {"united kingdom", "uk", "u.k.", "gb", "great britain", "england", "scotland", "wales", "northern ireland"}
IE = {"ireland", "ie"}

def _s(v):
    return (v or "").strip() if isinstance(v, str) else ("" if v is None else str(v))

def country_class(rec):
    for f in ("BillingCountry", "HQ_Country__c", "Clay_HQ_Country__c", "ShippingCountry"):
        c = _s(rec.get(f)).lower().strip(" .")
        if not c: continue
        if c in US or c.startswith("united states"): return "US", c
        if c in CA_AU: return "CA/AU", c
        if c in UK: return "UK", c
        if c in IE: return "IE", c
        return "OTHER", c
    return "UNKNOWN", ""

def employees(rec):
    for f in ("Clay_Employee_Count__c", "NumberOfEmployees"):
        v = rec.get(f)
        if isinstance(v, (int, float)) and v > 0: return int(v)
    return None

def industry_class(rec):
    cats = [_s(rec.get(f)).lower() for f in ("Industry_Category__c", "Clay_Industry_Category__c", "Industry_Final__c")]
    cats = [c for c in cats if c and c not in ("unknown", "other", "n/a", "none", "-")]
    if any(c in SOFTWARE for c in cats): return "software", cats
    if any(c in SOFTWARE_LED for c in cats): return "software_led", cats
    if rec.get("Is_Software_Tech__c") is True and not cats: return "software", ["Is_Software_Tech"]
    if cats: return "non_software", cats
    ind = _s(rec.get("Industry")).lower()
    if ind == "software": return "software", ["Industry=Software"]
    return "unknown", cats

def _text(rec, fields):
    return " ".join(_s(rec.get(f)) for f in fields).lower()

def score_live(rec, feed=None):
    """Return dict(score, icp, fin, fund, strong_icp, dq, signals, reasons)."""
    dq, sig, why, soft = [], [], [], []
    icp = 0
    typ = _s(rec.get("Type"))
    if typ and typ != "Prospect": dq.append("type " + typ)
    if rec.get("Is_Partner__c"): dq.append("partner")
    if rec.get("Public_Company__c"): dq.append("public company")
    if _s(rec.get("Qualification_Status__c")) == "Disqualified": dq.append("Disqualified")
    if _s(rec.get("Clay_ICP_Status__c")) == "Not Qualified": soft.append("Clay ICP Not Qualified")
    if _s(rec.get("Pool_Status__c")).startswith("\U0001F534"): dq.append("pool status red")
    if COMPETITORS.search(_s(rec.get("Name"))): dq.append("competitor")

    ic, cats = industry_class(rec)
    if ic == "software": icp += 25; why.append("software")
    elif ic == "software_led": icp += 20; why.append("software-led " + cats[0])
    elif ic == "non_software":
        dq.append("non-software (%s)" % ", ".join(cats)[:60])
        if any(c in ACCOUNTANCY_LIKE for c in cats): dq.append("accountancy/finance-services")

    emp = employees(rec)
    if emp is None: pass
    elif 51 <= emp <= 299: icp += 15; why.append("%d emp (sweet spot)" % emp)
    elif emp == 50 or emp >= 300: icp += 10; why.append("%d emp" % emp)
    else: soft.append("%d employees (<50)" % emp)

    cc, cname = country_class(rec)
    if cc == "US": icp += 10; why.append("US")
    elif cc in ("CA/AU", "UK"): icp += 5; why.append(cname)
    elif cc in ("OTHER", "IE"): soft.append("HQ " + cname)

    erp = _text(rec, ("Clay_Flagged_ERP__c", "Legacy_ERP__c", "Tech_Stack__c", "Tech_Stack_Enrichment__c", "Tech_Stack_Other__c"))
    if re.search(r"quickbooks|\bqbo\b|xero|spreadsheet|excel", erp): icp += 10; sig.append("QuickBooks/Xero/spreadsheets"); why.append("QBO/Xero")
    elif "intacct" in erp: icp += 3
    if "netsuite" in erp: icp -= 5; why.append("on NetSuite (-5)")

    stage = _s(rec.get("Latest_Funding_Stage__c")).lower()
    fund = 0
    if re.search(r"series\s*[ab]\b", stage):
        icp += 5; fund = 10; sig.append("Series A/B"); why.append(stage.title())
    elif re.search(r"series\s*[c-h]\b", stage): icp += 2
    if "private equity" in stage or stage == "pe": icp -= 3

    pr = _s(rec.get("Strategic_Priority__c"))
    if "Tiger" in pr: icp += 8; sig.append("Tiger")
    elif "High" in pr: icp += 6; sig.append("Hot")
    elif "Med" in pr: icp += 4; sig.append("Medium")

    if _s(rec.get("Clay_ICP_Status__c")) == "Qualified": icp += 3; sig.append("Clay ICP Qualified")

    stack = _text(rec, ("Tech_Stack__c", "Tech_Stack_Enrichment__c", "FinTech_Stack_Billing__c", "FinTech_Stack_Credit_Card__c", "FinTech_Stack_CRM__c", "FinTech_Stack_Rimbursements__c"))
    icp += min(5, 2 * sum(1 for k in ("stripe", "ramp", "brex", "hubspot", "chargebee") if k in stack))
    if rec.get("Multi_Entity__c"): icp += 3; why.append("multi-entity")
    icp = max(0, min(60, icp))

    fin = 0
    if feed:
        t = (feed.get("title") or "").lower()
        if re.search(r"chief financial|\bcfo\b|vp.*financ|vice president.*financ|chief accounting", t): fin = 25
        elif re.search(r"controller|head of (finance|accounting)|director of (finance|accounting)|finance director", t): fin = 20
        else: fin = 12
        sig.insert(0, "new finance leader: %s (%s)" % (feed.get("person") or "?", feed.get("title") or "?"))

    strong_icp = (not dq) and (not soft) and ic in ("software", "software_led") and emp is not None and emp >= 50 and cc in ("US", "CA/AU", "UK")
    total = icp + fin + fund
    return {"score": total, "icp": icp, "fin": fin, "fund": fund, "strong_icp": strong_icp,
            "dq": dq, "soft": soft, "signals": sig, "why": why, "employees": emp, "country": cname, "industry": ic}

def hard_dq(rec):
    """Disqualifiers applied even to allowlisted accounts (live Salesforce data)."""
    return score_live(rec)["dq"]
