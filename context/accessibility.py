"""Read one approved label in one focused frame. Run as a time-limited worker."""
import os
import sys


def previous(pid, label):
    import gi
    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi as A
    A.set_timeout(150, 300)
    A.init()
    desktop = A.get_desktop(0)
    apps = [node for node in desktop if node and node.get_process_id() == pid]
    if len(apps) != 1:
        return ""
    S, R = A.StateType, A.Role

    def visible(node):
        states = node.get_state_set()
        return states.contains(S.SHOWING) and states.contains(S.VISIBLE)

    frames = [node for node in apps[0] if node and node.get_role() == R.FRAME and visible(node)
              and node.get_state_set().contains(S.ACTIVE)]
    if len(frames) != 1:
        return ""
    stack = [frames[0]]
    matches, focused = [], []
    count = 0
    while stack:
        node = stack.pop()
        count += 1
        if count > 96 or node.get_process_id() != pid:
            return ""
        if not visible(node):
            continue
        role = node.get_role()
        if node.get_state_set().contains(S.FOCUSED):
            focused.append(role)
        if role == R.LABEL and node.get_name() == label:
            matches.append(node)
        if node.get_child_count() > 64:
            return ""
        stack.extend(child for child in node if child)
    if focused != [R.TEXT] or len(matches) != 1:
        return ""
    node = matches[0]
    size = A.Text.get_character_count(node)
    return A.Text.get_text(node, max(0, size-64), size) if size > 0 else ""


if __name__ == "__main__":
    if os.environ.get("AI_IME_FIXTURE") != "1":
        raise SystemExit("Use python3 -m context.probe")
    try:
        print(previous(int(sys.argv[1]), sys.argv[2]), end="")
    except Exception:
        # Do not surface a D-Bus exception containing text from an application.
        sys.exit(1)
