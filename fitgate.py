"""Fit scoring for Caitlin's pool claimer (Rillet BDR deck rubric).

Score = ICP fit (0-60) + finance trigger (0-25, doubled to 0-50 for "double points" job posts) + funding trigger (0-15).
Tier 5 (top tier) = 85+.

Good industries (Jan 1, 2027): software, SaaS, AI, software-led (fintech etc.) and financial services.
Financial services still excludes accounting firms, banks, insurers and wealth managers.
Company size is never a disqualifier (Caitlin is on the enterprise team).
"""
import re

SOFTWARE = {"software", "saas", "ai", "data infrastructure"}
SOFTWARE_LED = {"fintech & payments", "digital health & health tech", "e-commerce, marketplaces, d2c"}
FIN_SERVICES = {"financial services"}
ACCOUNTANCY_LIKE = {"professional services", "investment & asset management"}
# Financial-services companies that are still not a fit: accounting/tax firms, banks, insurers, wealth managers.
FS_BAD_INDUSTRY = re.compile(r"\b(bank|banking|insurance|accounting|investment banking)\b", re.I)
FS_BAD_NAME = re.compile(r"\b(banks?|banc|bancorp|bancshares|credit unions?|savings|insurance|insurers?|assurance|underwriters?|"
                         r"cpas?|accounting|accountants?|bookkeeping|tax|taxes|audit|auditors?|wealth|llp|fcu|ccu|federal credit|"
                         r"mortgages?|loans?|lending|lenders?|bancorp\w*|title|escrow|pensions?|annuit\w*|retirement|pawn|payday|"
                         r"equipment finance|consumer finance|finance corp\w*|finance company|factors)\b", re.I)
FS_BAD_DOMAIN = re.compile(r"bank|mortgage|lending|loan|insur|creditunion|fcu\.|ccu\.", re.I)
# Financial-services accounts also need a Salesforce Industry that reads as finance or software/tech (or the software flag);
# this drops lenders, title, real estate, health insurers and asset managers filed under other industries, and
# "Finance", which in this org is almost only banks, credit unions and lenders.
FS_OK_INDUSTRY = {"financial services", "computer software", "software", "information technology and services",
                  "information technology & services", "internet", "financial technology", "fintech"}
FIN_TOP = re.compile(r"chief financial|\bcfo\b|\bvp\b.*financ|v\.p\..*financ|vice president.*financ|chief accounting|head of finance|finance lead\b", re.I)
FIN_MID = re.compile(r"controller|comptroller|head of accounting|director of (finance|accounting)|finance director|accounting director", re.I)
DOUBLE = re.compile(r"double points", re.I)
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
    if any(c in FIN_SERVICES for c in cats) and not any(c in ACCOUNTANCY_LIKE for c in cats): return "financial_services", cats
    if rec.get("Is_Software_Tech__c") is True and not cats: return "software", ["Is_Software_Tech"]
    if cats: return "non_software", cats
    ind = _s(rec.get("Industry")).lower()
    if ind == "software": return "software", ["Industry=Software"]
    return "unknown", cats

def fs_unsuitable(rec):
    """Reason a financial-services account is still not a fit (accounting firm, bank, insurer, wealth manager), else ''."""
    ind = _s(rec.get("Industry"))
    if FS_BAD_INDUSTRY.search(ind): return "industry " + ind
    if ind.lower() not in FS_OK_INDUSTRY and rec.get("Is_Software_Tech__c") is not True:
        return "industry %s is not finance or software" % (ind or "blank")
    m = FS_BAD_NAME.search(_s(rec.get("Name")))
    if m: return "name suggests %s" % m.group(0).lower()
    for f in ("Domain__c", "Website"):
        m = FS_BAD_DOMAIN.search(_s(rec.get(f)))
        if m: return "domain suggests %s" % m.group(0).lower().strip(".")
    return ""

def finance_points(title):
    """(points, is_double) for a feed title such as 'Chief Financial Officer' or 'Job post: CFO, double points'."""
    t = title or ""
    base = 25 if FIN_TOP.search(t) else 20 if FIN_MID.search(t) else 12
    dbl = bool(DOUBLE.search(t))
    return (base * 2 if dbl else base), dbl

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
    elif ic == "financial_services":
        bad = fs_unsuitable(rec)
        if bad: dq.append("financial services but " + bad)
        else: icp += 20; why.append("financial services")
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

    fin, double = 0, False
    if feed:
        title = feed.get("title") or ""
        fin, double = finance_points(title)
        kind = "finance job post" if title.lower().startswith("job post") else "new finance leader"
        sig.insert(0, "%s: %s (%s)%s" % (kind, feed.get("person") or "-", title or "?",
                                          " [double points: mentions AI/ERP/implementation]" if double else ""))

    good_industry = ic in ("software", "software_led", "financial_services")
    size_ok = (emp is not None and emp >= 50) or (double and emp is None)   # double-points job posts: unknown size gets the benefit of the doubt
    strong_icp = (not dq) and (not soft) and good_industry and size_ok and cc in ("US", "CA/AU", "UK")
    total = icp + fin + fund
    return {"score": total, "icp": icp, "fin": fin, "fund": fund, "double": double, "strong_icp": strong_icp,
            "dq": dq, "soft": soft, "signals": sig, "why": why, "employees": emp, "country": cname, "country_class": cc,
            "industry": ic, "netsuite": "netsuite" in erp}

FIT_FUNDING = re.compile(r"series\s*[a-e]\b|series b/c|growth", re.I)
MODERN_STACK = ("stripe", "ramp", "brex", "chargebee")

def fit_markers(rec):
    """Size-neutral positive fit markers from Salesforce fields."""
    m = []
    if _s(rec.get("Clay_ICP_Status__c")) == "Qualified": m.append("Clay ICP Qualified")
    erp = _text(rec, ("Clay_Flagged_ERP__c", "Legacy_ERP__c", "Tech_Stack__c", "Tech_Stack_Enrichment__c", "Tech_Stack_Other__c"))
    if re.search(r"quickbooks|\bqbo\b|xero|spreadsheet|excel", erp): m.append("on QuickBooks/Xero/spreadsheets")
    stage = _s(rec.get("Latest_Funding_Stage__c"))
    if FIT_FUNDING.search(stage): m.append("VC-backed (%s)" % stage)
    pr = _s(rec.get("Strategic_Priority__c"))
    if "Tiger" in pr or "High" in pr: m.append("priority " + pr)
    if rec.get("Multi_Entity__c"): m.append("multi-entity")
    stack = _text(rec, ("Tech_Stack__c", "Tech_Stack_Enrichment__c", "FinTech_Stack_Billing__c", "FinTech_Stack_Credit_Card__c", "FinTech_Stack_CRM__c", "FinTech_Stack_Rimbursements__c"))
    hits = [k for k in MODERN_STACK if k in stack]
    if hits: m.append("modern finance stack (%s)" % ", ".join(hits))
    return m

def really_good_fit(rec, live=None, min_markers=2):
    """Strict 'really good fit' for the fit-only path (no finance signal needed). Returns (ok, reasons).
    Needs: strong ICP (good industry, 50+ employees known, no disqualifier or Salesforce conflict), US/Canada/Australia HQ,
    not on NetSuite, not acquired, and at least min_markers size-neutral fit markers. Company size never counts against it."""
    live = live or score_live(rec)
    if not live["strong_icp"] or live["employees"] is None: return False, ["not a strong ICP fit"]
    if live["country_class"] not in ("US", "CA/AU"): return False, ["HQ not US/Canada/Australia"]
    if live["netsuite"]: return False, ["on NetSuite"]
    stage = _s(rec.get("Latest_Funding_Stage__c")).lower()
    if "merger" in stage or "acquisition" in stage or "ipo" in stage: return False, ["funding stage " + stage]
    m = fit_markers(rec)
    if len(m) < min_markers: return False, ["only %d fit marker(s)%s" % (len(m), (": " + ", ".join(m)) if m else "")]
    return True, m

def hard_dq(rec):
    """Disqualifiers applied even to allowlisted accounts (live Salesforce data)."""
    return score_live(rec)["dq"]
