"""Check native first-page mouse targets and pagination on private ClassicUI."""
from frontend.test_apps import lab, editor, sleep, saved
from personalization.store import Personal


def select(kind, paused=False):
    with lab() as args:
        root, _, x, _ = args
        if paused:
            (root/".local/share/ai-ime/paused").touch()
        prefix = "我想换一台"
        doc, wid = editor(*args, "mousepad", prefix)
        assert x("getwindowfocus") == wid
        x("type", "--delay", "100", "dianjizhuasu" if kind == "repair" else "dianji")
        sleep(.2)
        if kind == "page":
            x("key", "Next")
            sleep(.18)
            x("key", "1")
        else:
            panel = x("search", "--onlyvisible", "--name", "^Fcitx5 Input Window$").splitlines()[-1]
            geometry = x("getwindowgeometry","--shell",panel)
            shape = dict(s.split("=", 1) for s in geometry.splitlines())
            x("mousemove","--window",panel,str(int(shape["WIDTH"])*(1 if kind in ("first","repair") else 3)//14),
              str(int(shape["HEIGHT"])//2))
            x("click", "1")
        sleep(.25)
        x("key", "ctrl+s")
        sleep(.35)
        result = saved(doc)
        if kind in ("repair", "second", "page") and not paused:
            sleep(.7)
            store = Personal(root/".local/share/ai-ime/personal")
            if kind == "repair":
                assert store.repair_count() == 1
            else:
                # The first item of a later page is still a deliberate choice.
                assert store.preferred_words("dianji") == [result[len(prefix):]], result
                store.manage("rollback")
                assert not store.preferred_words("dianji") and store.term_count() == 0
        print(kind, "paused" if paused else "enabled", result,flush=True)
        assert result.startswith(prefix) and result != prefix
        return result[len(prefix):]


if __name__ == "__main__":
    assert select("repair") == "电机转速"
    assert select("first") == "电机"
    assert select("second") == "点击"
    assert select("page", True) == "点积"
    assert select("page") not in {"点击","电机","电极","典籍","电击","惦记","奠基"}
