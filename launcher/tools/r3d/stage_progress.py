"""The bake stage guard's progress call, apart from process admission: bake code that reports progress imports
it from here, so no stage's key holds process_budget.py or its estimates."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "scripts/lib"))
from process_tree import progressed  # noqa: E402,F401  (the stage guard's progress contract)
