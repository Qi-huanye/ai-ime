// One or two full-word repairs share Rime's numbered menu. Rime keeps the
// composition until a choice is made. Original items spill onto the next
// page, including at the end of a partially filled last page.
struct LocalRepair {
    std::string typed, code, word;
};

struct Repair {
    int position;
    std::string word, code;
    // -2 spelling edit, -1 whole-input synthesis, otherwise a Rime bulk index.
    int source = -2;
    std::optional<LocalRepair> part = std::nullopt;
    bool phrase() const { return source != -2; }
};

bool isHan(const std::string &word, size_t maxLength = 6, size_t minimum = 2) {
    if (word.size() < minimum * 3 || word.size() > maxLength * 3 || !utf8::validate(word))
        return false;
    for (auto it = word.begin(); it != word.end();) {
        uint32_t cp;
        it = utf8::getNextChar(it, word.end(), &cp);
        if (cp < 0x4e00 || cp > 0x9fff)
            return false;
    }
    return true;
}

bool singleEdit(std::string_view a, std::string_view b, size_t limit = 24) {
    if (a.size() < 4 || a.size() > limit || b.size() < 3 || b.size() > limit ||
        b.find_first_not_of("abcdefghijklmnopqrstuvwxyz") != std::string_view::npos)
        return false;
    while (!a.empty() && !b.empty() && a.front() == b.front()) {
        a.remove_prefix(1);
        b.remove_prefix(1);
    }
    if (a.size() != b.size())
        return a.size() > b.size() ? a.substr(1) == b : b.substr(1) == a;
    return !a.empty() &&
           (a.substr(1) == b.substr(1) ||
            (a.size() >= 2 && a[0] == b[1] && a[1] == b[0] && a.substr(2) == b.substr(2)));
}

// The worker specifies a single changed span. Reconstruct its full reading
// from the current preedit so a stale or partial key cannot be committed.
std::optional<Repair> sentenceRepair(std::string field, const std::string &key) {
    if (field.size() > 160 || field.size() < 20 || field[0] != '%' ||
        (field[1] < '0' || field[1] > '2') || field[2] != ':' ||
        std::count(field.begin(), field.end(), ':') != 5)
        return std::nullopt;
    std::replace(field.begin(), field.end(), ':', ' ');
    std::istringstream in(field.substr(3));
    std::string word;
    LocalRepair part;
    size_t at;
    if (!(in >> word >> at >> part.typed >> part.code >> part.word) || !in.eof() ||
        !isHan(word, 24, 4) || !isHan(part.word) || word.size() <= part.word.size() ||
        word.find(part.word) == std::string::npos || at > key.size() ||
        key.compare(at, part.typed.size(), part.typed) != 0 || !singleEdit(part.typed, part.code))
        return std::nullopt;
    auto code = key;
    code.replace(at, part.typed.size(), part.code);
    if (!singleEdit(key, code, 64))
        return std::nullopt;
    return Repair{field[1]-'0', word, code, -2, part};
}

enum class Choice { Pick, Space, Dismiss };
using OnRepair = std::function<void(InputContext *, Repair, Choice)>;

class RepairWord final : public CandidateWord {
    Repair repair;
    OnRepair action;

  public:
    RepairWord(const Repair &r, OnRepair callback)
        : CandidateWord(Text(r.word)), repair(r), action(std::move(callback)) {}
    void select(InputContext *ic) const override { act(ic, Choice::Pick); }
    bool phrase() const { return repair.phrase(); }
    void act(InputContext *ic, Choice how) const {
        // reset() can synchronously release the panel and its candidate words.
        auto keep = action;
        keep(ic, repair, how);
    }
};

struct RepairMenu {
    std::vector<Repair> fixes;
    int cursor = 0;
    OnRepair action;
};

class CorrectedPage final : public CandidateList,
                            public PageableCandidateList,
                            public BulkCandidateList,
                            public BulkCursorCandidateList,
                            public ActionableCandidateList {
    InputContext *input;
    std::shared_ptr<CandidateList> raw;
    std::shared_ptr<RepairMenu> state;
    std::vector<std::unique_ptr<RepairWord>> added;
    std::vector<int> head;
    int width;
    int recalled = -1;
    int count = 0;

    int base() const { return state->cursor / width * width; }
    int source(int i) const {
        if (i < 0)
            throw std::invalid_argument("Invalid candidate");
        if (i < int(head.size()))
            return head[i];
        auto n = i - int(head.size()) + width;
        return n + (recalled >= width && n >= recalled);
    }
    bool exists(int i) const {
        if (i < 0)
            return false;
        if (i < int(head.size()))
            return true;
        if (!raw->toPageable()->hasNext())
            return false;
        try {
            raw->toBulk()->candidateFromAll(source(i));
            return true;
        } catch (const std::invalid_argument &) {
            return false;
        }
    }
    void resize() {
        if (!base()) {
            count = width;
            return;
        }
        count = 0;
        while (count < width && exists(base() + count))
            ++count;
    }
    void move(int i) {
        if (exists(i))
            setGlobalCursorIndex(i);
        input->updateUserInterface(UserInterfaceComponent::InputPanel);
    }
    void select(int i, bool space) {
        const auto &item = candidate(i);
        if (space && !state->cursor) {
            if (auto *r = dynamic_cast<const RepairWord *>(&item)) {
                r->act(input, Choice::Space);
                return;
            }
        }
        item.select(input);
    }

  public:
    CorrectedPage(InputContext *ic, std::shared_ptr<CandidateList> menu, const PageId &page,
                  const std::vector<int> &order, std::shared_ptr<RepairMenu> saved)
        : input(ic), raw(std::move(menu)), state(std::move(saved)), head(order),
          width(raw->size()) {
        setBulk(this);
        setBulkCursor(this);
        setPageable(this);
        setActionable(this);
        for (const auto &fix : state->fixes) {
            if (fix.source >= 0) {
                // Move the original candidate object, not a copy of its text.
                // The page it came from skips exactly this one source item.
                std::erase(head, fix.source);
                recalled = fix.source;
                head.insert(head.begin() + std::min(int(head.size()), fix.position), fix.source);
                continue;
            }
            // Rime sometimes offers the corrected text as a partial conversion.
            // A full-spelling repair must consume all the letters, exactly once.
            auto same = std::find_if(head.begin(), head.end(),
                                     [&](int i) { return i >= 0 && page.words[i] == fix.word; });
            if (same != head.end())
                head.erase(same);
            added.push_back(std::make_unique<RepairWord>(fix, state->action));
            head.insert(head.begin() + std::min(int(head.size()), fix.position),
                        -int(added.size()));
        }
        // A simultaneous context promotion and a spelling repair must
        // never move Rime's original first choice past the second slot.
        auto leader = std::find_if(head.begin(), head.end(), [&](int id) {
            return !id || (id < 0 && state->fixes[-id - 1].word == page.words[0]);
        });
        if (leader != head.end() && leader - head.begin() > 1)
            std::rotate(head.begin() + 1, leader, leader + 1);
        if (!exists(state->cursor))
            state->cursor = 0;
        resize();
    }
    const Text &label(int i) const override { return raw->label(i); }
    const CandidateWord &candidate(int i) const override { return candidateFromAll(base() + i); }
    int size() const override { return count; }
    int cursorIndex() const override { return state->cursor - base(); }
    CandidateLayoutHint layoutHint() const override { return raw->layoutHint(); }
    int totalSize() const override {
        auto n = raw->toBulk()->totalSize();
        return n < 0 ? -1 : n + int(head.size()) - width - (recalled >= width);
    }
    const CandidateWord &candidateFromAll(int i) const override {
        int n = source(i);
        if (n < 0)
            return *added.at(-n - 1);
        return n < width ? raw->candidate(n) : raw->toBulk()->candidateFromAll(n);
    }
    int globalCursorIndex() const override { return state->cursor; }
    void setGlobalCursorIndex(int i) override {
        if (exists(i)) {
            int previous = base();
            state->cursor = i;
            if (previous != base())
                resize();
        }
    }
    std::shared_ptr<CandidateList> original() const { return raw; }
    bool hasPrev() const override { return base() > 0; }
    bool hasNext() const override { return exists(base() + width); }
    int currentPage() const override { return base() / width; }
    bool usedNextBefore() const override { return hasPrev(); }
    void next() override { move(base() + width); }
    void prev() override { move(std::max(0, base() - width)); }
    bool hasAction(const CandidateWord &item) const override {
        return dynamic_cast<const RepairWord *>(&item) ||
               (raw->toActionable() && raw->toActionable()->hasAction(item));
    }
    std::vector<CandidateAction> candidateActions(const CandidateWord &item) const override {
        if (auto *r = dynamic_cast<const RepairWord *>(&item)) {
            CandidateAction action;
            action.setId(0);
            action.setText(r->phrase() ? "减少此短语" : "减少此纠错");
            return {action};
        }
        return raw->toActionable() ? raw->toActionable()->candidateActions(item)
                                   : std::vector<CandidateAction>();
    }
    void triggerAction(const CandidateWord &item, int id) override {
        if (auto *r = dynamic_cast<const RepairWord *>(&item)) {
            if (id == 0)
                r->act(input, Choice::Dismiss);
        } else if (raw->toActionable())
            raw->toActionable()->triggerAction(item, id);
    }
    bool key(KeyEvent &event) {
        auto k = event.key();
        auto s = k.sym();
        bool space = k.check(FcitxKey_space);
        if (space || (!k.states() && s >= FcitxKey_0 && s <= FcitxKey_9)) {
            int i = space ? cursorIndex() : s == FcitxKey_0 ? 9 : s - FcitxKey_1;
            if (i >= size())
                return false;
            event.filterAndAccept();
            select(i, space);
            return true;
        }
        if (k.check(FcitxKey_Delete, KeyState::Ctrl)) {
            event.filterAndAccept();
            triggerAction(candidate(cursorIndex()), 0);
            return true;
        }
        bool forward =
            k.check(FcitxKey_Down) || k.check(FcitxKey_Tab) || k.check(FcitxKey_N, KeyState::Ctrl);
        bool backward = k.check(FcitxKey_Up) || k.check(FcitxKey_Tab, KeyState::Shift) ||
                        k.check(FcitxKey_ISO_Left_Tab) || k.check(FcitxKey_P, KeyState::Ctrl);
        bool pageDown = k.check(FcitxKey_Page_Down) || k.check(FcitxKey_equal) ||
                        k.check(FcitxKey_period) || k.check(FcitxKey_V, KeyState::Ctrl);
        bool pageUp = k.check(FcitxKey_Page_Up) || k.check(FcitxKey_minus) ||
                      (hasPrev() && k.check(FcitxKey_comma)) ||
                      k.check(FcitxKey_Y, KeyState::Ctrl) || k.check(FcitxKey_V, KeyState::Alt);
        if (forward || backward || pageDown || pageUp) {
            event.filterAndAccept();
            if (forward || backward)
                move(state->cursor + (forward ? 1 : -1));
            else if (pageDown)
                next();
            else
                prev();
            return true;
        }
        // Let Rime translate punctuation after committing the visible selection.
        if ((!k.states() || k.states() == KeyState::Shift) && s < 128 &&
            std::string_view(",;:!?/\\[]{}()<>\"~@#$%^&*_+|").find(char(s)) !=
                std::string_view::npos)
            select(cursorIndex(), true);
        return false;
    }
};
