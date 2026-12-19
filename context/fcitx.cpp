// Experimental observer for a private Fcitx5 session. No key handlers or commits.
#include <fcitx/addonfactory.h>
#include <fcitx/addonmanager.h>
#include <fcitx/inputcontext.h>
#include <fcitx/instance.h>
#include <fcitx-utils/utf8.h>
#include <charconv>
#include <cstdlib>
#include <string_view>
#include <sys/socket.h>
#include <unistd.h>

namespace {
using namespace fcitx;

class Observer final : public AddonInstance {
    using Watch = std::unique_ptr<HandlerTableEntry<EventHandler>>;
    std::vector<Watch> watches;
    int fd;
    std::string program;
    InputContext *focus = nullptr;

    void notify(const std::string &message) {
        // The other endpoint belongs to the launcher. Never block a key thread.
        if (fd >= 0 && send(fd, message.data(), message.size(), MSG_DONTWAIT | MSG_NOSIGNAL) < 0) {
            shutdown(fd, SHUT_RDWR); // missed invalidations must not leave a live stream
            fd = -1;
        }
    }

    void changed(Event &event) {
        auto *ic = static_cast<InputContextEvent &>(event).inputContext();
        if (event.type() == EventType::InputContextFocusIn) {
            focus = ic->program() == program ? ic : nullptr;
            notify("clear");
            return;
        }
        if (!focus || ic != focus) return;
        if (event.type() == EventType::InputContextDestroyed ||
            event.type() == EventType::InputContextFocusOut) {
            focus = nullptr;
            notify("clear");
            return;
        }
        if (event.type() != EventType::InputContextSurroundingTextUpdated || !ic->hasFocus()) {
            notify("clear");
            return;
        }
        auto flags = ic->capabilityFlags();
        using C = CapabilityFlag;
        if (!flags.test(C::SurroundingText) ||
            flags.testAny(CapabilityFlags{C::PasswordOrSensitive, C::Disable, C::Terminal,
                                          C::Email, C::Url, C::Number, C::Dialable, C::Digit})) {
            notify("blocked");
            return;
        }
        const auto &s = ic->surroundingText();
        if (!s.isValid() || s.cursor() != s.anchor() || s.text().size() > 16384) {
            notify("clear");
            return;
        }
        if (!s.cursor()) {
            notify("text:");
            return;
        }
        // Fcitx offsets are Unicode character indices. Never send suffixes or selections.
        auto start = s.cursor() > 48 ? s.cursor() - 48 : 0;
        auto a = utf8::ncharByteLength(s.text().begin(), start);
        auto b = utf8::ncharByteLength(s.text().begin(), s.cursor());
        notify("text:" + s.text().substr(a, b - a));
    }

public:
    Observer(Instance *instance, int channel, const char *app) : fd(channel), program(app) {
        for (auto type : {EventType::InputContextFocusIn, EventType::InputContextFocusOut,
                          EventType::InputContextDestroyed, EventType::InputContextReset,
                          EventType::InputContextCapabilityChanged,
                          EventType::InputContextSurroundingTextUpdated}) {
            watches.push_back(instance->watchEvent(type, EventWatcherPhase::PostInputMethod,
                                                    [this](Event &e) { changed(e); }));
        }
        notify("ready");
    }
};

class Factory final : public AddonFactory {
    AddonInstance *create(AddonManager *m) override {
        const char *env = std::getenv("AI_IME_CONTEXT_FD");
        const char *app = std::getenv("AI_IME_CONTEXT_APP");
        if (!env || !app || !*app) return nullptr;
        std::string_view str(env);
        int fd = -1;
        auto parsed = std::from_chars(str.begin(), str.end(), fd);
        int type = 0;
        socklen_t length = sizeof(type);
        if (parsed.ec != std::errc{} || parsed.ptr != str.end() || fd < 3 ||
            getsockopt(fd, SOL_SOCKET, SO_TYPE, &type, &length) || type != SOCK_SEQPACKET)
            return nullptr;
        return new Observer(m->instance(), fd, app);
    }
};
}
FCITX_ADDON_FACTORY_V2(aiimecontext, Factory)
