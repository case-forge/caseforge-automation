# What a firm brings

The code is the same for every firm. Everything on this page belongs to the firm that runs it: its words, its
answers, its accounts and its data. Read it before planning a deployment.

**The demo needs none of it.** It runs on built-in sample clients. A full deployment needs
your own accounts as well (section 5).

Names in `{{DOUBLE_BRACES}}` are blanks the code fills. Keep each one spelt exactly as shown. The words around them
are yours.

## Where it goes

Keep it all in one private folder, your firm pack, and name that folder in `CASEFORGE_FIRM_PACK`:

```
my-firm/
  profile/firm.yaml                  copy firm.example.yaml
  profile/form-answers.json          copy form-answers.example.json
  profile/statement-wording.json     copy statement-wording.example.json
  templates/                         your letters, emails and orders
  context/email-routing-rules.json   who your emails come from
  runtime-data/nudge-rules.json      when to chase, and what to say
```

Apart from `firm.yaml`, anything missing falls back to the example in this repository. Back the folder up, and never commit
it to a public repository.

## 1. Decisions to make first

| Decision | Why the code needs it |
| --- | --- |
| Who signs statements of truth, and in what position | Printed on the FL401, C100, C1A, C2 and C8 |
| Whether the firm does legal aid, and its contract rates | Billing uses one fixed rate table; the rates must be checked against your own contract |
| Your standing answers on court forms | Some answers are given the same way every time (special measures, interpreter, contact on the C1A). Read each one and agree it: a wrong standing answer is wrong on every form |
| Who refers clients to you, and who serves your papers | Each has its own route, labels and email |
| Which emails, if any, may go without a person pressing send | The default is none |
| How long mail, backups and logs are kept | Your data protection policy decides, not the code |

## 2. The firm profile

One file, `profile/firm.yaml`, copied from `profile/firm.example.yaml`. The main things it asks for:

- The firm's name, short name, office address, mail domains and web addresses.
- The people who do casework, and the client folder each of them works from.
- Where live and closed client files sit in SharePoint.
- The legal representative's details as court forms print them, with the DX number if there is one.
- The statement of truth signer, firm and position.
- The court fee account number (PBA). Leave it empty if the firm has none.
- Optional: referral partners, process server, chambers you instruct, quality standard, answers for the court portal.

## 3. Your own documents

Short starters for these are in `templates/`, written for a made-up firm so that the steps can run. Each needs your own
wording and your letterhead: put yours in your firm pack, under the same file name.

### Letters and Word documents

| Document | Blanks it must carry |
| --- | --- |
| Client care letter, opening | `ClientName`, `ClientSalutation`, `ClientAddressLine1` to `4`, `ClientEmail`, `CurrentDate`, `InternalCaseReferenceNumber`, `ClientInstructions`, `ClientAdvice` |
| Client care letter, closing | The same address blanks, with `EndOfMatterTitle` and `ClosingNarrative` |
| Court outcome letter | The same blanks as the closing letter |
| Letter of authority | `ClientName`, `ClientAddress` |
| Notice of acting | `ClientName`, `RespondentName`, `CourtLabel`, `FamilyMatters`, `CurrentDate`, `InternalCaseReferenceNumber` |
| Witness statement | `ClientName`, `ClientRole`, `RespondentName`, `CourtName`, `FamilyMatters`, `WitnessStatementOrdinal`, `InternalCaseReferenceNumber`, `ExhibitsSectionStart`, `ExhibitsSectionEnd` |
| Draft non-molestation order | Parties' names, `RespondentDOB`, `RespondentAddress`, `CourtName`, `CaseReference`, `ChildrenText` |
| Draft occupation order | The same party and court blanks, with `ApplicantAddress` and `StatementDate` |
| Draft prohibited steps order | The same party and court blanks, with `ChildrenText`, `FamilyMatters` and `StatementDate` |
| Envelope address sheet | `name`, `address_line_1` to `address_line_4` |

Two finished PDFs with no blanks: your **terms of business** and your **privacy notice**. They go to every client with
the care letter, so the letter cannot be sent without them.

The letters also need a short guide saying what each narrative blank should contain, and your standard advice paragraphs.

### Forms the client signs online

Four forms, each a PDF with a map of where the signature, date and text boxes sit:

- Letter of authority
- New client form
- Opponent information form
- Legal aid information form, if you do legal aid

### Emails

Forty-two email templates and one signature block. Every one is made as a draft for a person to read.

| Group | Number | What they cover |
| --- | --- | --- |
| Application to the court | 18 | One for each mix of orders: non-molestation, occupation, child arrangements, prohibited steps, specific issue, and the mixed ones. Each has a second version for a client whose address is confidential (C8) |
| To the client | 15 | New client pack, statement to sign or amend, reminders, order and hearing date, hearing without notice, care letter, outcome letter, legal aid declaration |
| To others | 6 | Process server, another recipient, request for counsel, brief to counsel, bundle to court, statement of service to court |
| Chasing the court | 3 | No answer, no hearing date, order not received |

### Layouts and house rules

Plain text files that tell the drafting steps how your documents are laid out:

- Attendance note
- Brief to counsel
- Case summary
- Chronology
- Hearing bundle: its sections, and what goes in each

### Wording for statements

Recurring passages in a first witness statement: the opening, why the application is made without notice, and the closing
request. These say what your client tells the court, so a solicitor at your firm must approve them.

### Signature image

One PDF of the signature that goes on statements of truth. Keep it in your own file store, never in the repository.

## 4. Court forms

The blanks are in `templates/PDF Templates/`. They are Crown copyright and free to reuse (OGL v3.0). **The edition must match**,
because the code fills boxes by their internal names and a new edition can rename them.

| Form | Edition |
| --- | --- |
| FL401 non-molestation or occupation order | 02/23 |
| C100 children order | 06/26 |
| C1A allegations of harm | 06/26 |
| C2 application in existing proceedings | 06/26 |
| C8 confidential contact details | 06/26 |
| FP2 application notice | 11/14 |
| FL415 statement of service | 04/26 |
| Legal Aid Agency notice of issue | Your current copy |

The FP9 (certificate for a child applicant) and the DA1 (domestic abuse protection order) are completed by hand: no code
fills them.

The standard family orders (July 2026 edition) are already included in `templates-general/`.

## 5. Accounts and services

| Service | Needed for | Must have? |
| --- | --- | --- |
| Microsoft 365: one shared mailbox and one SharePoint library with a folder per client | All mail and files | Yes |
| Microsoft app registrations, approved by your administrator (section 6) | Letting the system read and write them | Yes |
| A Linux server with disk encryption | Running everything | Yes |
| Postgres | Client records | Yes |
| Azure: a key vault, a storage queue and one small function | Secrets, and hearing about new mail | Yes |
| OpenRouter account with credit | Drafting and reading. Every call asks for zero data retention | Yes, for any drafting step |
| Documenso, hosted by you | Online signing | Yes, for online signing |
| A domain name, and a sign-in gate in front of the apps (Cloudflare Access or similar) | Staff sign-in | Yes |
| Off-site encrypted backup | Recovery | Yes |
| Telegram bot and Healthchecks | Alerts when something stops | Recommended |
| Court online portal login and a court fee account | Filing. A person always does this; the system never signs in | Yes |
| Legal Aid Agency online account | Legal aid work | If you do legal aid |

## 6. Microsoft permissions

Give each job its own app registration, so one leaked secret does not open everything. Limit the mail and file apps to
the one mailbox and the one SharePoint site.

| App | Permissions |
| --- | --- |
| Reader | `Mail.Read`, `Files.Read.All`, `Sites.Read.All`, `Calendars.Read`, `Tasks.Read.All`, `ShortNotes.Read.All`, `User.Read.All` |
| Mail | `Mail.ReadWrite`, `MailboxSettings.ReadWrite`. It can make drafts and cannot send |
| Files | `Files.ReadWrite.All`, `Sites.ReadWrite.All` |
| Calendar | `Calendars.ReadWrite` |
| Audit log | `AuditLog.Read.All`, `Directory.Read.All` and the four audit query permissions |

## 7. Your data

- **Client records.** People, matters, parties, children, references and hearings. There is no importer for other case
  management systems, so plan how existing matters come across.
- **Client folders**, arranged one per client under the folders named in the profile, with the standard sub-folders.
- **Mail routing rules.** Addresses and words that tell court, chambers, police, schools and referrers apart.
- **Courts and chambers.** Which courts take email and which only the portal, and the chambers you use.

## 8. People

- A solicitor to approve the wording in section 3 and the standing answers in section 1.
- A Microsoft 365 administrator, to approve the apps and limit them to one mailbox and one site.
- Someone who can run a Linux server and read an error message.
- A data protection impact assessment, signed off before any real client is loaded.
