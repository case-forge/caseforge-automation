# CaseForge Automation

CaseForge Automation is casework software for family-law firms in England and Wales. It keeps client and matter records, takes a case step by step from referral to closing letter, fills court forms, drafts documents and records billing.

It handles administration and procedure. It does not give legal advice, and as supplied it sends nothing: it makes drafts, and a person sends them.

You run it on your own server with your own Microsoft 365 account. It suits firms that do protective orders (FL401) and children cases (C100 and C1A), and it needs someone who can look after Linux, Postgres and a Next.js app.

## Try it

The demo opens the client records app with made-up clients. It needs only Node.js:

```sh
cd products/caseforge-crm
npm run demo
```

## What it does

- **Client records.** Search clients and matters, and edit their details. Every change records who made it.
- **Case flow.** About twenty steps from the referral papers to the closing letter, including the witness statement, court pack, counsel, hearing bundle and service. Each step has its own button. Auto mode can run them in order and stops at the first one that needs a person.
- **Court forms.** Fills the FL401, C100 and C1A from the matter record and the client's statement. Anything a model suggests that is not in the source text is dropped and listed for a person to check.
- **Documents.** Drafts witness statements, client care letters, briefs to counsel, orders, chronologies, hearing bundles and more, using your firm's templates.
- **Billing.** Keeps a ledger for each matter. The server works out amounts from a fixed rate table.

It works with Microsoft 365 for mail and files, Documenso for signing, and OpenRouter for language models, with zero data retention required on every model call.

## Safety

- **Email:** sending is off until you deploy the send gate and switch on a kind of email.
- **Confidential contact details (C8):** they are withheld from the other court forms, draft orders and case summaries. The C8 form itself carries them, for the court.
- **Changes:** every change to client data is logged with the old and new values, and can be reversed.
- **Models:** they only read and draft. Code decides who a client is, what is billed and what is allowed.

## Set it up

You need a Linux server, Python 3.11 or later, Node.js, Postgres, and accounts for Microsoft 365, Documenso and OpenRouter. Test with made-up cases before you load client data.

1. Make your firm pack: one private folder with your firm's details, wording and templates. [WHAT-A-FIRM-BRINGS.md](WHAT-A-FIRM-BRINGS.md) says what goes in it.
2. Provision the server with the Ansible playbook in `deploy/ansible/`, and set the variables listed in `tools/load_kv_secrets.py` (`SECRET_MAP`).
3. Create an empty Postgres database, set `CASEFORGE_CLIENTDB_PG_URL` to it, and run `python3 tools/sql/run_migrations.py`.
4. Set `CASEFORGE_CHAT_API_TOKEN` to a long random value and start the server with `python3 tools/vergil/api.py`.
5. In `products/caseforge-crm`, run `npm ci`, `npm run build` and `npm start`. The CRM needs the same token, the server's address in `CASEFORGE_HUB_API_URL`, and your Cloudflare Access details in `CASEFORGE_CF_ACCESS_TEAM_DOMAIN` and `CASEFORGE_CF_ACCESS_AUD`.

**Keep the server and the CRM off the public internet.** A request that does not come through Cloudflare Access is treated as a colleague on your private network.

If a case gets stuck, run `cd tools && python3 -m onboarding.pipeline troubleshoot --matter-id N`.

## More

- [ARCHITECTURE.md](ARCHITECTURE.md): how the parts fit together
- [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md)

## Licence

Copyright © 2026 CaseForge. Source-available under the [Functional Source License 1.1, MIT Future License](LICENSE) (`FSL-1.1-MIT`). Third-party components are listed in [NOTICE](NOTICE).
