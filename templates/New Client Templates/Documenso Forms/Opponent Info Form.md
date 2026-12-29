---
title: Opponent Info Form
body_pt: 12
documenso:
  title: Opponent Info Form - Example
fields:
  r_name:
    type: TEXT
    label: Their full name
    required: true
  r_aka:
    type: TEXT
    label: Also known as / nicknames
  r_dob:
    type: TEXT
    label: Their date of birth (if known)
    placeholder: DD/MM/YYYY
    chars: 10
  r_sex:
    type: DROPDOWN
    label: Their sex
    options:
    - Male
    - Female
    - Other
    - Unknown
  r_relationship:
    type: DROPDOWN
    label: Their relationship to you
    options:
    - Spouse / civil partner
    - Former spouse / civil partner
    - Partner (living together)
    - Former partner (lived together)
    - Partner or former partner (never lived together)
    - Parent of my child
    - Relative
    - Other
    required: true
  r_phone:
    type: TEXT
    label: Their phone number
  r_email:
    type: TEXT
    label: Their email
  r_lives_with_you:
    type: DROPDOWN
    label: Do they live at your address?
    options:
    - 'No'
    - 'Yes'
  r_description:
    type: TEXT
    label: Description (height, build, hair, distinguishing features)
    lines: 2
  r_home_address:
    type: TEXT
    label: Their home address
    lines: 3
    required: true
  r_home_postcode:
    type: TEXT
    label: Home postcode
    chars: 8
  r_work_address:
    type: TEXT
    label: Their work address
    lines: 3
  r_work_postcode:
    type: TEXT
    label: Work postcode
    chars: 8
  r_employer:
    type: TEXT
    label: Employer or job
  r_times:
    type: TEXT
    label: Usual days and times they are at home or work
    lines: 2
  r_vehicle:
    type: TEXT
    label: Vehicle make, colour and registration
  r_aware:
    type: DROPDOWN
    label: Are they aware of the court application?
    options:
    - 'Yes'
    - 'No'
    - Not sure
  r_solicitor:
    type: TEXT
    label: Their solicitor's name and firm (if any)
  r_risk:
    type: DROPDOWN
    label: Any known risk when serving papers?
    options:
    - 'No'
    - 'Yes'
    - Not sure
  r_risk_details:
    type: TEXT
    label: If yes, please give details
    lines: 2
  r_police_ref:
    type: TEXT
    label: Police crime reference number (if any)
  title_name:
    type: NAME
    label: Your name (title)
    inline: true
    font_size: 14
  signer_name:
    type: NAME
    label: Your full name
  signature:
    type: SIGNATURE
    label: Signature
  signed_date:
    type: DATE
    label: Date signed
---

**Example Family Law LLP**

# Opponent Info Form: {{title_name}}

| | |
|----|----------------------|
| Their full name | {{r_name}} |
| Also known as / nicknames | {{r_aka}} |
| Their date of birth (if known) | {{r_dob}} |
| Their sex | {{r_sex}} |
| Their relationship to you | {{r_relationship}} |
| Their phone number | {{r_phone}} |
| Their email | {{r_email}} |
| Do they live at your address? | {{r_lives_with_you}} |
| Their home address | {{r_home_address}} |
| Home postcode | {{r_home_postcode}} |
| Their work address | {{r_work_address}} |
| Work postcode | {{r_work_postcode}} |
| Employer or job | {{r_employer}} |
| Description (height, build, hair, distinguishing features) | {{r_description}} |
| Usual days and times they are at home or work | {{r_times}} |



| | |
|----|----------------------|
| Vehicle make, colour and registration | {{r_vehicle}} |
| Are they aware of the court application? | {{r_aware}} |
| Their solicitor's name and firm (if any) | {{r_solicitor}} |
| Any known risk when serving papers? | {{r_risk}} |
| If yes, please give details | {{r_risk_details}} |
| Police crime reference number (if any) | {{r_police_ref}} |
| Your full name | {{signer_name}} |
| Signature | {{signature}} |
| Date signed | {{signed_date}} |
