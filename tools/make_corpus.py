#!/usr/bin/env python3
"""Seeded generator for the synthetic test corpus in samples/ and samples/truth.json.

Everything is invented. No real company, person or document is used. The same
seed always produces the same files. Stdlib only.

Truth is defined by intent, never by a similarity measurement: every file
carries a doc_id, and two files belong to one truth group exactly when they
share a doc_id. Edits are applied by rule (typos, header and footer,
section reorder, sentence paraphrase) and are not tuned to any threshold.

Run from the case folder:  python tools/make_corpus.py
"""
import hashlib
import io
import json
import os
import random
import shutil
import sys
import zipfile
from datetime import datetime, timezone

SEED = 20261127
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
OUT = os.path.join(ROOT, "samples")

# --------------------------------------------------------------------------
# Vocabulary. Semicolon separated lists keep this file short.
# --------------------------------------------------------------------------


def L(s):
    return [x.strip() for x in s.split(";") if x.strip()]


TOPICS = {
    "remote_work": dict(
        folder="hr",
        titles=L("Remote Work Policy;Working From Home Guidelines;Hybrid Work Arrangement Rules"),
        headings=L("Purpose and scope;Eligibility;Equipment and security;Working hours and availability;Review and exceptions"),
        actors=L("the employee;the line manager;the team lead;the IT desk;the HR partner;the office coordinator"),
        actions=L("submit a written request;confirm the weekly schedule;return the loaned equipment;report any lost device;update the home office checklist;complete the security briefing;log the agreed hours"),
        objects=L("remote work agreement;equipment inventory form;weekly availability calendar;home network checklist;security acknowledgement;ergonomics assessment"),
        tools=L("the HR portal;the shared calendar;the ticketing system;the company VPN;the intranet form"),
        conds=L("the role needs regular on-site meetings;the home connection is unstable;the manager has not approved the schedule;the equipment has not been returned;a security incident is open"),
    ),
    "vpn_setup": dict(
        folder="it",
        titles=L("VPN Setup Guide;Secure Remote Access Handbook;Device Connection Procedure"),
        headings=L("Before you start;Installing the client;Signing in and verifying;Troubleshooting common faults;Getting help"),
        actors=L("the user;the service desk;the network engineer;the security analyst;the device owner;the administrator"),
        actions=L("install the client;restart the tunnel;rotate the access token;register the device;check the certificate;clear the cached profile;collect the connection log"),
        objects=L("client package;device certificate;access profile;connection log;recovery token;firewall rule"),
        tools=L("the self-service portal;the endpoint manager;the diagnostics page;the monitoring dashboard;the support chat"),
        conds=L("the certificate has expired;the client reports a handshake error;the device is not enrolled;the token was rotated this week;the network blocks outbound traffic"),
    ),
    "expenses": dict(
        folder="finance",
        titles=L("Expense Reimbursement Procedure;Travel and Expense Policy;Claims and Receipts Guide"),
        headings=L("Who can claim;What can be claimed;Receipts and evidence;Approval and payment;Disputes and corrections"),
        actors=L("the claimant;the approving manager;the finance clerk;the budget owner;the auditor;the travel coordinator"),
        actions=L("attach the original receipt;itemise the claim;obtain the manager signature;convert the foreign amount;flag the personal portion;submit the monthly summary;correct the cost centre"),
        objects=L("expense report;mileage log;hotel invoice;meal receipt;advance request;reimbursement form"),
        tools=L("the expense system;the finance inbox;the approval queue;the payroll calendar;the receipt scanner"),
        conds=L("the amount exceeds the approved limit;the receipt is missing;the trip was not pre-approved;the claim is older than the cutoff;the card statement does not match"),
    ),
    "refunds": dict(
        folder="support",
        titles=L("Customer Refund Handling;Returns and Refunds Policy;Order Cancellation Playbook"),
        headings=L("When a refund applies;How to process a refund;Partial and goodwill refunds;Escalation rules;Records and reporting"),
        actors=L("the support agent;the shift supervisor;the billing specialist;the customer;the warehouse team;the quality lead"),
        actions=L("verify the order number;issue the credit;notify the customer by email;inspect the returned item;record the reason code;escalate the case;close the ticket"),
        objects=L("return request;credit note;order record;shipping label;refund ticket;customer message"),
        tools=L("the helpdesk;the billing console;the order database;the returns portal;the weekly report"),
        conds=L("the item arrived damaged;the request is outside the return window;the payment was split;the customer disputes the charge;stock cannot be restored"),
    ),
    "incident": dict(
        folder="it",
        titles=L("Incident Postmortem Process;Outage Review Template;Blameless Review Guide"),
        headings=L("Summary of the incident;Timeline and detection;Root cause analysis;Impact on customers;Follow-up actions"),
        actors=L("the on-call engineer;the incident lead;the service owner;the communications lead;the reviewer;the platform team"),
        actions=L("write the timeline;list the contributing factors;measure the customer impact;assign an owner to each action;publish the summary;schedule the review meeting;update the runbook"),
        objects=L("postmortem document;alert rule;runbook page;status update;action item;dashboard link"),
        tools=L("the incident tracker;the status page;the chat channel;the metrics dashboard;the document repository"),
        conds=L("the outage lasted longer than an hour;customer data may be affected;the alert fired late;the same fault happened before;a manual workaround was used"),
    ),
    "retention": dict(
        folder="legal",
        titles=L("Data Retention Schedule;Records Management Policy;Archive and Disposal Rules"),
        headings=L("Scope of the schedule;Retention periods;Legal holds;Secure disposal;Roles and audit"),
        actors=L("the records officer;the data owner;the legal counsel;the system administrator;the department head;the compliance analyst"),
        actions=L("classify the record;apply the retention label;suspend the disposal job;approve the destruction list;log the disposal date;review the schedule;transfer the file to cold storage"),
        objects=L("retention label;disposal certificate;legal hold notice;archive index;records inventory;backup set"),
        tools=L("the records system;the archive vault;the compliance register;the document store;the audit log"),
        conds=L("a legal hold is active;the retention period has ended;the record is shared with a vendor;the format is obsolete;an audit is pending"),
    ),
    "onboarding": dict(
        folder="hr",
        titles=L("New Starter Onboarding Checklist;First Week Guide;Employee Induction Plan"),
        headings=L("Before the first day;Day one;Accounts and access;Training in the first month;Check-ins and feedback"),
        actors=L("the new starter;the buddy;the hiring manager;the HR coordinator;the facilities team;the IT technician"),
        actions=L("collect the access badge;set up the laptop;introduce the team;share the reading list;book the induction sessions;sign the policy acknowledgements;schedule the thirty day review"),
        objects=L("welcome pack;access request;training plan;equipment list;induction agenda;feedback form"),
        tools=L("the onboarding portal;the learning platform;the team wiki;the calendar invite;the service catalogue"),
        conds=L("the start date changes;the laptop has not arrived;the manager is travelling;the role needs special access;the training seats are full"),
    ),
    "planning_notes": dict(
        folder="product",
        titles=L("Quarterly Planning Notes;Product Roadmap Discussion;Sprint Review Minutes"),
        headings=L("Attendees and goals;Decisions made;Open questions;Risks and dependencies;Next steps"),
        actors=L("the product owner;the design lead;the engineering manager;the analyst;the support representative;the QA lead"),
        actions=L("draft the specification;estimate the effort;prepare the demo;collect customer feedback;review the metrics;prioritise the backlog;confirm the release date"),
        objects=L("roadmap item;user story;release checklist;test plan;research summary;launch note"),
        tools=L("the planning board;the shared document;the metrics report;the demo environment;the team chat"),
        conds=L("the scope grows;a dependency slips;customer feedback disagrees;capacity drops;the budget is frozen"),
    ),
}

ORGS = L("Northwind Logistics;Harbor Point Health;Cedar Ridge Software;Bluebird Analytics;Maple Court Services;Alder Street Media;Granite Peak Energy;Silverleaf Retail;Lakeside Dynamics;Copperfield Labs")
TIMES = L("within two business days;by the end of the week;before the monthly close;within five working days;at the next scheduled review;before the end of the quarter;within one working day;by the following Monday")
UNITS = L("days;weeks;months;hours")
FIRST = L("Alex;Priya;Jordan;Mei;Samir;Elena;Tomas;Nadia;Chris;Aiko")
LAST = L("Morgan;Patel;Ibarra;Lindqvist;Okafor;Brandt;Navarro;Ishikawa;Doyle;Haddad")
DATES = L("2026-01-12;2026-02-03;2026-02-27;2026-03-18;2026-04-09;2026-05-21;2026-06-30;2026-07-14")
TEAMS = L("the policy office;the operations desk;the records team;the people team;the service desk")

# Sentence frames. {A} = capitalised actor, {a} / {b} actors, {act} action,
# {obj} / {obj2} objects, {tool}, {cond}. Value slots: {time}, {n}, {unit}, {org}.
FRAMES = [
    "{A} must {act} using {tool} {time}.",
    "Every {obj} has to be reviewed by {b} before it is filed.",
    "If {cond}, {a} should {act} and tell {b} at once.",
    "The {obj} stays valid for {n} {unit} and can be renewed by {a}.",
    "{A} may {act} without further approval as long as {b} is informed.",
    "Requests that arrive late are handled {time} by {a}.",
    "{Org} keeps every {obj} for {n} {unit} and stores it in {tool}.",
    "Where {cond}, the {obj} must be checked again by {b}.",
    "{A} is responsible for the {obj} and must {act} {time}.",
    "A copy of the {obj} goes to {b} through {tool}.",
    "When {cond}, {a} will {act} and record the outcome in {tool}.",
    "No {obj} is accepted unless {a} has confirmed the {obj2}.",
    "{A} should not {act} until the {obj} has been approved by {b}.",
    "The {obj2} is updated {time} and shared with {a}.",
    "{Org} expects {a} to {act} and to keep the {obj} up to date.",
    "Questions about the {obj} go to {a}, who will answer {time}.",
    "In most cases {a} can {act}; otherwise {b} decides.",
    "Each {obj} older than {n} {unit} is archived in {tool}.",
    "Any change to the {obj} needs a note from {a} and a second check by {b}.",
    "If {cond}, the {obj2} is put on hold until {b} signs it off.",
]
BULLETS = [
    "{act} in {tool}",
    "{obj} signed by {a}",
    "Keep the {obj} for {n} {unit}",
    "Check the {obj2} {time}",
    "{A} confirms the {obj}",
    "Report problems to {b}",
]

HEADERS = [
    "Confidential. Internal use only. Last reviewed by {name} on {date}.",
    "Draft for review. Do not share outside the company. Owner: {name}, {date}.",
    "Controlled copy. Printed versions may be out of date. Reviewed {date} by {name}.",
]
FOOTERS = [
    "Copyright {org}. All rights reserved. Questions about this document go to {team}.",
    "Document owner: {name}. Next review due {date}. Send corrections to {team}.",
    "This page was generated from the shared policy library of {org}. Contact {team} for changes.",
]


def cap(s):
    return s[:1].upper() + s[1:]


class Vals:
    """Value slots, drawn from their own RNG so a sibling document can keep the
    sentence structure and change only organisation, numbers and times."""

    def __init__(self, rng):
        self.rng = rng
        self.org = rng.choice(ORGS)

    def draw(self):
        r = self.rng
        return dict(time=r.choice(TIMES), n=r.choice([2, 3, 5, 7, 10, 14, 30, 60, 90]),
                    unit=r.choice(UNITS), org=self.org, Org=self.org)


def sentence(topic, srng, vals):
    t = TOPICS[topic]
    frame = srng.choice(FRAMES)
    a, b = srng.sample(t["actors"], 2)
    o1, o2 = srng.sample(t["objects"], 2)
    slots = dict(a=a, b=b, A=cap(a), act=srng.choice(t["actions"]), obj=o1, obj2=o2,
                 tool=srng.choice(t["tools"]), cond=srng.choice(t["conds"]))
    slots.update(vals.draw())
    return frame.format(**slots)


def bullet(topic, srng, vals):
    t = TOPICS[topic]
    frame = srng.choice(BULLETS)
    a, b = srng.sample(t["actors"], 2)
    o1, o2 = srng.sample(t["objects"], 2)
    slots = dict(a=a, b=b, A=cap(a), act=srng.choice(t["actions"]), obj=o1, obj2=o2,
                 tool=srng.choice(t["tools"]), cond=srng.choice(t["conds"]))
    slots.update(vals.draw())
    return cap(frame.format(**slots))


def make_doc(topic, struct_seed, value_seed, link_id):
    """A structured document: title, sections [{heading, paras, bullets}], link."""
    srng = random.Random(struct_seed)
    vals = Vals(random.Random(value_seed))
    t = TOPICS[topic]
    title = srng.choice(t["titles"]) + " - " + vals.org
    sections = []
    for h in t["headings"]:
        paras = []
        for _ in range(srng.choice([1, 2])):
            paras.append(" ".join(sentence(topic, srng, vals) for _ in range(srng.choice([3, 4]))))
        bl = [bullet(topic, srng, vals) for _ in range(3)]
        sections.append(dict(heading=h, paras=paras, bullets=bl))
    # Top up to a stable 250-450 word range by adding paragraphs to early sections.
    doc = dict(title=title, sections=sections, link=("the policy library", "https://docs.example.test/library/%s" % link_id))
    i = 0
    while words_in(doc) < 250:
        doc["sections"][i % len(sections)]["paras"].append(
            " ".join(sentence(topic, srng, vals) for _ in range(3)))
        i += 1
    return doc


def words_in(doc):
    return len(plain_text(doc).split())


# --------------------------------------------------------------------------
# Renderers. All formats carry the same words; markup differs.
# --------------------------------------------------------------------------


def plain_text(doc):
    out = [doc["title"], ""]
    for s in doc["sections"]:
        out.append(s["heading"])
        out.extend(s["paras"])
        out.extend("- " + b for b in s["bullets"])
        out.append("")
    out.append("See %s." % doc["link"][0])
    return "\n".join(out) + "\n"


def to_txt(doc):
    return plain_text(doc)


def to_md(doc):
    out = ["# " + doc["title"], ""]
    for s in doc["sections"]:
        out.append("## " + s["heading"])
        out.append("")
        for p in s["paras"]:
            out.append(p)
            out.append("")
        for b in s["bullets"]:
            out.append("* " + b)
        out.append("")
    out.append("See [%s](%s)." % tuple(doc["link"]))
    return "\n".join(out) + "\n"


def esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def to_html(doc):
    out = ['<!doctype html>', '<html lang="en">', '<head>', '<meta charset="utf-8">',
           '<title>%s</title>' % esc(doc["title"]),
           '<style>body{font-family:sans-serif;max-width:40em}</style>',
           '<script>var tracking = "this script text must be ignored";</script>',
           '</head>', '<body>', '<!-- generated for the test corpus -->',
           '<h1>%s</h1>' % esc(doc["title"])]
    for s in doc["sections"]:
        out.append('<h2>%s</h2>' % esc(s["heading"]))
        for p in s["paras"]:
            out.append('<p>%s</p>' % esc(p))
        out.append('<ul>')
        for b in s["bullets"]:
            out.append('  <li>%s</li>' % esc(b))
        out.append('</ul>')
    out.append('<p>See <a href="%s">%s</a>.</p>' % (doc["link"][1], esc(doc["link"][0])))
    out.extend(['</body>', '</html>'])
    return "\n".join(out) + "\n"


RENDER = {"txt": to_txt, "md": to_md, "html": to_html}


def faq_data(topic, srng, vrng, n=8):
    t = TOPICS[topic]
    vals = Vals(vrng)
    items = []
    for _ in range(n):
        act = srng.choice(t["actions"])
        q = "How do I %s?" % act
        a = " ".join(sentence(topic, srng, vals) for _ in range(srng.choice([2, 3])))
        items.append({"question": q, "answer": a})
    return {"title": "Frequently asked questions - " + vals.org, "items": items}


# --------------------------------------------------------------------------
# Edits. Applied to the structured document, by rule, with no knowledge of any
# similarity threshold.
# --------------------------------------------------------------------------


def typo_word(w, rng):
    kind = rng.choice(["swap", "drop", "double"])
    i = rng.randrange(1, len(w) - 2)
    if kind == "swap":
        return w[:i] + w[i + 1] + w[i] + w[i + 2:]
    if kind == "drop":
        return w[:i] + w[i + 1:]
    return w[:i] + w[i] + w[i:]


def with_typos(doc, count, rng):
    d = json.loads(json.dumps(doc))
    paras = [(si, pi) for si, s in enumerate(d["sections"]) for pi in range(len(s["paras"]))]
    done = 0
    guard = 0
    while done < count and guard < 500:
        guard += 1
        si, pi = rng.choice(paras)
        words = d["sections"][si]["paras"][pi].split(" ")
        cand = [i for i, w in enumerate(words) if len(w) >= 6 and w.isalpha()]
        if not cand:
            continue
        i = rng.choice(cand)
        new = typo_word(words[i], rng)
        if new != words[i]:
            words[i] = new
            d["sections"][si]["paras"][pi] = " ".join(words)
            done += 1
    return d


def add_header(doc, rng):
    d = json.loads(json.dumps(doc))
    d["header"] = rng.choice(HEADERS).format(name=rng.choice(FIRST) + " " + rng.choice(LAST), date=rng.choice(DATES))
    return d


def add_footer(doc, rng):
    d = json.loads(json.dumps(doc))
    d["footer"] = rng.choice(FOOTERS).format(name=rng.choice(FIRST) + " " + rng.choice(LAST), date=rng.choice(DATES),
                                             org=rng.choice(ORGS), team=rng.choice(TEAMS))
    return d


def swap_sections(doc, rng):
    d = json.loads(json.dumps(doc))
    i, j = rng.sample(range(len(d["sections"])), 2)
    d["sections"][i], d["sections"][j] = d["sections"][j], d["sections"][i]
    return d


def paraphrase(doc, topic, count, rng):
    d = json.loads(json.dumps(doc))
    vals = Vals(random.Random(rng.random()))
    srng = random.Random(rng.random())
    for _ in range(count):
        si = rng.randrange(len(d["sections"]))
        sents = d["sections"][si]["paras"][0].split(". ")
        k = rng.randrange(len(sents))
        sents[k] = sentence(topic, srng, vals).rstrip(".")
        d["sections"][si]["paras"][0] = ". ".join(sents)
    return d


def render_with_extras(doc, fmt):
    """Header and footer are plain paragraphs, rendered like body text."""
    d = json.loads(json.dumps(doc))
    if "header" in d:
        d["sections"].insert(0, dict(heading="Document control", paras=[d["header"]], bullets=[]))
    if "footer" in d:
        d["sections"].append(dict(heading="About this document", paras=[d["footer"]], bullets=[]))
    return RENDER[fmt](d)


# --------------------------------------------------------------------------
# Binary writers (stdlib only): DOCX and PDF.
# --------------------------------------------------------------------------


def lines_of(doc):
    d = json.loads(json.dumps(doc))
    if "header" in d:
        d["sections"].insert(0, dict(heading="Document control", paras=[d["header"]], bullets=[]))
    if "footer" in d:
        d["sections"].append(dict(heading="About this document", paras=[d["footer"]], bullets=[]))
    out = [d["title"]]
    for s in d["sections"]:
        out.append(s["heading"])
        out.extend(s["paras"])
        out.extend(s["bullets"])
    out.append("See %s." % d["link"][0])
    return out


def xml_esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def to_docx(doc):
    paras = "".join('<w:p><w:r><w:t xml:space="preserve">%s</w:t></w:r></w:p>' % xml_esc(t) for t in lines_of(doc))
    document = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
                + paras + '</w:body></w:document>')
    ctypes = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
              '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
              '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
              '<Default Extension="xml" ContentType="application/xml"/>'
              '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
              '</Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            '</Relationships>')
    buf = io.BytesIO()
    # Fixed timestamps so the bytes are reproducible.
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in (("[Content_Types].xml", ctypes), ("_rels/.rels", rels), ("word/document.xml", document)):
            zi = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(zi, data)
    return buf.getvalue()


def wrap(text, width=88):
    words, line, out = text.split(), "", []
    for w in words:
        if len(line) + len(w) + 1 > width and line:
            out.append(line)
            line = w
        else:
            line = (line + " " + w).strip()
    if line:
        out.append(line)
    return out


def pdf_escape(s):
    return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def to_pdf(doc):
    rows = []
    for t in lines_of(doc):
        rows.extend(wrap(t))
        rows.append("")
    per_page = 48
    pages = [rows[i:i + per_page] for i in range(0, len(rows), per_page)] or [[""]]
    objs = {}
    # 1 catalog, 2 pages, 3 font, then (page, content) pairs
    kids = []
    n = 4
    for page in pages:
        stream = "BT /F1 10 Tf 12 TL 50 760 Td\n" + "\n".join("(%s) Tj T*" % pdf_escape(r) for r in page) + "\nET"
        sb = stream.encode("latin-1")
        objs[n + 1] = b"<< /Length %d >>\nstream\n" % len(sb) + sb + b"\nendstream"
        objs[n] = ("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents %d 0 R "
                   "/Resources << /Font << /F1 3 0 R >> >> >>" % (n + 1)).encode()
        kids.append("%d 0 R" % n)
        n += 2
    objs[1] = b"<< /Type /Catalog /Pages 2 0 R >>"
    objs[2] = ("<< /Type /Pages /Kids [%s] /Count %d >>" % (" ".join(kids), len(kids))).encode()
    objs[3] = b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"
    out = bytearray(b"%PDF-1.4\n")
    offsets = {}
    for i in sorted(objs):
        offsets[i] = len(out)
        out += b"%d 0 obj\n" % i + objs[i] + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n" % (len(objs) + 1)
    out += b"0000000000 65535 f \n"
    for i in sorted(objs):
        out += b"%010d 00000 n \n" % offsets[i]
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)


# --------------------------------------------------------------------------
# The corpus plan.
# --------------------------------------------------------------------------


class Corpus:
    def __init__(self):
        self.files = {}      # relpath -> dict(bytes, mtime_ms, doc_id)
        self.docs = {}       # doc_id -> dict(kind, intensity, topic, members)
        self.rng = random.Random(SEED)
        self.base_time = int(datetime(2026, 3, 1, tzinfo=timezone.utc).timestamp() * 1000)

    def add(self, doc_id, relpath, data, kind, **meta):
        if isinstance(data, str):
            data = data.encode("utf-8")
        assert relpath not in self.files, relpath
        # Distinct, reproducible modification times (days apart).
        mtime = self.base_time + self.rng.randrange(0, 200) * 86400000 + self.rng.randrange(0, 86400) * 1000
        self.files[relpath] = dict(data=data, mtime_ms=mtime, doc_id=doc_id)
        d = self.docs.setdefault(doc_id, dict(kind=kind, members=[]))
        d["kind"] = kind
        d.update(meta)
        d["members"].append(relpath)


def build():
    c = Corpus()
    er = random.Random(SEED + 1)  # edit rng, separate from structure and values

    def base(topic, i):
        # Independent structure and values per document index i.
        return make_doc(topic, SEED * 31 + i * 7 + 1, SEED * 17 + i * 13 + 5, "d%02d" % i)

    def fp(topic, name):
        return "%s/%s" % (TOPICS[topic]["folder"], name)

    # --- exact copies ------------------------------------------------------
    d = base("remote_work", 1)
    for p in ("hr/remote-work-policy.txt", "shared/remote-work-policy (1).txt", "downloads/Copy of remote-work-policy.txt"):
        c.add("d01", p, to_txt(d), "exact", topic="remote_work")
    d = base("vpn_setup", 2)
    for p in ("it/vpn-setup-guide.md", "archive/vpn-setup-guide-old.md"):
        c.add("d02", p, to_md(d), "exact", topic="vpn_setup")
    d = base("expenses", 3)
    for p in ("finance/expense-policy.txt", "shared/expense-policy.txt", "archive/expense-policy-2025.txt", "downloads/expense-policy final.txt"):
        c.add("d03", p, to_txt(d), "exact", topic="expenses")
    d = base("refunds", 4)
    for p in ("support/refund-handling.html", "shared/refund-handling.html"):
        c.add("d04", p, to_html(d), "exact", topic="refunds")

    # --- same text, different format --------------------------------------
    d = base("incident", 5)
    c.add("d05", "it/incident-postmortem.txt", to_txt(d), "format", topic="incident")
    c.add("d05", "it/incident-postmortem.md", to_md(d), "format", topic="incident")
    c.add("d05", "archive/incident-postmortem.html", to_html(d), "format", topic="incident")
    d = base("retention", 6)
    c.add("d06", "legal/data-retention.txt", to_txt(d), "format", topic="retention")
    c.add("d06", "legal/data-retention.md", to_md(d), "format", topic="retention")
    c.add("d06", "legal/data-retention.html", to_html(d), "format", topic="retention")
    d = base("onboarding", 7)
    c.add("d07", "hr/onboarding-checklist.md", to_md(d), "format", topic="onboarding")
    c.add("d07", "shared/onboarding-checklist.html", to_html(d), "format", topic="onboarding")
    faq = faq_data("refunds", random.Random(SEED + 701), random.Random(SEED + 702))
    c.add("j01", "support/faq.json", json.dumps(faq, indent=2), "format", topic="refunds")
    c.add("j01", "shared/faq.min.json", json.dumps(faq, separators=(",", ":")), "format", topic="refunds")

    # --- near duplicates, by edit rule ------------------------------------
    d = base("planning_notes", 8)
    e = with_typos(d, 2, er)
    c.add("d08", "product/q3/roadmap-notes.txt", to_txt(d), "near", topic="planning_notes", intensity="light", edit="2 typos")
    c.add("d08", "archive/roadmap-notes-draft.txt", to_txt(e), "near", topic="planning_notes", intensity="light", edit="2 typos")
    d = base("remote_work", 9)
    e = with_typos(d, 3, er)
    c.add("d09", "hr/remote-guidelines.md", to_md(d), "near", topic="remote_work", intensity="light", edit="3 typos")
    c.add("d09", "hr/remote-guidelines-v2.txt", to_txt(e), "near", topic="remote_work", intensity="light", edit="3 typos")
    d = base("vpn_setup", 10)
    e = with_typos(d, 5, er)
    c.add("d10", "it/vpn-troubleshooting.txt", to_txt(d), "near", topic="vpn_setup", intensity="medium", edit="5 typos")
    c.add("d10", "it/vpn-troubleshooting-edited.md", to_md(e), "near", topic="vpn_setup", intensity="medium", edit="5 typos")
    d = base("expenses", 11)
    e = add_footer(add_header(d, er), er)
    c.add("d11", "finance/travel-expenses.txt", to_txt(d), "near", topic="expenses", intensity="medium", edit="header and footer added")
    c.add("d11", "finance/travel-expenses-final.txt", render_with_extras(e, "txt"), "near", topic="expenses", intensity="medium", edit="header and footer added")
    d = base("refunds", 12)
    e = add_footer(add_header(d, er), er)
    c.add("d12", "support/returns-policy.html", to_html(d), "near", topic="refunds", intensity="medium", edit="header and footer added")
    c.add("d12", "support/returns-policy.md", render_with_extras(e, "md"), "near", topic="refunds", intensity="medium", edit="header and footer added")
    d = base("incident", 13)
    e = swap_sections(d, er)
    c.add("d13", "it/postmortem-template.txt", to_txt(d), "near", topic="incident", intensity="medium", edit="two sections swapped")
    c.add("d13", "it/postmortem-template-reordered.txt", to_txt(e), "near", topic="incident", intensity="medium", edit="two sections swapped")
    d = base("retention", 14)
    e = swap_sections(d, er)
    c.add("d14", "legal/disposal-rules.md", to_md(d), "near", topic="retention", intensity="medium", edit="two sections swapped")
    c.add("d14", "legal/disposal-rules-reordered.html", to_html(e), "near", topic="retention", intensity="medium", edit="two sections swapped")
    d = base("onboarding", 15)
    e = paraphrase(d, "onboarding", 2, er)
    c.add("d15", "hr/induction-plan.md", to_md(d), "near", topic="onboarding", intensity="medium", edit="2 sentences rewritten")
    c.add("d15", "hr/induction-plan-revised.md", to_md(e), "near", topic="onboarding", intensity="medium", edit="2 sentences rewritten")
    d = base("planning_notes", 16)
    e = paraphrase(d, "planning_notes", 2, er)
    c.add("d16", "product/q3/sprint-review.txt", to_txt(d), "near", topic="planning_notes", intensity="medium", edit="2 sentences rewritten")
    c.add("d16", "archive/sprint-review-minutes.txt", to_txt(e), "near", topic="planning_notes", intensity="medium", edit="2 sentences rewritten")
    d = base("remote_work", 17)
    e1 = with_typos(d, 3, er)
    e2 = add_footer(with_typos(d, 3, er), er)
    c.add("d17", "hr/hybrid-rules.txt", to_txt(d), "near", topic="remote_work", intensity="medium", edit="3 typos; 3 typos plus footer")
    c.add("d17", "hr/hybrid-rules-copy.txt", to_txt(e1), "near", topic="remote_work", intensity="medium", edit="3 typos; 3 typos plus footer")
    c.add("d17", "shared/hybrid-rules-2026.md", render_with_extras(e2, "md"), "near", topic="remote_work", intensity="medium", edit="3 typos; 3 typos plus footer")
    d = base("vpn_setup", 18)
    e = paraphrase(add_footer(add_header(with_typos(d, 6, er), er), er), "vpn_setup", 2, er)
    c.add("d18", "it/remote-access-handbook.txt", to_txt(d), "near", topic="vpn_setup", intensity="heavy", edit="6 typos, header, footer, 2 sentences rewritten")
    c.add("d18", "it/remote-access-handbook-v3.txt", render_with_extras(e, "txt"), "near", topic="vpn_setup", intensity="heavy", edit="6 typos, header, footer, 2 sentences rewritten")

    # --- distinct documents on similar topics (singletons) ----------------
    c.add("d19", "finance/mileage-claims.txt", to_txt(base("expenses", 19)), "single", topic="expenses")
    c.add("d20", "support/order-cancellation.md", to_md(base("refunds", 20)), "single", topic="refunds")
    c.add("d21", "it/outage-review.txt", to_txt(base("incident", 21)), "single", topic="incident")
    c.add("d22", "legal/records-policy.html", to_html(base("retention", 22)), "single", topic="retention")
    c.add("d23", "hr/first-week-guide.txt", to_txt(base("onboarding", 23)), "single", topic="onboarding")
    # Same file name, different content, in two folders.
    c.add("d24", "product/q3/notes.txt", to_txt(base("planning_notes", 24)), "single", topic="planning_notes", note="same file name as d25")
    c.add("d25", "product/q4/notes.txt", to_txt(base("planning_notes", 25)), "single", topic="planning_notes", note="same file name as d24")

    # --- siblings: same structure, other organisation, numbers and times ---
    for sid, topic, i, vseed, path, fmt in (
        ("s01", "expenses", 3, 9101, "finance/expense-policy-uk.txt", "txt"),
        ("s02", "remote_work", 1, 9102, "hr/remote-work-policy-de.txt", "txt"),
        ("s03", "retention", 6, 9103, "legal/data-retention-ca.md", "md"),
    ):
        sib = make_doc(topic, SEED * 31 + i * 7 + 1, SEED * 17 + vseed, "d%02d" % i)
        c.add(sid, path, RENDER[fmt](sib), "sibling", topic=topic, of="d%02d" % i)

    # --- binary subset: needs pdf.js and mammoth in a browser -------------
    b = make_doc("incident", SEED + 801, SEED + 802, "b01")
    c.add("b01", "mixed/security-awareness.txt", to_txt(b), "format", topic="incident", browser_only=False)
    c.add("b01", "mixed/security-awareness.docx", to_docx(b), "format", topic="incident", browser_only=True)
    c.add("b01", "mixed/security-awareness.pdf", to_pdf(b), "format", topic="incident", browser_only=True)
    b = make_doc("onboarding", SEED + 811, SEED + 812, "b02")
    c.add("b02", "mixed/vendor-onboarding.docx", to_docx(b), "format", topic="onboarding", browser_only=True)
    c.add("b02", "mixed/vendor-onboarding.md", to_md(b), "format", topic="onboarding", browser_only=False)
    b = make_doc("retention", SEED + 821, SEED + 822, "b03")
    e = add_footer(add_header(b, er), er)
    c.add("b03", "mixed/audit-procedure.docx", to_docx(b), "near", topic="retention", intensity="medium", edit="header and footer added", browser_only=True)
    c.add("b03", "mixed/audit-procedure-footer.pdf", to_pdf(e), "near", topic="retention", intensity="medium", edit="header and footer added", browser_only=True)
    b = make_doc("onboarding", SEED + 831, SEED + 832, "b04")
    for p in ("mixed/training-plan.docx", "mixed/archive/training-plan.docx"):
        c.add("b04", p, to_docx(b), "exact", topic="onboarding", browser_only=True)
    c.add("b05", "mixed/supplier-questionnaire.docx", to_docx(make_doc("expenses", SEED + 841, SEED + 842, "b05")), "single", topic="expenses", browser_only=True)
    c.add("b06", "mixed/escalation-matrix.pdf", to_pdf(make_doc("refunds", SEED + 851, SEED + 852, "b06")), "single", topic="refunds", browser_only=True)
    return c


def main():
    c = build()
    if os.path.isdir(OUT):
        shutil.rmtree(OUT)
    os.makedirs(OUT)
    files = {}
    for rel, f in sorted(c.files.items()):
        path = os.path.join(OUT, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(f["data"])
        os.utime(path, (f["mtime_ms"] / 1000.0, f["mtime_ms"] / 1000.0))
        files[rel] = dict(doc_id=f["doc_id"], size=len(f["data"]), mtime_ms=f["mtime_ms"],
                          sha256=hashlib.sha256(f["data"]).hexdigest())
    groups = []
    for doc_id, d in sorted(c.docs.items()):
        if len(d["members"]) > 1:
            groups.append(dict(doc_id=doc_id, kind=d["kind"], intensity=d.get("intensity"),
                               edit=d.get("edit"), members=sorted(d["members"])))
    # Categories of must-not-group pairs, built from doc_ids.
    def first(doc_id):
        return sorted(c.docs[doc_id]["members"])[0]
    singles = [k for k, v in c.docs.items() if v["kind"] in ("single",)]
    similar_topic = []
    ids = sorted(c.docs)
    for i, a in enumerate(ids):
        for b in ids[i + 1:]:
            if c.docs[a]["topic"] == c.docs[b]["topic"] and a != b and c.docs[a].get("of") != b and c.docs[b].get("of") != a \
                    and c.docs[a]["kind"] != "sibling" and c.docs[b]["kind"] != "sibling":
                similar_topic.append([first(a), first(b)])
    siblings = [[first(v["of"]), first(k)] for k, v in sorted(c.docs.items()) if v["kind"] == "sibling"]
    same_name = [[first("d24"), first("d25")]]
    truth = dict(
        seed=SEED,
        generator="tools/make_corpus.py",
        note="Synthetic. Truth is defined by doc_id (same doc_id = same document). Edits are rule-based and not tuned to a threshold.",
        files=files,
        groups=groups,
        categories=dict(same_topic_different_document=similar_topic,
                        sibling_same_template_other_values=siblings,
                        same_file_name_different_content=same_name),
    )
    with open(os.path.join(OUT, "truth.json"), "w", encoding="utf-8") as fh:
        json.dump(truth, fh, indent=2, sort_keys=True)
        fh.write("\n")
    native = [p for p in files if not p.endswith((".docx", ".pdf"))]
    print("files: %d (text-native %d, needs browser libs %d)" % (len(files), len(native), len(files) - len(native)))
    print("truth groups: %d" % len(groups))


if __name__ == "__main__":
    sys.exit(main())
