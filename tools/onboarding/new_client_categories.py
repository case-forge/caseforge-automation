from __future__ import annotations

from typing import NamedTuple

import firm_profile

LIVE_ROOT = firm_profile.load_profile().library_root


class Category(NamedTuple):
    key: str
    label: str
    folder: str

    @property
    def flag(self) -> str:
        return f"cat_{self.key}"

    @property
    def parent_path(self) -> str:
        return f"{LIVE_ROOT}/{self.folder}"


CATEGORIES: tuple[Category, ...] = (
    Category("nmo_cao", "NMO-CAO", "Clients - NMO-CAO"),
    Category("care_proceedings", "Care Proceedings", "Clients - Care-Proceedings"),
    Category("immigration", "Immigration", "Clients - Immigration"),
    Category("divorce_financial", "Divorce", "Clients-Divorce-Financial"),
    Category("ila", "ILA", "Clients-ILA"),
    Category("litigation", "Litigation", "Clients-Litigation"),
    Category("crime", "Crime", "2A-Z - Crime"),
    Category("housing", "Housing", "2A-Z - Housing"),
    Category("probate", "Probate", "2A-Z - Probate"),
    Category("employment", "Employment", "3A-Z Employment"),
)

BY_KEY: dict[str, Category] = {c.key: c for c in CATEGORIES}

NCF_MATTER_TYPE_FLAGS: dict[str, tuple[str, str]] = {
    "non-molestation order": ("ncf_nmo", "NMO"),
    "occupation order": ("ncf_occupation", "OO"),
    "child arrangements order": ("ncf_cao", "CAO"),
    "prohibited steps / specific issue order": ("ncf_pso_sio", "PSO / SIO"),
    "divorce / financial remedy": ("ncf_divorce", "Divorce"),
    "employment": ("ncf_employment", "Employment"),
    "personal injury / clinical negligence": ("ncf_pi_cn", "PI / CN"),
}

PILL_LABELS: dict[str, str] = {
    **{c.flag: c.label for c in CATEGORIES},
    **{flag: label for flag, label in NCF_MATTER_TYPE_FLAGS.values()},
    "cat_care_proceedings": "PLO",
    "cat_immigration": "Immigration",
    "cat_housing": "Housing",
}

SOURCE_PRIVATE_FLAG = "src_private"
SOURCE_LABELS: dict[str, str] = {SOURCE_PRIVATE_FLAG: "Private"}
