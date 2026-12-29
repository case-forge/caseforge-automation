---
title: New Client Form
body_pt: 12
documenso:
  title: New Client Form - Example
fields:
  surname:
    type: TEXT
    label: Surname
    required: true
  first_name:
    type: TEXT
    label: First name(s)
    required: true
  birth_surname:
    type: TEXT
    label: Surname at birth (if different)
  dob:
    type: TEXT
    label: Date of birth
    placeholder: DD/MM/YYYY
    chars: 10
    required: true
  place_of_birth:
    type: TEXT
    label: Place of birth
  ni_number:
    type: TEXT
    label: National Insurance number
    placeholder: QQ123456C
    chars: 13
  address:
    type: TEXT
    label: Address
    lines: 3
    required: true
  postcode:
    type: TEXT
    label: Postcode
    chars: 8
    required: true
  email:
    type: EMAIL
    label: Email
  phone:
    type: TEXT
    label: Phone number
  mobile:
    type: TEXT
    label: Mobile number
    required: true
  sex:
    type: DROPDOWN
    label: Sex
    options:
    - Male
    - Female
    - Other
    - Prefer not to say
    required: true
  marital_status:
    type: DROPDOWN
    label: Marital status
    options:
    - Single
    - Married
    - Civil partner
    - Cohabiting
    - Separated
    - Divorced
    - Widowed
    required: true
  occupation:
    type: TEXT
    label: Occupation
  matter_type:
    type: DROPDOWN
    label: Matter type
    options:
    - Non-molestation order
    - Occupation order
    - Child arrangements order
    - Prohibited steps / specific issue order
    - Divorce / financial remedy
    - Employment
    - Personal injury / clinical negligence
    - Other
    required: true
  matter_details:
    type: TEXT
    label: Brief details of your matter
  disability:
    type: TEXT
    label: Disability (if any), and any adjustments we should make
    lines: 2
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

# New Client Form: {{title_name}}

| | |
|----|----------------------|
| Surname | {{surname}} |
| First name(s) | {{first_name}} |
| Surname at birth (if different) | {{birth_surname}} |
| Date of birth | {{dob}} |
| Place of birth | {{place_of_birth}} |
| National Insurance number | {{ni_number}} |
| Address | {{address}} |
| Postcode | {{postcode}} |
| Email | {{email}} |
| Phone number | {{phone}} |
| Mobile number | {{mobile}} |
| Sex | {{sex}} |
| Marital status | {{marital_status}} |
| Occupation | {{occupation}} |
| Matter type | {{matter_type}} |



| | |
|----|----------------------|
| Brief details of your matter | {{matter_details}} |
| Disability (if any), and any adjustments we should make | {{disability}} |
| Your full name | {{signer_name}} |
| Signature | {{signature}} |
| Date signed | {{signed_date}} |
