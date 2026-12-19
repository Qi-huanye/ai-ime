// Rank the current native page without blocking the Fcitx input thread.
#include <algorithm>
#include <array>
#include <deque>
#include <fcntl.h>
#include <linux/magic.h>
#include <sys/stat.h>
#include <sys/vfs.h>
#include <fcitx/userinterfacemanager.h>
#include <chrono>
#include <charconv>
#include <dlfcn.h>
#include <fcitx-utils/event.h>
#include <fcitx-utils/utf8.h>
#include <fcitx/addonfactory.h>
#include <fcitx/addonmanager.h>
#include <fcitx/inputcontext.h>
#include <fcitx/inputpanel.h>
#include <fcitx/instance.h>
#include <filesystem>
#include <functional>
#include <optional>
#include <spawn.h>
#include <sstream>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>

namespace {
using namespace fcitx;
using Clock = std::chrono::steady_clock;
namespace fs = std::filesystem;

#include "menu.hpp"
#include "status.hpp"
#include "correction.hpp"

fs::path settings;

#include "context.hpp"

// A partial Rime conversion can read "鼠标you jian" before either
// part has reached the application. Its confirmed part is local context.
std::string spelling(const InputPanel &panel, std::string *converted = nullptr) {
    auto text = (panel.preedit().empty() ? panel.clientPreedit() : panel.preedit()).toString();
    if (converted && !text.empty() && static_cast<unsigned char>(text[0]) >= 0x80) {
        if (text.size() > 512 || !utf8::validate(text))
            return {};
        auto it = text.begin();
        while (it != text.end()) {
            uint32_t cp;
            auto next = utf8::getNextChar(it, text.end(), &cp);
            if (cp < 0x4e00 || cp > 0x9fff)
                break;
            it = next;
        }
        converted->assign(text.begin(), it);
        if (converted->size() > 36)
            converted->erase(0, converted->size() - 36);
        text.erase(text.begin(), it);
    }
    std::string key;
    for (char c : text) {
        if (c >= 'a' && c <= 'z')
            key += c;
        else if (c != ' ' && c != '\'')
            return {};
    }
    return key;
}

#include "retype.hpp"
#include "extras.hpp"

class Companion final : public AddonInstance {
    Instance *instance;
    std::vector<std::unique_ptr<HandlerTableEntry<EventHandler>>> handles;
    TextContext context;
    SessionCounts counts;
    Extras extras;
    std::unique_ptr<EventSourceIO> readable;
    std::unique_ptr<EventSourceTime> deadline, retry;
    unsigned retries = 0;
    int channel = -1;
    pid_t child = -1;
    fs::path directory;
    InputContext *focus = nullptr;

    PageLocation location;
    PageId page;
    std::optional<Anchor> pending;
    std::vector<int> order, fallback;
    std::vector<std::string> deep;
    std::vector<Repair> standby;
    std::shared_ptr<RepairMenu> repaired;
    std::optional<Repair> nativeMatch;
    std::optional<Anchor> directAnchor;
    uint64_t serial = 0;
    bool composing = false, publishing = false, statusPending = false, sessionActive = false;
    bool measure = std::getenv("AI_IME_LAB_TIMING") != nullptr;
    Clock::time_point pressed{}, sent{};
    static constexpr unsigned budgetUs = 7000;

    bool sendPacket(const std::string &data) {
        return readable && readable->isEnabled() &&
               send(channel, data.data(), data.size(), MSG_NOSIGNAL | MSG_DONTWAIT) ==
                   static_cast<ssize_t>(data.size());
    }

    static long long elapsed(Clock::time_point t) {
        return std::chrono::duration_cast<std::chrono::microseconds>(Clock::now() - t).count();
    }

    bool changed() const { return repaired || !std::is_sorted(order.begin(), order.end()); }
    bool promoted() const {
        return (repaired && !repaired->fixes.front().position) ||
               (!order.empty() && order.front() != 0);
    }

    void metric() {
        if (measure && pressed != Clock::time_point{}) {
            fprintf(stderr, "AI_METRIC %lld %d\n", elapsed(pressed), promoted());
            pressed = {};
        }
    }

    void clearSession() {
        if (sessionActive)
            sendPacket("!");
        sessionActive = false;
    }

    void clearPage() {
        if (pending)
            deadline->setEnabled(false);
        ++serial;
        pending.reset();
        page = {};
        order.clear();
        deep.clear();
        fallback.clear();
        standby.clear();
        repaired.reset();
        nativeMatch.reset();
        directAnchor.reset();
    }

    void reset(InputContext *next, bool clientReset = false) {
        clearSession();
        clearPage();
        composing = false;
        location = {};
        statusPending = false;
        pressed = {};
        context.clear();
        extras.reset(next, clientReset);
        focus = next;
    }

    void launch() {
        Dl_info info{};
        if (!dladdr(reinterpret_cast<void *>(&permitted), &info))
            return;
        directory = fs::path(info.dli_fname).parent_path();
        char bin[] = "/usr/bin/python3";
        settings = directory;
        auto script = (directory / "service/worker.py").string();
        int pair[2];
        if (socketpair(AF_UNIX, SOCK_SEQPACKET | SOCK_CLOEXEC, 0, pair))
            return;
        posix_spawn_file_actions_t actions;
        if (posix_spawn_file_actions_init(&actions)) {
            close(pair[0]);
            close(pair[1]);
            return;
        }
        char option[] = "-I";
        char *args[] = {bin, option, script.data(), nullptr};
        char path[] = "PATH=/usr/bin:/bin";
        char lang[] = "LANG=C.UTF-8";
        char *env[] = {path, lang, nullptr};
        pid_t pid;
        if (!posix_spawn_file_actions_adddup2(&actions, pair[1], STDIN_FILENO) &&
            !posix_spawn_file_actions_addclosefrom_np(&actions, 3) &&
            !posix_spawn(&pid, bin, &actions, nullptr, args, env)) {
            channel = pair[0];
            child = pid;
        } else
            close(pair[0]);
        posix_spawn_file_actions_destroy(&actions);
        close(pair[1]);
    }

    void watchChannel() {
        readable = instance->eventLoop().addIOEvent(channel, IOEventFlag::In,
                                                    [this](EventSourceIO *, int, IOEventFlags) {
                                                        drain();
                                                        return true;
                                                    });
    }

    void reconnect() {
        // A failed worker must not silently disable ranking until the next
        // login. Reap it away from the key path and bound restarts on bad installs.
        if (child > 0 && waitpid(child, nullptr, WNOHANG) == 0) {
            retry->setNextInterval(250000);
            retry->setOneShot();
            return;
        }
        child = -1;
        if (retries >= 3)
            return;
        ++retries;
        readable.reset();
        launch();
        if (channel >= 0) {
            extras.reconnect(channel);
            watchChannel();
        }
    }

    bool available(InputContext *ic) const {
        return permitted(ic) && instance->inputMethod(ic) == "rime";
    }

    bool canCorrect() const {
        return page.offset == 0 && page.converted.empty() && page.key.size() >= 4 &&
               (page.key.size() <= 24 || canRecall()) && page.words.size() >= 2 && page.words[0] != "-" &&
               access((directory / "correction-off").c_str(), F_OK) != 0;
    }

    bool canRecall() const {
        return focus && !focus->capabilityFlags().test(CapabilityFlag::Terminal) &&
               page.offset == 0 && page.converted.empty() && page.key.size() >= 2 &&
               page.key.size() <= 64 && page.words.size() >= 2 && page.words[0] != "-";
    }

    bool permittedRepair(const Repair &item) const {
        return item.phrase() ? canRecall() : canCorrect() && (!item.part || canRecall());
    }

    bool validMenu() const {
        return repaired && permittedRepair(repaired->fixes.front());
    }

    std::string more(const CandidateList &list, bool contextual) {
        if (!canRecall())
            return {};
        std::string tail = "@";
        // Bound both work and packet size. Never advance the real page or
        // change the current Rime highlight to inspect later alternatives.
        if (!list.toPageable()->hasNext() || (page.key.size() < 3 && !contextual))
            return tail;
        auto start = Clock::now();
        auto *all = list.toBulk();
        for (int i = 0; i < std::min(24, 3 * list.size()); ++i) {
            if (i && elapsed(start) >= 650)
                break;
            try {
                auto word = hanWord(all->candidateFromAll(list.size() + i));
                if (tail.size() + word.size() > 900)
                    break;
                if (i)
                    tail += ',';
                tail += word;
                deep.push_back(std::move(word));
            } catch (const std::invalid_argument &) {
                break;
            }
        }
        return tail;
    }

    bool sameField(InputContext *ic) const {
        auto here = context.read(ic);
        return here && (!directAnchor || here == directAnchor);
    }

    void restoreMenu(InputContext *ic, bool keepOrder) {
        if (!repaired || !ic || ic != focus)
            return;
        repaired.reset();
        directAnchor.reset();
        auto list = ic->inputPanel().candidateList();
        auto *view = dynamic_cast<CorrectedPage *>(list.get());
        if (!view)
            return;
        if (!keepOrder) {
            for (int i = 0; i < int(order.size()); ++i)
                order[i] = i;
        }
        ic->inputPanel().setCandidateList(
            std::make_unique<RankedPage>(view->original(), order, 0, 0));
        ic->updateUserInterface(UserInterfaceComponent::InputPanel);
    }

    void prepareRepairs(std::vector<Repair> fixes, const Anchor &before) {
        if (fixes.empty() || !permittedRepair(fixes.front()))
            return;
        if (fixes.front().source >= int(page.words.size())) {
            const auto &item = fixes.front();
            auto list = focus->inputPanel().candidateList();
            try {
                if (!list || !list->toBulk() ||
                    hanWord(list->toBulk()->candidateFromAll(item.source)) != item.word)
                    return;
            } catch (const std::invalid_argument &) {
                return;
            }
        }
        // Do not retain a fallback text fragment past its normal expiry. An
        // unchanged visible preedit can still be picked after a long pause.
        if (before.cursor)
            directAnchor = before;
        if (fixes.front().position == -1) {
            nativeMatch = std::move(fixes.front());
            return;
        }
        repaired = std::make_shared<RepairMenu>();
        repaired->fixes = std::move(fixes);
        repaired->action = [this, generation = serial](InputContext *ic, Repair item, Choice how) {
            if (generation != serial || !repaired || !ic || ic != focus ||
                !dynamic_cast<CorrectedPage *>(ic->inputPanel().candidateList().get()))
                return;
            if (!available(ic) || !sameField(ic) || !validMenu() ||
                spelling(ic->inputPanel()) != page.key) {
                restoreMenu(ic, false);
                return;
            }
            extras.replace(page.key, item, how);
            if (how == Choice::Dismiss)
                restoreMenu(ic, true);
        };
    }

    // Rime rebuilds its menu even on key release. Re-wrap a fresh snapshot
    // with the already published order, without scoring or moving it again.
    void apply(InputContext *ic, bool initial) {
        auto &panel = ic->inputPanel();
        auto list = panel.candidateList();
        if (!list || order.empty() || int(order.size()) != list->size() || !changed() ||
            dynamic_cast<RankedPage *>(list.get()) || dynamic_cast<CorrectedPage *>(list.get()))
            return;
        if (validMenu()) {
            panel.setCandidateList(
                std::make_unique<CorrectedPage>(ic, list, page, order, repaired));
            return;
        }
        auto index = list->cursorIndex();
        if (!initial) {
            auto found = std::find(order.begin(), order.end(), index);
            if (found == order.end())
                return;
            index = int(found - order.begin());
        }
        panel.setCandidateList(std::make_unique<RankedPage>(list, order, page.offset, index));
    }

    std::optional<PageId> snapshot(InputContext *ic) {
        auto &panel = ic->inputPanel();
        auto list = panel.candidateList();
        if (!list || !list->toPageable() || !list->toBulk() || !list->toBulkCursor() ||
            list->size() < 2 || list->size() > 10 || list->cursorIndex() < 0 ||
            list->cursorIndex() >= list->size() || list->candidate(0).isPlaceHolder())
            return {};
        std::string converted;
        auto key = spelling(panel, &converted);
        if (key.empty() || key.size() > 96)
            return {};
        PageId current{std::move(key), std::move(converted), {}, location.offset(*list)};
        if (current.offset < 0)
            return {};
        int eligible = 0;
        for (int i = 0; i < list->size(); i++) {
            const auto &label = list->label(i).toString();
            if (label != std::to_string((i + 1) % 10) + " ")
                return {};
            current.words.emplace_back(hanWord(list->candidate(i)));
            eligible += current.words.back() != "-";
        }
        if (eligible < 2)
            return {};
        return current;
    }

    void publish(std::vector<int> result = {}, bool scored = false,
                 std::vector<Repair> fixes = {}) {
        if (!pending)
            return;
        auto *ic = focus;
        deadline->setEnabled(false);
        bool valid = available(ic) && context.read(ic) == pending && snapshot(ic) == page;
        if (valid)
            prepareRepairs(std::move(fixes), *pending);
        pending.reset();
        fallback.clear();
        standby.clear();
        if (valid) {
            order = std::move(result);
            apply(ic, true);
            counts.record(scored, changed(), promoted());
        } else {
            clearPage();
        }
        if (measure)
            fprintf(stderr, "AI_PAGE %lld %d %d %d %d\n", elapsed(sent), int(scored && valid),
                    int(changed()), int(promoted()), page.offset);
        metric();
        if (ic && ic->hasFocus()) {
            publishing = true;
            ic->updateUserInterface(UserInterfaceComponent::InputPanel);
            publishing = false;
        }
    }

    void receive(std::string_view packet) {
        if (!pending || packet.empty())
            return;
        bool provisional = packet.front() == '~';
        if (provisional)
            packet.remove_prefix(1);
        std::istringstream stream{std::string(packet)};
        uint64_t id;
        if (!(stream >> id) || id != serial)
            return;
        // The original page remains a length-preserving bijection. Optional
        // dictionary repairs are validated separately below.
        std::vector<int> permutation;
        for (const auto &word : page.words) {
            int n;
            if (!(stream >> n) || n < 0 || size_t(n) >= page.words.size() ||
                std::find(permutation.begin(), permutation.end(), n) != permutation.end() ||
                word.size() != page.words[n].size() ||
                (word == "-" && n != int(permutation.size())))
                return;
            permutation.push_back(n);
        }
        std::vector<Repair> fixes;
        std::string field;
        while (stream >> field) {
            if (field.starts_with('%')) {
                if (fixes.size() >= 2 || !canRecall() || !canCorrect())
                    return;
                auto item = sentenceRepair(field, page.key);
                if (!item || std::find(page.words.begin(), page.words.end(), item->word) != page.words.end())
                    return;
                if (fixes.empty() ? item->position > 1 :
                    (!fixes[0].part || item->position != 2 || page.words.size() < 4 ||
                     item->code != fixes[0].code || item->word == fixes[0].word ||
                     item->part->typed != fixes[0].part->typed || item->part->code != fixes[0].part->code))
                    return;
                fixes.push_back(std::move(*item));
                continue;
            }
            if (!fixes.empty() && fixes.front().part)
                return;
            if (field.starts_with('+')) {
                if (!canRecall() || fixes.size() >= 2 || field.size() < 8 || field.size() > 80 ||
                    (fixes.empty() ? (field[1] != '0' && field[1] != '1') : field[1] != '2') ||
                    field[2] != ':')
                    return;
                auto split = field.find(':', 3);
                if (split == std::string::npos)
                    return;
                int source = -2;
                const auto *end = field.data() + field.size();
                auto parsed = std::from_chars(field.data() + split + 1, end, source);
                auto word = field.substr(3, split - 3);
                int width = int(page.words.size());
                // Only a second complete initials expansion may share a
                // page with the first. Never move two native bulk indices.
                if (!fixes.empty() && (width < 5 || fixes[0].source != -1 ||
                    fixes[0].position != 1 || source != -1 || word == fixes[0].word ||
                    word.size() != fixes[0].word.size() || word.size() != 3 * page.key.size()))
                    return;
                if (parsed.ec != std::errc{} || parsed.ptr != end || source < -1 ||
                    source >= width + int(deep.size()) || !isHan(word, 24, source < 0 ? 2 : 1) ||
                    word == page.words[permutation.front()] ||
                    (source >= 0 && word != (source < width ? page.words[source] : deep[source-width])) ||
                    (source < 0 && std::find(page.words.begin(), page.words.end(), word) != page.words.end()))
                    return;
                fixes.push_back({field[1]-'0', word, page.key, source});
                continue;
            }
            if (!canCorrect() || field.size() < 13 || field.size() > 46 || field[0] != '@' ||
                field[2] != ':' || fixes.size() >= 2 || (!fixes.empty() && fixes[0].phrase()))
                return;
            bool matched = field[1] == 'R';
            int pos = matched ? -1 : field[1] - '0';
            auto sep = field.find(':', 3);
            if ((!matched && (pos < 0 || pos >= int(page.words.size()))) ||
                (fixes.empty() ? pos > 1 : (pos != 2 || fixes.front().position < 0)) ||
                sep == std::string::npos)
                return;
            Repair r{pos, field.substr(3, sep - 3), field.substr(sep + 1)};
            if (!isHan(r.word) || !singleEdit(page.key, r.code) ||
                (r.word == page.words[permutation[0]]) != matched ||
                (!fixes.empty() && (r.word == fixes[0].word || r.code != fixes[0].code)))
                return;
            fixes.push_back(std::move(r));
        }
        if (!stream.eof())
            return;
        if (elapsed(sent) > budgetUs) {
            publish(std::move(fallback), false, std::move(standby));
        } else if (provisional) {
            fallback = std::move(permutation);
            standby = std::move(fixes);
        } else {
            retries = 0;
            publish(std::move(permutation), true, std::move(fixes));
        }
    }

    void drain() {
        char buf[2048];
        for (int i = 0; i < 32; i++) {
            auto n = recv(channel, buf, sizeof(buf), MSG_DONTWAIT);
            if (n <= 0) {
                if (!n || (errno != EAGAIN && errno != EINTR)) {
                    readable->setEnabled(false);
                    extras.reconnect(-1);
                    close(channel);
                    channel = -1;
                    publish();
                    retry->setNextInterval(350000ULL << retries);
                    retry->setOneShot();
                }
                break;
            }
            if (n >= static_cast<ssize_t>(sizeof(buf)))
                continue;
            if (buf[0] == '?' || buf[0] == '*')
                extras.message(std::string(buf, n));
            else
                receive(std::string_view(buf, n));
        }
    }

    void update(InputContext *ic, bool immediate) {
        auto &panel = ic->inputPanel();
        auto list = panel.candidateList();
        // Client-side event queues can deliver the menu reset before the
        // corresponding commit. Let the commit itself close the conversion.
        std::string converted;
        if (list && !spelling(panel, &converted).empty())
            composing = true;
        if (publishing || dynamic_cast<RankedPage *>(list.get()) ||
            dynamic_cast<CorrectedPage *>(list.get()))
            return;
        auto current = snapshot(ic);
        if (!current || immediate) {
            clearPage();
            metric();
            return;
        }
        if (*current == page && !pending) {
            apply(ic, false);
            metric();
            return;
        }
        auto anchor = context.read(ic);
        if (!anchor || !readable || !readable->isEnabled()) {
            clearPage();
            metric();
            return;
        }
        if (!pending || *current != page || pending != anchor) {
            clearPage();
            page = std::move(*current);
            pending = std::move(anchor);
            auto prefix = pending->text + page.converted;
            if (prefix.size() > 36)
                prefix.erase(0, prefix.size() - 36);
            std::string request =
                std::to_string(serial) + "\t" + page.key + "\t" + prefix + "\t" + topicTarget(ic, *pending);
            bool terminal = ic->capabilityFlags().test(CapabilityFlag::Terminal);
            request += canCorrect() ? (terminal ? "\tT" : "\tP") : (terminal ? "\tS" : "\tN");
            if (!terminal && extras.changedSpelling(page.key))
                request.push_back('!');
            request += more(*list, !prefix.empty());
            for (auto &word : page.words)
                request += "\t" + word;
            sent = Clock::now();
            if (!sendPacket(request)) {
                clearPage();
                metric();
                return;
            }
            sessionActive = true;
            deadline->setNextInterval(budgetUs);
            deadline->setOneShot();
        }
        // The core has queued an update but hasn't drawn the menu yet. Delay
        // only the candidate panel, not the keyboard, preedit or status area.
        // The socket and timeout race to publish exactly one stable order.
        auto &ui = instance->userInterfaceManager();
        ui.expire(ic);
        if (statusPending)
            ui.update(UserInterfaceComponent::StatusArea, ic);
    }

    void keyPress(InputContext *ic, KeyEvent &event) {
        if (event.isRelease())
            return;
        if (!ic->inputPanel().candidateList())
            composing = false;
        if (pending) {
            drain();
            if (pending)
                publish(std::move(fallback), false, std::move(standby));
        }
        context.nextKey();
        if (repaired && (!validMenu() || !sameField(ic)))
            restoreMenu(ic, false);
        if (extras.key(event))
            return;
        auto list = ic->inputPanel().candidateList();
        if (nativeMatch && list && list->cursorIndex() >= 0) {
            auto key = event.key();
            if (key.check(FcitxKey_space) || key.check(FcitxKey_1))
                extras.stageMatch(page.key, *nativeMatch, key.check(FcitxKey_space));
        }
        if (auto view = dynamic_cast<CorrectedPage *>(list.get()); view && view->key(event))
            return;
        if (auto view = dynamic_cast<RankedPage *>(list.get()); view && view->key(ic, event))
            return;
        auto k = event.key();
        auto sym = k.sym();
        if (!k.states() && sym >= FcitxKey_a && sym <= FcitxKey_z) {
            if (measure)
                pressed = Clock::now();
        } else if (!k.isModifier() &&
                   !(composing && !k.states() &&
                     (sym == FcitxKey_space || (sym >= FcitxKey_0 && sym <= FcitxKey_9) ||
                      sym == FcitxKey_BackSpace || sym == FcitxKey_apostrophe ||
                      sym == FcitxKey_Page_Up || sym == FcitxKey_Page_Down || sym == FcitxKey_Up ||
                      sym == FcitxKey_Down || sym == FcitxKey_Tab || sym == FcitxKey_equal ||
                      sym == FcitxKey_minus))) {
            if (composing)
                clearSession();
            if (!composing && !list && k.check(FcitxKey_Return))
                context.submitted(ic);
            else
                context.clear();
            composing = false;
        }
    }

    void handle(Event &e) {
        auto *ic = static_cast<InputContextEvent &>(e).inputContext();
        if (e.type() == EventType::InputContextFocusIn) {
            reset(ic);
            return;
        }
        if (!focus || focus != ic)
            return;
        if (e.type() == EventType::InputContextDestroyed ||
            e.type() == EventType::InputContextFocusOut) {
            reset(nullptr);
            return;
        }
        if (e.type() == EventType::InputContextFlushUI) {
            if (static_cast<InputContextFlushUIEvent &>(e).component() ==
                UserInterfaceComponent::StatusArea)
                statusPending = false;
            return;
        }
        if (!available(ic)) {
            restoreMenu(ic, false);
            if (pending)
                publish();
            reset(ic);
            return;
        }
        switch (e.type()) {
        case EventType::InputContextReset:
            if (pending)
                publish();
            reset(ic, true);
            break;
        case EventType::InputContextSurroundingTextUpdated:
            if (context.hasCursor(ic))
                context.updated(ic);
            extras.moved();
            if ((repaired || nativeMatch) && !sameField(ic)) {
                restoreMenu(ic, false);
                nativeMatch.reset();
                directAnchor.reset();
            }
            if (pending && context.read(ic) != pending)
                publish();
            break;
        case EventType::InputContextCursorRectChanged:
            if (!context.hasCursor(ic) && context.moved()) {
                if (pending && context.read(ic) != pending)
                    publish();
                extras.moved(true);
            }
            break;
        case EventType::InputContextKeyEvent:
            keyPress(ic, static_cast<KeyEvent &>(e));
            break;
        case EventType::InputContextUpdateUI: {
            auto &ui = static_cast<InputContextUpdateUIEvent &>(e);
            if (ui.component() == UserInterfaceComponent::StatusArea)
                statusPending = !ui.immediate();
            else if (ui.component() == UserInterfaceComponent::InputPanel) {
                update(ic, ui.immediate());
                extras.populate();
            }
            break;
        }
        case EventType::InputContextCommitString: {
            const auto &word = static_cast<CommitStringEvent &>(e).text();
            if (nativeMatch && word == nativeMatch->word && sameField(ic))
                extras.nativeCommit(page.key, *nativeMatch);
            // Check a retyped spelling at its original caret. For clients
            // without surrounding text, committed() advances that caret by
            // appending this very word to the in-memory context.
            extras.committed(word, composing || extras.confirming());
            if (composing || extras.confirming())
                context.committed(ic, word);
            else
                context.clear();
            composing = false;
            clearSession();
            clearPage();
            break;
        }
        default:
            if (pending)
                publish();
            reset(ic);
        }
    }

  public:
    explicit Companion(Instance *i) : instance(i) {
        launch();
        if (channel < 0)
            return;
        counts.init();
        context.init(instance, [this] {
            if (pending && ((!pending->cursor && !pending->text.empty()) || !pending->topic.empty()))
                publish();
            extras.moved();
        });
        extras.init(instance, directory, channel, context);
        retry = instance->eventLoop().addTimeEvent(CLOCK_MONOTONIC, now(CLOCK_MONOTONIC) + 350000,
                                                   1000, [this](EventSourceTime *, uint64_t) {
                                                       reconnect();
                                                       return true;
                                                   });
        retry->setEnabled(false);
        watchChannel();
        deadline = instance->eventLoop().addTimeEvent(
            CLOCK_MONOTONIC, now(CLOCK_MONOTONIC) + budgetUs, 100,
            [this](EventSourceTime *, uint64_t) {
                publish(std::move(fallback), false, std::move(standby));
                return true;
            });
        deadline->setEnabled(false);
        for (auto type :
             {EventType::InputContextFocusIn, EventType::InputContextFocusOut,
              EventType::InputContextDestroyed, EventType::InputContextReset,
              EventType::InputContextSwitchInputMethod, EventType::InputContextCursorRectChanged,
              EventType::InputContextDeleteSurroundingText,
              EventType::InputContextCommitStringWithCursor, EventType::InputContextInvokeAction,
              EventType::InputContextCapabilityChanged, EventType::InputContextCommitString,
              EventType::InputContextSurroundingTextUpdated, EventType::InputContextKeyEvent,
              EventType::InputContextFlushUI, EventType::InputContextUpdateUI}) {
            handles.push_back(i->watchEvent(type, EventWatcherPhase::PreInputMethod,
                                            [this](Event &e) { handle(e); }));
        }
    }
    ~Companion() override {
        if (channel >= 0)
            close(channel);
        if (child > 0)
            waitpid(child, nullptr, WNOHANG);
    }
};
class Factory final : public AddonFactory {
    AddonInstance *create(AddonManager *m) override { return new Companion(m->instance()); }
};
} // namespace
FCITX_ADDON_FACTORY_V2(aiime, Factory)
