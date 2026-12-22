from __future__ import annotations

import re

_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,95}")


def _label(value, fallback):
    return value.strip() if isinstance(value, str) and value.isprintable() and 0 < len(value.strip()) <= 80 else fallback


def model_options(model, fixed=()):
    capabilities = model.get("capabilities")
    descriptors = capabilities.get("optionDescriptors") if isinstance(capabilities, dict) else None
    if not isinstance(descriptors, list):
        return []
    result = {}
    blocked = {item.get("id") for item in fixed}
    for entry in descriptors:
        if not isinstance(entry, dict):
            continue
        key = entry.get("id")
        if not isinstance(key, str) or not _ID.fullmatch(key) or key in blocked:
            continue
        blocked.add(key)
        if entry.get("type") == "boolean":
            values = [False, True]
        elif entry.get("type") == "select" and isinstance(entry.get("options"), list):
            values = list(dict.fromkeys(
                option["id"] for option in entry["options"]
                if isinstance(option, dict) and isinstance(option.get("id"), str)
                and option["id"].isprintable() and 0 < len(option["id"]) <= 128
            ))
        else:
            continue
        if not values:
            continue
        result[key] = {"id": key, "label": _label(entry.get("label"), key), "values": values}
        current = entry.get("currentValue")
        if type(current) is type(values[0]) and current in values:
            result[key]["default"] = current
    return list(result.values())


def valid_options(options, descriptors):
    values = {item["id"]: item["values"] for item in descriptors}
    return all(any(type(value) is type(v) and value == v for v in values.get(key, ())) for key, value in options)


def parse_options(raw):
    if not isinstance(raw, dict) or any(
        not isinstance(key, str) or not _ID.fullmatch(key) or type(value) not in (bool, str)
        or isinstance(value, str) and (not value.isprintable() or not 0 < len(value) <= 128)
        for key, value in raw.items()
    ):
        raise ValueError("Invalid T3 model options")
    return tuple(sorted(raw.items()))
