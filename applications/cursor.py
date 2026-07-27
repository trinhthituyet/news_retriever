"""Persistence for the collection cursor stored in config.txt."""

import os

from applications.config import CONFIG_PATH, NO_LOWER_BOUND


def get_last_retrieved_day() -> str:
    """Read LAST_DAY_RETRIEVED from config.txt, or NO_LOWER_BOUND if absent."""
    if not os.path.exists(CONFIG_PATH):
        return NO_LOWER_BOUND
    with open(CONFIG_PATH) as f:
        for line in f:
            if line.startswith("LAST_DAY_RETRIEVED"):
                return line.strip().split("=", 1)[1]
    return NO_LOWER_BOUND


def set_last_retrieved_day(value: str) -> None:
    """Write LAST_DAY_RETRIEVED=<value> to config.txt, updating in place."""
    lines = []
    if os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH) as f:
            lines = f.readlines()

    for i, line in enumerate(lines):
        if line.startswith("LAST_DAY_RETRIEVED"):
            lines[i] = f"LAST_DAY_RETRIEVED={value}\n"
            break
    else:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines.append(f"LAST_DAY_RETRIEVED={value}\n")

    with open(CONFIG_PATH, "w") as f:
        f.writelines(lines)
