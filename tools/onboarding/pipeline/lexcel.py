from __future__ import annotations

import sys
from pathlib import Path

_TOOLS = Path(__file__).resolve().parents[2]
if str(_TOOLS) not in sys.path:
    sys.path.insert(0, str(_TOOLS))

from onboarding.pipeline import accreditation as _real

if __name__ == "__main__":
    raise SystemExit(_real.main())
sys.modules[__name__] = _real
