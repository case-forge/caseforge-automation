# CaseForge Automation

Casework automation for UK family-law firms: a client and matter CRM, a step-by-step case pipeline from referral to closing letter, court-form filling, document drafting and a billing ledger, built on Microsoft 365, a self-hosted signing service and language models run under zero data retention.

It does casework administration and procedural support. It does not give legal advice, and out of the box nothing it produces leaves the firm until a person sends it.

Copyright © 2026 CaseForge. Source-available under the Functional Source License 1.1 (MIT Future License); see [Licence](#licence).

## Who it is for

- Family-law firms in England and Wales, especially those doing domestic-abuse protective orders (non-molestation and occupation orders on the FL401) and children orders (C100 and C1A).
- Firms that already run on Microsoft 365: an Exchange mailbox for casework mail and a SharePoint or OneDrive library holding one folder per client.
- Developers and operators who can run Linux services, Postgres and a Next.js app, and are comfortable reading Python.

It runs on your own server, against your own Microsoft 365 tenant.

## Features

- **CRM.** Search clients and matters, open a detail panel with tabs for the client, opponent, children, hearings, billing, tasks and Case flow, and edit single-value fields with every change attributed and logged. Fuzzy name search, same-name labels, a Today board, an attention bell and a drafts list.
- **Case flow.** About twenty numbered steps take a matter from referral to closing letter: fetch the referral papers, check the record, make the client folders, unpack attachments, prepare the witness statement, draft the client email with a signing envelope, make the court pack, draft the court email, file the court's reply, send papers to the client, request counsel, build the hearing bundle, arrange service, file and forward statements of service, make the client care letter and brief to counsel, and draft the court-outcome and closing letters. Each step has its own button. An auto mode can walk the chain, and it stops at the first step that needs a person.
- **Court forms.** Fills the FL401, C100 and C1A PDF forms from the matter record and the client's statement. Values a model suggests are checked in code against the source text, and anything not found there is dropped and listed for a person.
- **Documents.** Turns a client's witness statement into the firm's template, with the court heading built in code, numbering resolved and spelling checked by a small model behind a guard. Also makes Notices of Acting, draft orders, attendance notes, client care letters (with a linter and a source audit), briefs to counsel, case summaries, chronologies and hearing bundles.
- **Billing model.** A per-matter ledger with one row per chargeable event. Amounts are computed on the server from a fixed rate table and a caller cannot pass a price. Court documents and bundles are billed by their real page count, and an export validator checks the arithmetic.
- **Integrations.** Wrappers for Microsoft Graph (mail, files, change notifications), Documenso (signing envelopes) and OpenRouter (model calls), each with one entry point the rest of the code uses.
- **Firm profile.** One validated file describes the firm a deployment serves, so the code carries no firm names, domains or staff of its own.

## Architecture

```
            browser
               │  (Cloudflare Access in front)
               ▼
   CRM (Next.js, server-side routes)       holds the API token; the browser never does
               │  HTTPS + bearer token, Remote-User identity
               ▼
   Hub API (FastAPI, tools/vergil/api.py)  token on every call, named actor on every write
      │            │              │               │
      ▼            ▼              ▼               ▼
  clientdb      ops DB        Microsoft Graph   Documenso
  (Postgres)    (SQLite)      mail, files       signing envelopes
      ▲            ▲              ▲
      │            │              │
   Workers on systemd services and timers ──► model_backend ──► OpenRouter (ZDR)
   (mail intake and triage, Case flow auto
    passes, filing, index refresh, backups)
```

- **Hub API.** One FastAPI service in front of the domain code. The CRM and the scripts go through it, so its rules (the token, write attribution, input checks) apply to every caller.
- **Workers.** Long-running queue workers and timed jobs, defined as systemd units in `deploy/systemd/` and scheduled through Ansible. A durable job queue lives in the ops database. Scheduled jobs ping a Healthchecks dead-man's switch, so a job that stops running raises an alert.
- **clientdb.** Postgres holds people, matters, parties, children, references, hearings and attention items. Every client-data table carries a change-log trigger.
- **ops DB.** SQLite holds workflow state: Case flow events, the billing ledger, flags, the job queue, the OneDrive catalogue and telemetry. It has its own change log.
- **Microsoft Graph.** Mail intake arrives by Graph change notification through an Azure Function and a storage queue that the server polls outbound, so nothing listens on a public port. Files are read and written in the firm's SharePoint or OneDrive library.
- **Documenso.** A self-hosted instance makes signing envelopes. It sends no email: signing links travel only inside a draft a person sends.
- **Models.** Every model call goes through `tools/model_backend.py`, by purpose role (`case_summary`, `mail_triage`, `safety_guard` and others, each set in `runtime-data/model-roles.env`) rather than model name. Calls go to OpenRouter with zero data retention asserted on every request (`provider.zdr=true`, `data_collection=deny`). A model with no compliant provider fails with an error and is never silently downgraded.

The subsystems are covered in more depth in [ARCHITECTURE.md](ARCHITECTURE.md).

## Getting started

**To see it working,** run the demo. It needs only Node.js, and it opens the CRM on built-in sample clients with the training game beside it:

```
cd products/caseforge-crm
npm run demo
```

**To deploy it** you need a Linux server, Python 3.11 or later, Node.js, Postgres and a Microsoft 365 tenant.

1. Install the Python requirements and the CRM's packages.
2. Make your firm pack (see [Your firm pack](#your-firm-pack)), starting from the examples in `profile/`.
3. Set the environment variables listed in `tools/load_kv_secrets.py` (`SECRET_MAP`). Keep secrets in a secrets manager, never in the repository.
4. Make the database: create an empty Postgres database, set `CASEFORGE_CLIENTDB_PG_URL` to it, and run `python3 tools/sql/run_migrations.py`. It makes every table.
5. Provision your servers with the Ansible playbook under `deploy/ansible/`, against your own inventory.
6. Run the test suite, then start the server and the CRM:
   - the server is `python3 tools/vergil/api.py`. It needs `CASEFORGE_CHAT_API_TOKEN` (a long random value you choose) and `CASEFORGE_CLIENTDB_PG_URL`, and names anything missing;
   - the CRM is `npm ci`, `npm run build` and `npm start` in `products/caseforge-crm`. It needs the same token, the server's address in `CASEFORGE_HUB_API_URL`, and your Cloudflare Access team domain and audience in `CASEFORGE_CF_ACCESS_TEAM_DOMAIN` and `CASEFORGE_CF_ACCESS_AUD`. It will not serve real records without them.
   - Keep both off the public internet: a request that does not come through Cloudflare Access is treated as a colleague on your private network.

## Safety design

Client data here belongs to people who are often at risk, many of them survivors of domestic abuse. The design assumes a mistake will happen and tries to make it visible and reversible.

- **Drafts first; sending is off.** The software makes drafts, tagged `AI DRAFTED`, and a person sends them. A draft that still says "TBC" is refused. A separate send gate (`deploy/azure/mail-send-gate/`) can send a few fixed kinds of email by itself. It ships with every kind switched off in `policy.json` and with no working address, so nothing is sent until you deploy it and turn a kind on.
- **Court forms claim nothing by default.** With no firm answers set, a form carries only the solicitor's details and the statement-of-truth boxes. Add a standing answer in `profile/form-answers.json` only if it is true of every case you take.
- **Deterministic guards.** Code owns safety and scoping, and models only read and draft. A model never writes SQL. A form value a model suggests must appear in the source text or it is dropped. The client lookup returns `resolved`, `ambiguous` or `not_found` and never a bare best guess. Billing amounts come from a fixed rate table. Auto mode fails closed, so with no switch-on time recorded it runs for nobody. A folder book marked read-only is never written.
- **C8 handling.** When a client's contact details are confidential (form C8), the shared protection module empties the form's own contact boxes and replaces the client's address, postcode, phone and email with `Withheld - see C8` everywhere else. Case summaries redact once, at the point facts are read, so no renderer can leak a withheld value. A C8 form is never sent to the process server, and the court email uses a C8 variant of its template.
- **Change log on SQL.** A trigger on every client-data table writes the whole old and new row, the actor and the application to `clientdb_change_log`. The log refuses updates and deletes to itself, and if logging fails the write fails too. `tools/sql/change_log.py` shows entries and reverts them, as a dry run unless you pass `--apply`. The ops database keeps the same kind of log.
- **Untrusted input.** Emails, referrals and documents are treated as evidence, not instructions.

## Your firm pack

Keep everything of your own in one private folder, laid out like this repository, and name it in `CASEFORGE_FIRM_PACK`:

```
my-firm/
  profile/firm.yaml                  who you are, and what you have chosen (copy firm.example.yaml)
  profile/form-answers.json          answers you give on every court form
  profile/statement-wording.json     your standard statement passages
  templates/                         your letters, emails and orders
  context/email-routing-rules.json   who your emails come from
  runtime-data/nudge-rules.json      when to chase, and what to say
```

Anything in the pack wins. Anything missing falls back to the example here. Back the pack up, and never commit it to a public repository.

## What you need

- Your own accounts for Microsoft 365 (mail and files), Postgres, Documenso and OpenRouter. Test them with made-up cases before you load client data.
- Your own letters, emails and orders. The ones in `templates/` are short starters that let every step run; a solicitor at your firm approves the wording you use.
- [WHAT-A-FIRM-BRINGS.md](WHAT-A-FIRM-BRINGS.md) is the full list.

The hub API package is named `vergil`.

## Troubleshooting

1. Read the log of the service that failed: `journalctl -u <service> -n 100`.
2. For a stuck case, ask the pipeline: `python3 -m onboarding.pipeline troubleshoot --matter-id N`.
3. Check the pack: a missing or misspelt entry in `firm.yaml` is refused, and the message names it.
4. Change one thing, run the tests (`python3 -m pytest -q`), restart the service and try again.
5. To undo, go back to the last commit that worked.

## Licence

Copyright © 2026 CaseForge.

Licensed under the Functional Source License 1.1, MIT Future License (`FSL-1.1-MIT`). See [LICENSE](LICENSE). Third-party components are listed in [NOTICE](NOTICE).

See also [CONTRIBUTING.md](CONTRIBUTING.md) and [SECURITY.md](SECURITY.md).
