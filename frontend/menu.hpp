// A view over the original Rime objects. Labels belong to display positions,
// whereas text, comments, selection, deletion and learning belong to the words.
class RankedPage final : public CandidateList,
                         public BulkCandidateList,
                         public BulkCursorCandidateList {
    std::shared_ptr<CandidateList> raw;
    std::vector<int> order;
    int offset;
    int cursor;

  public:
    RankedPage(std::shared_ptr<CandidateList> menu, const std::vector<int> &permutation, int base,
               int initial)
        : raw(std::move(menu)), order(permutation), offset(base), cursor(initial) {
        setPageable(raw->toPageable());
        setActionable(raw->toActionable());
        setBulk(this);
        setBulkCursor(this);
        if (cursor >= 0 && cursor < size() && raw->cursorIndex() != order[cursor])
            raw->toBulkCursor()->setGlobalCursorIndex(offset + order[cursor]);
    }
    const Text &label(int i) const override { return raw->label(i); }
    const CandidateWord &candidate(int i) const override { return raw->candidate(order.at(i)); }
    int size() const override { return raw->size(); }
    int cursorIndex() const override { return cursor; }
    CandidateLayoutHint layoutHint() const override { return raw->layoutHint(); }
    int totalSize() const override { return raw->toBulk()->totalSize(); }
    const CandidateWord &candidateFromAll(int i) const override {
        if (i >= offset && i - offset < size())
            i = offset + order[i - offset];
        return raw->toBulk()->candidateFromAll(i);
    }
    int globalCursorIndex() const override { return cursor < 0 ? -1 : offset + cursor; }
    void setGlobalCursorIndex(int i) override {
        if (i >= offset && i - offset < size()) {
            cursor = i - offset;
            i = offset + order[cursor];
        }
        raw->toBulkCursor()->setGlobalCursorIndex(i);
    }
    // Keep Fcitx's native space/commit path. A numbered selection uses
    // RimeCandidateWord::select, identical to a click on the displayed item.
    bool key(InputContext *ic, KeyEvent &event) {
        auto k = event.key();
        auto s = k.sym();
        if (!k.states() && s >= FcitxKey_0 && s <= FcitxKey_9) {
            int i = s == FcitxKey_0 ? 9 : s - FcitxKey_1;
            if (i < size() && label(i).toString() == std::string(1, char(s)) + " ") {
                event.filterAndAccept();
                candidate(i).select(ic);
                return true;
            }
        }
        bool next =
            k.check(FcitxKey_Down) || k.check(FcitxKey_Tab) || k.check(FcitxKey_N, KeyState::Ctrl);
        bool prev = k.check(FcitxKey_Up) || k.check(FcitxKey_Tab, KeyState::Shift) ||
                    k.check(FcitxKey_P, KeyState::Ctrl);
        if (cursor < 0)
            return false;
        if (next || prev) {
            int i = cursor + (next ? 1 : -1);
            if (i >= 0 && i < size()) {
                event.filterAndAccept();
                setGlobalCursorIndex(offset + i);
                ic->updateUserInterface(UserInterfaceComponent::InputPanel);
                return true;
            }
            if ((prev && !toPageable()->hasPrev()) || (next && !toPageable()->hasNext())) {
                // At the end of the list Rime cannot advance. Leave the
                // displayed cursor and its underlying highlight together.
                event.filterAndAccept();
                return true;
            }
        }
        bool forward = next || k.check(FcitxKey_Page_Down) || k.check(FcitxKey_equal) ||
                       k.check(FcitxKey_period) || k.check(FcitxKey_V, KeyState::Ctrl);
        bool backward = prev || k.check(FcitxKey_Page_Up) || k.check(FcitxKey_minus) ||
                        k.check(FcitxKey_comma) || k.check(FcitxKey_Y, KeyState::Ctrl) ||
                        k.check(FcitxKey_V, KeyState::Alt);
        if (backward && !toPageable()->hasPrev() && !k.check(FcitxKey_comma)) {
            // PageUp on the first page takes Rime to the first item.
            event.filterAndAccept();
            setGlobalCursorIndex(offset);
            ic->updateUserInterface(UserInterfaceComponent::InputPanel);
            return true;
        }
        // Let Rime handle crossing page boundaries starting at the visible
        // position, rather than the underlying index of the promoted word.
        if ((forward && toPageable()->hasNext()) || (backward && toPageable()->hasPrev()))
            raw->toBulkCursor()->setGlobalCursorIndex(offset + cursor);
        return false;
    }
};

struct PageId {
    std::string key, converted;
    std::vector<std::string> words;
    int offset = 0;
    bool operator==(const PageId &) const = default;
};

std::string hanWord(const CandidateWord &word) {
    if (word.isPlaceHolder())
        return "-";
    auto text = word.text().toString();
    if (text.empty() || text.size() > 72 || !utf8::validate(text))
        return "-";
    for (auto it = text.begin(); it != text.end();) {
        uint32_t cp;
        it = utf8::getNextChar(it, text.end(), &cp);
        if (cp < 0x4e00 || cp > 0x9fff)
            return "-";
    }
    return text;
}

// The Rime addon doesn't expose a page number. Verify adjacent page offsets
// against the actual global list before using the global highlight API.
class PageLocation {
    int width = 0, base = 0;

  public:
    int offset(const CandidateList &list) {
        if (!list.toPageable()->hasPrev()) {
            width = list.size();
            return base = 0;
        }
        if (!width)
            return -1;
        if (int page = list.toPageable()->currentPage(); page >= 0)
            return base = page * width;
        for (int pos : {base, base + width, base - width}) {
            if (pos <= 0 || pos > 4096)
                continue;
            try {
                bool matches = true;
                for (int i = 0; i < list.size(); ++i) {
                    if (list.toBulk()->candidateFromAll(pos + i).text().toString() !=
                        list.candidate(i).text().toString()) {
                        matches = false;
                        break;
                    }
                }
                if (matches)
                    return base = pos;
            } catch (const std::invalid_argument &) {
                // The page may have changed while navigating a partial word.
            }
        }
        return -1;
    }
};
