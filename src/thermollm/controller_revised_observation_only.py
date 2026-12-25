"""E1: current observation only.
experiment.py reads experiment_config.py and runs Sinergym or a saved trace.
experiment_control.py combines observations and current observation only
with experiment_prompt.md, then validates the selected action.
experiment_log.py records calls, confirmed transitions and metrics.
"""

import os
import runpy
from pathlib import Path


def main():
    os.environ["THERMOLLM_REVISED"] = "1"
    os.environ["THERMOLLM_CONTROL_CONTEXT"] = "E1"
    runpy.run_path(
        str(Path(__file__).with_name("experiment.py")),
        run_name="__main__",
        init_globals={"ARM": "E1"},
    )


if __name__ == "__main__":
    main()
