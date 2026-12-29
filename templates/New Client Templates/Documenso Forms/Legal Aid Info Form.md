---
title: Legal Aid Info Form
body_pt: 12
documenso:
  title: Legal Aid Info Form - Example
fields:
  la_car:
    type: DROPDOWN
    label: Do you own a car?
    options:
    - 'No'
    - 'Yes'
    required: true
  la_car_make:
    type: TEXT
    label: Make of the car
    placeholder: e.g. Ford
  la_car_model:
    type: TEXT
    label: Car model
    placeholder: e.g. Fiesta
  la_car_reg:
    type: TEXT
    label: Car registration
    chars: 8
  la_car_bought:
    type: TEXT
    label: Date of purchase
    placeholder: DD/MM/YYYY
    chars: 10
  la_car_price:
    type: TEXT
    label: Amount paid (£), numbers only
    placeholder: e.g. 12000
    chars: 10
  la_car_financed:
    type: DROPDOWN
    label: Is it financed?
    options:
    - 'No'
    - 'Yes'
  la_car_owed:
    type: TEXT
    label: If financed, outstanding balance (£), numbers only
    placeholder: e.g. 4000
    chars: 10
  la_other_car:
    type: DROPDOWN
    label: Do you use another person's car?
    options:
    - 'No'
    - 'Yes'
    required: true
  la_other_car_owner:
    type: TEXT
    label: Name of the owner
  la_valuables:
    type: DROPDOWN
    label: Do you own assets or jewellery worth over £500?
    options:
    - 'No'
    - 'Yes'
    required: true
  la_valuables_detail:
    type: TEXT
    label: If Yes, what are they and their approximate value (£)?
    placeholder: e.g. gold ring, £800
    chars: 80
  la_home:
    type: DROPDOWN
    label: Is the property you live in rented, owned or mortgaged?
    options:
    - Rented
    - Owned
    - Mortgaged
    required: true
  la_home_owner:
    type: DROPDOWN
    label: Who owns the property you live in?
    options:
    - Landlord
    - Sole ownership
    - Joint ownership
    - Other
    required: true
  la_home_equity:
    type: TEXT
    label: 'Only if you own part of it: your share of the equity (%)'
    chars: 5
  la_home_value:
    type: TEXT
    label: Current market value of the property (£), numbers only
    placeholder: e.g. 250000
    chars: 12
  la_home_mortgage:
    type: TEXT
    label: Amount outstanding of any mortgage or loans secured on the property (£),
      numbers only
    placeholder: e.g. 120000
    chars: 12
  la_home_shared_ownership:
    type: DROPDOWN
    label: Is the property part owned (shared ownership)?
    options:
    - 'No'
    - 'Yes'
  la_home_third_party:
    type: DROPDOWN
    label: Is the property part owned (shared ownership)?
    options:
    - 'No'
    - 'Yes'
  la_home_share:
    type: TEXT
    label: Your share of the property (%)
    chars: 5
  la_home_possession:
    type: DROPDOWN
    label: Is the property, or has it been, subject to possession proceedings?
    options:
    - 'No'
    - 'Yes'
  la_home_deferred:
    type: DROPDOWN
    label: Do you have a deferred interest in the property?
    options:
    - 'No'
    - 'Yes'
  la_benefits:
    type: DROPDOWN
    label: Do you receive any benefits?
    options:
    - 'No'
    - 'Yes'
    required: true
  la_benefits_detail:
    type: TEXT
    label: Which benefits do you receive, and how much a week or month (£)?
    placeholder: e.g. Universal Credit, £400 a month
    chars: 80
  la_employed:
    type: DROPDOWN
    label: Are you employed?
    options:
    - 'No'
    - 'Yes'
    required: true
  la_employer:
    type: TEXT
    label: Employer's name
  la_job_title:
    type: TEXT
    label: Job title
  la_job_started:
    type: TEXT
    label: Date the job started (required if you are employed)
    placeholder: DD/MM/YYYY
    chars: 10
  la_hours:
    type: TEXT
    label: Hours worked per week (required if you are employed)
    chars: 6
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

# Legal Aid Info Form: {{title_name}}

| | |
|----|----------------------|
| Do you own a car? | {{la_car}} |
| Make of the car | {{la_car_make}} |
| Car model | {{la_car_model}} |
| Car registration | {{la_car_reg}} |
| Date of purchase | {{la_car_bought}} |
| Amount paid (£), numbers only | {{la_car_price}} |
| Is it financed? | {{la_car_financed}} |
| If financed, outstanding balance (£), numbers only | {{la_car_owed}} |
| Do you use another person's car? | {{la_other_car}} |
| Name of the owner | {{la_other_car_owner}} |
| Do you own assets or jewellery worth over £500? | {{la_valuables}} |
| If Yes, what are they and their approximate value (£)? | {{la_valuables_detail}} |
| Is the property you live in rented, owned or mortgaged? | {{la_home}} |
| Who owns the property you live in? | {{la_home_owner}} |
| Only if you own part of it: your share of the equity (%) | {{la_home_equity}} |



| | |
|----|----------------------|
| Current market value of the property (£), numbers only | {{la_home_value}} |
| Amount outstanding of any mortgage or loans secured on the property (£), numbers only | {{la_home_mortgage}} |
| Is the property part owned (shared ownership)?| {{la_home_shared_ownership}} |
| Is the property part owned (shared ownership)?| {{la_home_third_party}} |
| Your share of the property (%) | {{la_home_share}} |
| Is the property, or has it been, subject to possession proceedings? | {{la_home_possession}} |
| Do you have a deferred interest in the property? | {{la_home_deferred}} |
| Do you receive any benefits? | {{la_benefits}} |
| Which benefits do you receive, and how much a week or month (£)? | {{la_benefits_detail}} |
| Are you employed? | {{la_employed}} |
| Employer's name | {{la_employer}} |
| Job title | {{la_job_title}} |
| Date the job started (required if you are employed) | {{la_job_started}} |
| Hours worked per week (required if you are employed) | {{la_hours}} |
| Your full name | {{signer_name}} |



| | |
|----|----------------------|
| Signature | {{signature}} |
| Date signed | {{signed_date}} |
