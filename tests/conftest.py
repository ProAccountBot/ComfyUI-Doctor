from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

collect_ignore = ["__init__.py"]

os.environ.setdefault("COMFYUI_DOCTOR_SKIP_REGISTER_ROUTES", "1")
