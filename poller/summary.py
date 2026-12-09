"""Plain-English description of one reading. Used by the dry run."""

from __future__ import annotations

from poller.model import Sample
from poller.registers import alarm_description


def summarise(sample: Sample) -> str:
    compressor = sample.raw("1A01") or 0
    valve = sample.raw("1A07")
    running = compressor >= 0.5
    sentences: list[str] = []
    if running and valve is not None and valve >= 0.5:
        sentences.append("The heat pump is running, heating the hot water.")
    elif running and valve is not None and valve < 0.5:
        sentences.append("The heat pump is running, heating the house.")
    elif running:
        sentences.append("The heat pump is running.")
    else:
        sentences.append("The heat pump is idle.")
        if valve is not None and valve >= 0.5:
            sentences.append("The diverter valve is on hot water.")
        elif valve is not None and valve < 0.5:
            sentences.append("The diverter valve is on heating.")

    if sample.status.alarm_active:
        code = sample.status.alarm_code
        if code is None:
            code_reg = sample.raw("BA91")
            code = int(code_reg) if code_reg is not None else None
        description = alarm_description(code) if code is not None else None
        if description and code is not None:
            sentences.append(f"It is alarming: {description[0].lower()}{description[1:]} (code {code}).")
        elif sample.status.alarm_text:
            sentences.append(f"It is alarming: {sample.status.alarm_text}.")
        else:
            sentences.append("It is alarming.")
    else:
        sentences.append("There is no active alarm.")

    boost = sample.raw("7209")
    if boost is not None and boost > 0:
        minutes = int(round(boost))
        sentences.append(f"Hot water boost is active, {minutes} min left.")
    else:
        sentences.append("No hot water boost.")

    add1 = sample.raw("1A02") or 0
    add2 = sample.raw("1A03") or 0
    if add1 >= 0.5 or add2 >= 0.5:
        sentences.append("The electric heater is on.")
    return " ".join(sentences)
