from __future__ import annotations

import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from src.intelligence_safety import apply_safety_patch

apply_safety_patch()

from src.intelligence_policy import apply_policy_patch

apply_policy_patch()

# Persist CREATE/UPDATE/NOOP classification on source article pages and skip
# already-classified articles on subsequent runs. Apply before importing main so
# pipeline globals resolve to the patched functions at runtime.
from src.intelligence_processing import apply_processing_patch

apply_processing_patch()

from src.intelligence_pipeline import main, run  # run is invoked by the Windows portable runner


if __name__ == "__main__":
    raise SystemExit(main())
