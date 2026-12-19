// A correction can only refer to the last short Rime commit in this field.
// Never read deleted text out of the application's buffer.
class Retype {
    std::optional<Anchor> origin;
    std::string typed, original, word;
    size_t kept = 0, observed = 0;
    bool inserted = false, replacing = false;
    Clock::time_point deadline{}, resetUntil{}, motionUntil{};
    std::unique_ptr<EventSourceTime> timer;

    size_t length() const { return word.size() / 3; }
    void arm() {
        deadline = Clock::now() + std::chrono::seconds(8);
        timer->setNextInterval(8000000);
        timer->setOneShot();
    }
    bool matches(const Anchor &at, size_t count) const {
        if (!at.cursor || *at.cursor != *origin->cursor + count)
            return false;
        auto expected = origin->text + word.substr(0, count * 3);
        if (expected.size() > 36)
            expected.erase(0, expected.size() - 36);
        return at.text == expected;
    }

  public:
    void init(Instance *owner) {
        timer = owner->eventLoop().addTimeEvent(CLOCK_MONOTONIC, now(CLOCK_MONOTONIC), 1000,
                                               [this](EventSourceTime *, uint64_t) {
                                                   clear();
                                                   return true;
                                               });
        timer->setEnabled(false);
    }
    void clear() {
        origin.reset();
        typed.clear();
        original.clear();
        word.clear();
        resetUntil = motionUntil = {};
        if (timer)
            timer->setEnabled(false);
    }
    bool active() const { return origin.has_value(); }
    bool changedSpelling(const std::string &input) const {
        if (!origin || !replacing || observed != kept || Clock::now() >= deadline)
            return false;
        return kept ? !original.ends_with(input) : singleEdit(typed, input);
    }
    void remember(const Anchor &at, const std::string &input, const std::string &code,
                  const std::string &value) {
        clear();
        if (input.empty() || input.size() > 64 || !isHan(value, 12, 1))
            return;
        origin = at.cursor ? at : Anchor{};
        typed = input;
        original = code;
        word = value;
        kept = observed = length();
        inserted = !at.cursor;
        replacing = false;
        arm();
    }
    void moved(const std::optional<Anchor> &at, bool geometry = false) {
        if (!origin)
            return;
        if (!at || Clock::now() >= deadline || bool(at->cursor) != bool(origin->cursor))
            return clear();
        if (!origin->cursor) {
            // A client without a text interface may move its caret once
            // for the backspace it just processed, or for a new preedit.
            if (geometry && Clock::now() > motionUntil)
                clear();
            if (geometry)
                motionUntil = {};
            return;
        }
        // A client may report the old position once before inserting the
        // commit. It must acknowledge that commit before deletion begins.
        if (!inserted && *at == *origin)
            return;
        size_t visible = *at->cursor - *origin->cursor;
        if (visible < kept || visible > observed || !matches(*at, visible))
            return clear();
        observed = visible;
        inserted = true;
        if (observed == kept)
            resetUntil = {};
    }
    bool deletionReset() const {
        // GTK can reset the IM immediately after an unhandled backspace
        // and before reporting the shorter text. Only that gap is allowed.
        return origin && origin->cursor && !replacing && observed > kept &&
               Clock::now() < resetUntil;
    }
    void key(const Key &key, bool composing, const std::optional<Anchor> &at) {
        moved(at);
        if (!origin)
            return;
        if (!composing && !replacing && key.check(FcitxKey_BackSpace)) {
            if (!inserted || !kept)
                return clear();
            if (kept == length())
                arm();
            --kept;
            if (!origin->cursor)
                observed = kept;
            resetUntil = motionUntil = Clock::now() + std::chrono::milliseconds(250);
            return;
        }
        auto sym = key.sym();
        bool letter = !key.states() && sym >= FcitxKey_a && sym <= FcitxKey_z;
        if (kept == length() || (!composing && !letter) ||
            key.states().test(KeyState::Ctrl) || key.states().test(KeyState::Alt) ||
            sym == FcitxKey_Escape || sym == FcitxKey_Delete || sym == FcitxKey_Return ||
            sym == FcitxKey_Left || sym == FcitxKey_Right || sym == FcitxKey_Home ||
            sym == FcitxKey_End)
            return clear();
        replacing = true;
        motionUntil = Clock::now() + std::chrono::milliseconds(250);
    }
    std::string feedback(const Anchor &at, const std::string &code, const std::string &value,
                         InputContext *ic, const std::string &fallback) {
        moved(at);
        if (!origin || !replacing || observed != kept || code.empty() || code.size() > 64 ||
            value.empty() || value.size() > 36 || !isHan(word.substr(0, kept * 3) + value, 12, 1) ||
            (!kept && typed != code && !singleEdit(typed, code)))
            return fallback;
        auto data = "^\t" + typed + "\t" + original + "\t" + word + "\t" + std::to_string(kept) +
                    "\t" + code + "\t" + value + "\t" + origin->text + "\t" + topicTarget(ic, *origin);
        return fallback.empty() ? data : data + "\t" + fallback;
    }
};
