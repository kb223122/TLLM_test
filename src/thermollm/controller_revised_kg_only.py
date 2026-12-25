"""E2: kg_retriever.py for current physical context.
experiment.py reads experiment_config.py and runs Sinergym or a saved trace.
experiment_control.py combines observations and kg_retriever.py for current physical context
with experiment_prompt.md, then validates the selected action.
experiment_log.py records calls, confirmed transitions and metrics.
"""

import os
import runpy
from pathlib import Path


def main():
    os.environ["THERMOLLM_REVISED"] = "1"
    os.environ["THERMOLLM_CONTROL_CONTEXT"] = "E2"
    runpy.run_path(
        str(Path(__file__).with_name("experiment.py")),
        run_name="__main__",
        init_globals={"ARM": "E2"},
    )


if __name__ == "__main__":
    main()
