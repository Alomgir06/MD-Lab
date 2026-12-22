"""bKash / Nagad / Rocket "Send Money" payments: the pricing steps, the Billing form, the admin check and the emails.

    python tests/test_payments_manual.py

Runs on its own SQLite database in a temporary folder, with email sending replaced by a recorder.
Touches nothing of the real site and moves no money.
"""
from __future__ import annotations

import os
import re
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
WORK = tempfile.mkdtemp(prefix="mdlab-pay-")
NUM = "01700000001"
os.environ.update({
    "MDLAB_DATA_DIR": WORK, "MDLAB_SECRET": "test-secret", "MDLAB_PUBLIC_URL": "https://www.mdlabbd.com",
    "MDLAB_ADMIN_EMAIL": "admin@example.com", "MDLAB_ADMIN_PASSWORD": "adminpw12345",
    "MDLAB_PAID_PACKS": "1", "MDLAB_BKASH_NUMBER": NUM, "MDLAB_NAGAD_NUMBER": NUM, "MDLAB_ROCKET_NUMBER": NUM,
})
sys.path.insert(0, os.path.join(HERE, "..", "server"))
import app as A  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

SENT = []
A.mail_enabled = lambda: True
A.send_mail = lambda to, subject, text, html=None: SENT.append((to, subject, text)) or (True, "")
A.init_db()
fails = []


def check(label, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + label + ((" | " + str(extra)) if extra else ""))
    if not cond:
        fails.append(label)


def client():
    return TestClient(A.app, follow_redirects=False)


def token(c, path):
    m = re.search(r'name="csrf" value="([^"]+)"', c.get(path).text)
    return m.group(1)


def signup(c, email):
    c.post("/signup", data={"email": email, "password": "pw-long-enough-1", "name": "Test User",
                            "institution": "RU", "csrf": token(c, "/signup"), "agree": "1"})
    with A.db() as db:
        db.execute("UPDATE users SET email_verified=1 WHERE email=?", (email,))


def pay(c, **f):
    data = {"method": "bkash", "packs": "1", "sender": "01711111111", "amount": "700", "trx_id": "ABC1234567"} | f
    r = c.post("/billing/manual", data=data | {"csrf": token(c, "/billing")})
    loc = r.headers.get("location", "")
    from urllib.parse import unquote
    return r.status_code, unquote(loc)


# --- public pricing page shows the number, the methods and the steps
anon = client()
p = anon.get("/pricing").text
check("pricing shows the number", NUM in p)
check("pricing names the three methods", all(n in p for n in ("bKash", "Nagad", "Rocket")))
check("pricing shows first-pack price 700", "700 BDT" in p)
check("pricing shows pack price 1,000", "1,000 BDT" in p)
check("pricing has no card-gateway claim without a gateway", "licensed Bangladeshi payment gateway" not in p)
check("pricing asks a visitor to make an account", "Create a free account to pay" in p)
check("refund policy mentions manual check", "check\neach payment by hand" in anon.get("/refund-policy").text
      or "each payment by hand" in anon.get("/refund-policy").text)
check("privacy policy lists the transaction ID", "the transaction ID" in anon.get("/privacy").text)
check("terms mention Send Money", "Send Money" in anon.get("/terms").text)
check("llms.txt names bKash", "bKash, Nagad or Rocket" in anon.get("/llms.txt").text)

# --- a user submits a payment
u = client()
signup(u, "buyer@example.com")
b = u.get("/billing")
check("billing page opens", b.status_code == 200, b.status_code)
check("billing form has the amount field", 'name="amount"' in b.text and 'name="trx_id"' in b.text)
check("billing form shows the welcome price", 'data-due="700"' in b.text and 'data-due="1700"' in b.text)
st, loc = pay(u)
check("payment accepted as pending", st == 303 and "msg=" in loc and "waiting for a check" in loc, loc)
with A.db() as db:
    row = db.execute("SELECT * FROM payments WHERE trx_id='ABC1234567'").fetchone()
check("saved pending with due 700 and sent 700", row and row["status"] == "pending" and row["amount_bdt"] == 700
      and row["sent_bdt"] == 700 and row["method"] == "bkash_manual")
check("owner emailed about the new payment", any("ABC1234567" in s for _, s, _ in SENT)
      and {"contact@mdlabbd.com", "admin@example.com"} <= {t for t, _, _ in SENT}, SENT)
with A.db() as db:
    credit = db.execute("SELECT credit_ns FROM users WHERE email='buyer@example.com'").fetchone()["credit_ns"]
check("no credit before approval", not credit, credit)

# --- the same transaction ID is refused, also under another method and in lower case
st, loc = pay(u, method="nagad", trx_id="abc1234567")
check("same TrxID refused under another method", "already submitted" in loc, loc)
st, loc = pay(u, sender="12345")
check("bad sender number refused", "11-digit" in loc, loc)
st, loc = pay(u, amount="", trx_id="ZZZ0000001")
check("missing amount refused", "amount you sent" in loc, loc)
st, loc = pay(u, sender="+8801711111111", amount="900", trx_id="MISMATCH01")
check("+880 number accepted; different amount flagged", "we will check it by hand" in loc, loc)
st, loc = pay(u, trx_id="THIRD00001")
st, loc = pay(u, trx_id="FOURTH0001")
check("no more than 3 waiting payments", "already have 3 payments waiting" in loc, loc)

# --- admin approves one and rejects another
a = client()
a.post("/login", data={"email": "admin@example.com", "password": "adminpw12345", "csrf": token(a, "/login")})
adm = a.get("/admin").text
check("admin lists the payment with its TrxID", "ABC1234567" in adm and "Approve" in adm)
check("admin flags the amount mismatch", "not the amount due" in adm)
with A.db() as db:
    pid = db.execute("SELECT id FROM payments WHERE trx_id='ABC1234567'").fetchone()["id"]
    pid2 = db.execute("SELECT id FROM payments WHERE trx_id='MISMATCH01'").fetchone()["id"]
SENT.clear()
t = token(a, "/admin")
a.post(f"/admin/payments/{pid}/approve", data={"csrf": t})
a.post(f"/admin/payments/{pid}/approve", data={"csrf": t})   # a second press must not add the time twice
with A.db() as db:
    credit = db.execute("SELECT credit_ns FROM users WHERE email='buyer@example.com'").fetchone()["credit_ns"]
check("approval adds 100 ns once", credit == 100, credit)
check("buyer emailed once on approval", sum(1 for to, s, _ in SENT if to == "buyer@example.com" and "confirmed" in s) == 1, SENT)
SENT.clear()
a.post(f"/admin/payments/{pid2}/reject", data={"csrf": t, "note": "No such transaction in bKash"})
with A.db() as db:
    r2 = db.execute("SELECT status, note FROM payments WHERE id=?", (pid2,)).fetchone()
check("rejected with the reason", r2["status"] == "rejected" and r2["note"] == "No such transaction in bKash")
check("buyer emailed the reason", any(to == "buyer@example.com" and "No such transaction" in txt for to, _, txt in SENT), SENT)
bill = u.get("/billing").text
check("buyer sees confirmed and the reason", "confirmed" in bill and "No such transaction in bKash" in bill)
st, loc = pay(u, trx_id="MISMATCH01")
check("a rejected TrxID cannot be sent again", "already submitted" in loc, loc)

# --- first-pack discount only once
with A.db() as db:
    p3 = db.execute("SELECT amount_bdt FROM payments WHERE trx_id='THIRD00001'").fetchone()["amount_bdt"]
check("waiting discounted order keeps later orders at full price", p3 == 1000, p3)

# --- paid packs closed: no form
os.environ["MDLAB_PAID_PACKS"] = "0"
A.PAID_OPEN = False
check("closed: pricing shows coming soon", "Paid packs open soon" in anon.get("/pricing").text)
st, loc = pay(u, trx_id="CLOSED0001")
check("closed: manual payment refused", st == 400, st)

print("\nFAILURES: " + (", ".join(fails) if fails else "none"))
sys.exit(1 if fails else 0)
