"""Sample rows for the living sheet — so the UI can be judged on real-looking
data the moment it deploys, without anyone importing anything by hand.

Every row is named "(sample)" with fixed 'sample-bd-lead-N' ids: idempotent on
re-run, and removable in the UI (select + Remove) or with one DELETE. Follow-up
dates are relative to current_date so overdue/today/future render correctly
whenever this runs. Owners map to Lothar/Priyam/Meynesh by first name where
those users exist, else the oldest active user — and nothing inserts on an
empty database (CI runs this against one).
"""
from alembic import op

revision = "0117_bd_leads_sample_data"
down_revision = "0116_wipe_legacy_leads"
branch_labels = None
depends_on = None

_OWNER = """COALESCE(
    (SELECT id FROM users WHERE active AND lower(name) LIKE :first || '%%' LIMIT 1),
    (SELECT id FROM users WHERE active ORDER BY created_at LIMIT 1)
)"""

# (n, first, added_days_ago, name, designation, company, location, phone, email,
#  linkedin, call, email_st, li_st, wa_st, fu_raw_sql, fu_on_sql, remarks, highlight)
_ROWS = [
    (1, "lothar", 6, "Arjun Mehta (sample)", "Head of TA", "Zerodha", None, "98450 11223",
     "arjun.m@zerodha-sample.in", "https://linkedin.com/in/sample1",
     "Connected", "Attempted", None, None,
     "(current_date - 2)::text", "current_date - 2",
     "Very warm — asked for rate card, follow up MONDAY", "yellow"),
    (2, "lothar", 5, "Sofia Reyes (sample)", "VP Engineering", "Brightloop", "Austin, USA", None,
     "sofia@brightloop-sample.io", "https://linkedin.com/in/sample2",
     "No Response", None, "Attempted", None,
     "current_date::text", "current_date",
     "2 calls no pick, LinkedIn note sent", None),
    (3, "lothar", 4, "Deepak Rao (sample)", "CTO", "Finlytics", None, None,
     "deepak@finlytics-sample.com", None,
     "Rejected", None, None, None, "NULL", "NULL",
     "not interested, internal team only", None),
    (4, "lothar", 1, "(sample) name unknown", None, "Kavach Security", None, None,
     None, "https://linkedin.com/in/sample3",
     None, None, "Not Started", None, "'TBD'", "NULL", None, None),
    (5, "priyam", 7, "Meera Iyer (sample)", "Director HR", "Novasoft", "Pune", "91234 55667",
     "meera@novasoft-sample.in", "https://linkedin.com/in/sample4",
     "Connected", "Connected", "Connected", "Attempted",
     "'in 2 days'", "current_date + 2",
     "deck sent, wants intro call with 2 SDE profiles", "yellow"),
    (6, "priyam", 3, "Tom Becker (sample)", "COO", "Graniteworks", "Berlin", None,
     "tom@graniteworks-sample.de", None,
     "Attempted", "Attempted", None, None,
     "'1st sept'", "date '2026-09-01'",
     "timezone gap — try 6pm IST", None),
    (7, "priyam", 2, "Lin Wei (sample)", "Talent Lead", "Shenzhou Cloud", "Singapore", None,
     "lin.wei@szcloud-sample.sg", "https://linkedin.com/in/sample5",
     None, "Attempted", "Attempted", None,
     "'next week'", "current_date + 7", None, "green"),
    (8, "meynesh", 9, "Rachel Adams (sample)", "CIO", "Bluepeak Health", "Florida, USA",
     "1 (305) 555-0119", "rachel@bluepeak-sample.com", "https://linkedin.com/in/sample6",
     "Connected", None, "No Response", None,
     "(current_date - 4)::text", "current_date - 4",
     "OVERDUE on purpose — was to reconnect last week", None),
    (9, "meynesh", 2, "Vikram Salunkhe (sample)", "TA Manager", "Prontosys", "Hyderabad",
     "73300 88991", "vikram@prontosys-sample.in", None,
     "Attempted", None, None, "Attempted",
     "'2 weeks from now'", "current_date + 14",
     "phone off, WhatsApp delivered", None),
    (10, "meynesh", 0, "Hana Suzuki (sample)", "Eng Manager", "Kitsune Labs", "Tokyo", None,
     "hana@kitsune-sample.jp", "https://linkedin.com/in/sample7",
     None, "Not Started", None, None, "NULL", "NULL", "fresh add today", None),
]


def upgrade() -> None:
    from sqlalchemy import text
    conn = op.get_bind()
    for (n, first, ago, name, desig, company, loc, phone, email, li,
         call, est, lst, wst, fu_raw, fu_on, remarks, hl) in _ROWS:
        conn.execute(text(f"""
            INSERT INTO bd_leads (id, owner_id, added_on, name, designation, company,
                location, phone, email, linkedin_url, call_status, email_status,
                linkedin_status, whatsapp_status, follow_up_raw, follow_up_on,
                remarks, highlight, created_at, updated_at)
            SELECT 'sample-bd-lead-{n:02d}', {_OWNER}, current_date - {ago},
                   :name, :desig, :company, :loc, :phone, :email, :li,
                   :call, :est, :lst, :wst, {fu_raw}, {fu_on},
                   :remarks, :hl, now(), now()
            WHERE EXISTS (SELECT 1 FROM users WHERE active)
            ON CONFLICT (id) DO NOTHING
        """), {"first": first, "name": name, "desig": desig, "company": company,
               "loc": loc, "phone": phone, "email": email, "li": li, "call": call,
               "est": est, "lst": lst, "wst": wst, "remarks": remarks, "hl": hl})


def downgrade() -> None:
    op.execute("DELETE FROM bd_leads WHERE id LIKE 'sample-bd-lead-%'")
