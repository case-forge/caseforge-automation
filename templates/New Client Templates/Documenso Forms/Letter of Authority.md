---
title: Letter of Authority
body_pt: 14
documenso:
  title: Letter of Authority - Example
fields:
  client_name:
    type: NAME
    label: Your full name
  address:
    type: TEXT
    label: Your full address including postcode
    lines: 3
    required: true
  signature:
    type: SIGNATURE
    label: Signature
  signed_date:
    type: DATE
    label: Date signed
---

**Example Family Law LLP**

# Letter of Authority

I ask Example Family Law LLP to act for me, and I agree that they may ask for and receive information about my case.

| | |
|----|----------------------|
| Your full name | {{client_name}} |
| Your full address including postcode | {{address}} |
| Signature | {{signature}} |
| Date signed | {{signed_date}} |
