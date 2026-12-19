// Lifetime is owned by Companion. All methods run on the Fcitx event loop.
class Extras {
    InputContext *ic = nullptr;
    TextContext *context = nullptr;
    Instance *owner = nullptr;
    fs::path directory;
    int fd = -1;
    bool committingChoice = false;
    uint64_t revision = 0;
    std::string token, prompt, label, chosen, staged, commit;
    Retype retype;
    std::string menuCode, pickedCode, leader;
    bool segmented = false;
    struct LastPart {
        unsigned cursor;
        std::string word;
        std::deque<std::pair<std::string, std::string>> parts;
        Clock::time_point started;
        Clock::time_point until;
    };
    std::optional<LastPart> previous;
    uint64_t commitId = 0;
    struct Confirmation {
        Clock::time_point due;
        uint64_t id;
        std::string packet;
    };
    std::deque<Confirmation> confirmations;
    std::string attempt, current;
    std::optional<Anchor> editAnchor;
    bool erasing = false;
    Clock::time_point editExpiry;
    std::optional<Anchor> anchor;
    std::vector<std::string> alternatives, codes;
    size_t index = 0;
    Clock::time_point deadline;
    std::unique_ptr<EventSourceTime> learnTimer, suggestTimer, hideTimer, editTimer, partTimer;

    bool flag(const char *name) const { return access((directory / name).c_str(), F_OK) == 0; }
    bool allowed() const { return permitted(ic) && owner->inputMethod(ic) == "rime"; }
    bool valid() const {
        return !token.empty() && Clock::now() < deadline && allowed() && anchor &&
               context->read(ic) == anchor && spelling(ic->inputPanel()) == prompt &&
               (prompt.empty() ? !ic->inputPanel().candidateList() && flag("completion")
                               : bool(ic->inputPanel().candidateList()));
    }
    void sendPacket(const std::string &data) {
        send(fd, data.data(), data.size(), MSG_DONTWAIT | MSG_NOSIGNAL);
    }
    std::unique_ptr<EventSourceTime> timer(std::function<void()> callback) {
        auto t = owner->eventLoop().addTimeEvent(CLOCK_MONOTONIC, now(CLOCK_MONOTONIC) + 1000000,
                                                 1000, [callback](EventSourceTime *, uint64_t) {
                                                     callback();
                                                     return true;
                                                 });
        t->setEnabled(false);
        return t;
    }
    bool learning() const {
        return allowed() && !ic->capabilityFlags().test(CapabilityFlag::Terminal) &&
               !flag("learning-off");
    }
    void clearMenu() {
        menuCode.clear();
        leader.clear();
        segmented = false;
    }
    void rememberMenu() {
        auto &panel = ic->inputPanel();
        auto list = panel.candidateList();
        if (!learning() || !list || list->size() < 1 || !list->toPageable())
            return clearMenu();
        std::string part;
        auto input = spelling(panel, &part);
        if (input.empty() || input.size() > 64)
            return clearMenu();
        if (!part.empty()) {
            // A partial conversion is still one original composition. Only
            // retain the code if the unconverted tail is an exact suffix.
            if (!menuCode.ends_with(input) || menuCode.size() <= input.size())
                return clearMenu();
            segmented = true;
            return;
        }
        if (menuCode != input)
            clearMenu();
        menuCode = input;
        if (!list->toPageable()->hasPrev()) {
            leader = hanWord(list->candidate(0));
            if (!isHan(leader, 12, 1))
                leader.clear();
        }
    }
    std::string location(const Anchor &at) const {
        return "\t" + at.text + "\t" + topicTarget(ic, at);
    }
    std::string selection(const std::string &how, const std::string &code, const std::string &word,
                          const std::string &other, const Anchor &at) const {
        return "=\t" + how + "\t" + code + "\t" + word + "\t" + other + location(at);
    }
    void adjacent(const std::string &word, const Anchor &at, std::string &packet) {
        // Keep only our own consecutive conversions. Text supplied by the
        // client confirms their position but cannot add words to the chain.
        if (!at.cursor || !isHan(word, 6) || menuCode.empty() || menuCode.size() > 32) {
            previous.reset();
            return;
        }
        auto now = Clock::now();
        if (!previous || now >= previous->until || previous->cursor != *at.cursor ||
            now - previous->started >= std::chrono::seconds(12) || !at.text.ends_with(previous->word))
            previous = LastPart{*at.cursor, {}, {}, now, {}};
        auto &chain = *previous;
        while (chain.word.size() + word.size() > 36) {
            chain.word.erase(0, chain.parts.front().second.size());
            chain.parts.pop_front();
        }
        if (!chain.parts.empty()) {
            if (packet.empty())
                packet = selection("repeat", menuCode, word, "", at);
            if (packet.starts_with("=\t"))
                for (const auto &[code, part] : chain.parts)
                    packet += "\t" + code + "\t" + part;
        }
        chain.cursor = *at.cursor + unsigned(word.size()/3);
        chain.parts.emplace_back(menuCode, word);
        chain.word += word;
        chain.until = now + std::chrono::seconds(4);
        partTimer->setNextInterval(4000000);
        partTimer->setOneShot();
    }
    void clearEdit() {
        attempt.clear();
        current.clear();
        editAnchor.reset();
        erasing = false;
        editTimer->setEnabled(false);
    }
    void schedule() {
        if (confirmations.empty()) {
            learnTimer->setEnabled(false);
            return;
        }
        auto wait = std::chrono::duration_cast<std::chrono::microseconds>(
                        confirmations.front().due - Clock::now())
                        .count();
        learnTimer->setNextInterval(std::max<int64_t>(1, wait));
        learnTimer->setOneShot();
    }
    void queue(const std::string &packet) {
        if (confirmations.size() >= 16)
            confirmations.pop_front();
        confirmations.push_back({Clock::now() + std::chrono::milliseconds(950), commitId, packet});
        schedule();
    }
    void hide(bool redraw = true) {
        token.clear();
        alternatives.clear();
        codes.clear();
        anchor.reset();
        prompt.clear();
        if (!label.empty() && ic && ic->inputPanel().auxDown().toString() == label) {
            ic->inputPanel().setAuxDown(Text());
            label.clear();
            if (redraw)
                ic->updateUserInterface(UserInterfaceComponent::InputPanel);
        }
        label.clear();
    }
    void start(char type, const std::string &value) {
        hide();
        anchor = context->read(ic);
        if (!anchor)
            return;
        token = std::string(1, type) + std::to_string(++revision);
        prompt = spelling(ic->inputPanel());
        deadline = Clock::now() + std::chrono::seconds(8);
        hideTimer->setNextInterval(8000000);
        hideTimer->setOneShot();
        sendPacket(token + "\t" + value + location(*anchor));
    }
    void display() {
        if (!valid() || alternatives.empty())
            return;
        auto item = alternatives[index];
        label = prompt.empty() ? "AI 续写 · Tab " + item
                               : "AI " + std::to_string(index + 1) + "/" +
                                     std::to_string(alternatives.size()) + " · " + item +
                                     "   Ctrl+Enter 确认   Alt+; 换一个";
        ic->inputPanel().setAuxDown(Text(label));
        ic->updateUserInterface(UserInterfaceComponent::InputPanel);
    }

  public:
    void reconnect(int channel) {
        fd = channel;
        if (fd < 0)
            reset(ic);
    }
    bool confirming() const { return committingChoice; }
    bool changedSpelling(const std::string &input) const { return retype.changedSpelling(input); }
    void init(Instance *instance, const fs::path &dir, int channel, TextContext &text) {
        context = &text;
        owner = instance;
        directory = dir;
        fd = channel;
        retype.init(instance);
        hideTimer = timer([this] { hide(); });
        editTimer = timer([this] { clearEdit(); });
        partTimer = timer([this] { previous.reset(); });
        learnTimer = timer([this] {
            if (!learning()) {
                confirmations.clear();
                return;
            }
            while (!confirmations.empty() && Clock::now() >= confirmations.front().due) {
                sendPacket(confirmations.front().packet);
                confirmations.pop_front();
            }
            schedule();
        });
        suggestTimer = timer([this] {
            if (!commit.empty() && allowed() && flag("completion") && ic->inputPanel().empty()) {
                auto before = context->read(ic);
                if (before && before->text.ends_with(commit))
                    start('*', before->text);
            }
            commit.clear();
        });
    }
    void reset(InputContext *next = nullptr, bool clientReset = false) {
        hide(false);
        bool internal = next && next == ic && clientReset &&
                        (committingChoice || (learning() && retype.deletionReset()));
        if (!internal) {
            retype.clear();
            confirmations.clear();
            learnTimer->setEnabled(false);
        }
        ic = next;
        previous.reset();
        clearMenu();
        pickedCode.clear();
        clearEdit();
        commit.clear();
        chosen.clear();
        staged.clear();
    }
    void message(const std::string &data) {
        if (!valid())
            return;
        std::istringstream in(data);
        std::string id, word;
        if (!(in >> id) || id != token)
            return;
        while (in >> word) {
            auto split = word.find(':');
            auto code = split == std::string::npos ? std::string() : word.substr(split + 1);
            if (split != std::string::npos)
                word.resize(split);
            if ((!prompt.empty() && !isHan(word, 24)) || word.size() > 72 ||
                !utf8::validate(word) || code.size() > 33 ||
                code.find_first_not_of("abcdefghijklmnopqrstuvwxyz") != std::string::npos)
                return;
            codes.push_back(code);
            alternatives.push_back(word);
        }
        index = 0;
        display();
    }
    void stageMatch(const std::string &typed, const Repair &item, bool passive,
                    std::optional<Anchor> before = std::nullopt) {
        if (!before)
            before = context->read(ic);
        if (learning() && before && singleEdit(typed, item.code) && isHan(item.word)) {
            menuCode = typed;
            pickedCode = item.code;
            chosen = item.word;
            staged = std::string(passive ? "&\tspace\t" : "&\tpick\t") + typed + "\t" + item.code +
                     "\t" + item.word + location(*before);
        }
    }
    void nativeCommit(const std::string &typed, const Repair &item) {
        // A space on the default was already staged by keyPress. The other
        // selection path for this same Rime item is an explicit click.
        if (staged.empty())
            stageMatch(typed, item, false);
    }
    void replace(const std::string &typed, const Repair &item, Choice how) {
        auto before = context->read(ic);
        if (!allowed() || !before || spelling(ic->inputPanel()) != typed)
            return;
        auto word = item.word;
        auto code = item.code;
        auto input = typed;
        auto previous = leader;
        bool learn = learning() && !item.part && isHan(word) && singleEdit(input, code);
        bool phrase = learning() && !item.part && !input.empty() && !learn && isHan(word, 12);
        // Only the changed dictionary word can become personal feedback.
        // The rest of this sentence stays out of the correction database.
        std::string fragment;
        if (item.part && learning()) {
            const auto &p = *item.part;
            fragment = p.typed + "\t" + p.code + "\t" + p.word + location(*before);
        }
        if (how == Choice::Dismiss) {
            if (!fragment.empty())
                sendPacket("&\treject\t" + fragment);
            else if (learn)
                sendPacket("&\treject\t" + input + "\t" + code + "\t" + word + location(*before));
            else if (phrase)
                sendPacket(selection("dismiss", input, word, "", *before));
            return;
        }
        auto *target = ic;
        hide(false);
        committingChoice = true;
        if (!input.empty())
            target->reset();
        if (ic == target && allowed() && !target->inputPanel().candidateList()) {
            if (!fragment.empty()) {
                clearMenu();
                chosen = word;
                if (how == Choice::Pick)
                    staged = "&\tpick\t" + fragment;
            } else if (learn) {
                stageMatch(input, Repair{0, word, code}, how == Choice::Space, before);
            } else if (phrase) {
                menuCode = input;
                chosen = word;
                // Do not reinforce an automatically generated space default.
                if (how == Choice::Pick)
                    staged = selection(item.phrase() ? "pick" : "manual", input, word, previous, *before);
            }
            target->commitString(word);
        }
        committingChoice = false;
    }
    void populate() {
        if (ic && ic->inputPanel().candidateList()) {
            // Mouse commits can arrive just after the menu disappears.
            rememberMenu();
            if (editAnchor && context->read(ic) == editAnchor)
                current = menuCode;
            else if (editAnchor)
                clearEdit();
        }
        if (!label.empty() && valid() && ic->inputPanel().auxDown().empty())
            ic->inputPanel().setAuxDown(Text(label));
    }
    void moved(bool geometry = false) {
        if (previous && !geometry) {
            auto at = context->read(ic);
            if (!at || !at->cursor || *at->cursor != previous->cursor ||
                !at->text.ends_with(previous->word))
                previous.reset();
        }
        if (retype.active()) {
            if (learning())
                retype.moved(context->read(ic), geometry);
            else
                retype.clear();
        }
        if (editAnchor && context->read(ic) != editAnchor)
            clearEdit();
        if (!token.empty() && !valid())
            hide();
    }
    void committed(const std::string &word, bool conversion) {
        hide(false);
        ++commitId;
        if (allowed() && !ic->capabilityFlags().test(CapabilityFlag::Terminal)) {
            if (learning()) {
                auto at = context->read(ic);
                std::string packet;
                if (!staged.empty() && word == chosen)
                    packet = staged;
                else if (at && conversion && !committingChoice && !menuCode.empty() &&
                         isHan(word, 12, 1)) {
                    if (segmented || (!leader.empty() && word != leader))
                        packet = selection(segmented ? "compose" : "pick", menuCode, word, leader, *at);
                    else if (word == leader && isHan(word, 8, 3))
                        packet = selection("repeat", menuCode, word, "", *at);
                }
                if (editAnchor && !current.empty() && attempt != current &&
                    Clock::now() < editExpiry && isHan(word) && current.size() <= 24 &&
                    at == editAnchor && staged.empty())
                    packet = "&\tedit\t" + attempt + "\t" + current + "\t" + word +
                             location(*at) + (packet.empty() ? "" : "\t" + packet);
                if (conversion && at && !committingChoice && staged.empty() && !editAnchor)
                    adjacent(word, *at, packet);
                else
                    previous.reset();
                if (conversion && at && !menuCode.empty()) {
                    auto &code = !pickedCode.empty() && word == chosen ? pickedCode : menuCode;
                    if (retype.active())
                        packet = retype.feedback(*at, code, word, ic, packet);
                    retype.remember(*at, menuCode, code, word);
                } else
                    retype.clear();
                if (!packet.empty())
                    queue(packet);
            } else
                retype.clear();
            if (!word.empty() && word.size() <= 36 && flag("completion")) {
                commit = word;
                suggestTimer->setNextInterval(300000);
                suggestTimer->setOneShot();
            }
        } else
            retype.clear();
        clearMenu();
        pickedCode.clear();
        clearEdit();
        staged.clear();
        chosen.clear();
    }
    bool key(KeyEvent &event) {
        auto k = event.key();
        if (k.isModifier())
            return false;
        pickedCode.clear();
        chosen.clear();
        staged.clear();
        commit.clear();
        if (!allowed()) {
            clearMenu();
            hide();
            clearEdit();
            retype.clear();
            return false;
        }
        auto &panel = ic->inputPanel();
        auto list = panel.candidateList();
        auto input = spelling(panel);
        bool back = k.check(FcitxKey_BackSpace) || k.check(FcitxKey_BackSpace, KeyState::Ctrl);
        if (!learning()) {
            clearMenu();
            previous.reset();
            clearEdit();
            retype.clear();
            confirmations.clear();
        } else {
            if (!list && (k.states() || k.sym() < FcitxKey_a || k.sym() > FcitxKey_z))
                previous.reset();
            if (retype.active())
                retype.key(k, bool(list), context->read(ic));
            if (list && k.sym() != FcitxKey_Escape)
                rememberMenu();
            else
                clearMenu();
            if ((!list && (back || k.sym() == FcitxKey_Delete)) ||
                k.check(FcitxKey_Z, KeyState::Ctrl)) {
                // A second backspace into this same word does not undo
                // a separate, earlier word that is still in its grace period.
                if (!confirmations.empty() && confirmations.back().id == commitId)
                    confirmations.pop_back();
                schedule();
                clearEdit();
            }
            // Edits inside the preedit are independent of a deletion from
            // the last committed word, which Retype checks separately.
            if (back && list) {
                if (!erasing) {
                    clearEdit();
                    if (input.size() >= 4 && input.size() <= 24 &&
                        (editAnchor = context->read(ic))) {
                        attempt = input;
                        editExpiry = Clock::now() + std::chrono::seconds(8);
                        editTimer->setNextInterval(8000000);
                        editTimer->setOneShot();
                    }
                }
                erasing = true;
            } else {
                erasing = false;
                if (k.sym() == FcitxKey_Escape || k.sym() == FcitxKey_Delete ||
                    k.sym() == FcitxKey_Left || k.sym() == FcitxKey_Right ||
                    k.sym() == FcitxKey_Home || k.sym() == FcitxKey_End ||
                    k.sym() == FcitxKey_Return || k.states().test(KeyState::Ctrl))
                    clearEdit();
            }
        }
        bool visible = !alternatives.empty() && valid() && panel.auxDown().toString() == label;
        if (visible && ((prompt.empty() && k.check(Key("Tab"))) ||
                        (!prompt.empty() && k.check(Key("Control+Return"))))) {
            event.filterAndAccept();
            replace(prompt, Repair{0, alternatives[index], codes[index]}, Choice::Pick);
            return true;
        }
        if (visible && k.check(Key("Escape"))) {
            hide();
            event.filterAndAccept();
            return true;
        }
        if (k.check(Key("Alt+semicolon")) && list && input.size() >= 4 && input.size() <= 32 &&
            list->toPageable() && !list->toPageable()->hasPrev() && context->read(ic)) {
            event.filterAndAccept();
            if (visible && !prompt.empty()) {
                index = (index + 1) % alternatives.size();
                display();
            } else
                start('?', input);
            return true;
        }
        hide();
        return false;
    }
};
