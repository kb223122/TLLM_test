#!/usr/bin/env python3
"""Revised ThermoLLM: no direct KG, retain rolling history + derived knowledge.

Uses the common runtime so simulator, constraints, fallback and logging are identical.
The impact and five-step flags remain independently configurable.
"""
import os
import runpy
from pathlib import Path

def main():
    os.environ["THERMOLLM_REVISED"] = "1"
    os.environ["THERMOLLM_CONTROL_CONTEXT"] = "no_direct_kg"
    runpy.run_path(str(Path(__file__).with_name("controller.py")), run_name="__main__")

if __name__ == "__main__":
    main()
