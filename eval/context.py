"""Offline, manually supplied context. Compact ranking retains the rightmost characters."""


def compose(current, previous="", topic=""):
    context = previous.strip() or topic.strip()
    if not context:
        return current
    return context.rstrip("。？！?!，,") + "，" + current if current else context
