# Branding

This codebase is white-label. It ships with neutral placeholder branding:

| Placeholder | Meaning |
|---|---|
| `Acme One` | Product name (titles, emails, reports, API docs title) |
| `Acme Software` | Primary legal entity / outward-facing company name |
| `Acme Solutions` | Second legal entity seeded for offers (migration 0138) |
| `Acme` | Short name in prose ("Open in Acme") |
| `acme` | Slug for asset files and bucket names |
| `example.com` | Every host and mailbox (`one.`, `crm-backend.`, `reply.`, `hr@`, `bd@` …) |

## Rebrand for a client

Run the script in **both** repos (crm-api and crm-web) with the same values:

```bash
python scripts/rebrand.py --product "Nimbus HR" --company "Nimbus Technologies" \
  --company2 "Nimbus Services" --short Nimbus --slug nimbus --domain nimbus.io --dry-run
# review the list, then run again without --dry-run
```

Run it on a fresh database, before the first `alembic upgrade`: migration 0138
seeds the legal entities with these names.

## Things the script does not do

1. **Logos and icons.** Swap these files for the client's artwork, keeping the names:
   - `app/templates/report/brand-lockup-dark.png`: white lockup on the screening report
   - `app/templates/legal/assets/acme-software.svg`, `acme-solutions.svg`: entity logos on letters
2. **Legal identifiers.** CIN, PAN, TAN, GSTIN, addresses and signatories are dummy values in
   `alembic/versions/0138_offers.py`, `alembic/versions/0139_offers_terms.py` and
   `app/services/agreements.py` (`CLIENT`). Put in the client's real values, or edit the
   legal entities under Settings once the app is running.
3. **Legal templates.** Review `app/templates/legal/jinja/*` with the client. The text says
   "Private Limited" and assumes Indian employment law.
4. **Infrastructure.** `config.py` defaults (`inbound_mail_bucket`, `inbound_reply_domain`,
   mailboxes), `.github/workflows/*` (EB app and environment names, deploy bucket) and
   `.ebextensions` describe the original AWS setup. Point them at the client's account.
5. **Email colours.** The header colour (`#0d7377`) in `routers/*_email_actions.py` and the
   tones in `services/email_templates.py`.
