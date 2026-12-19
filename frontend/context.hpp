// A snapshot belongs to the currently focused Fcitx input context. An absent
// cursor means that the client did not supply text, not that it is at offset 0.
struct Anchor {
    std::optional<unsigned> cursor;
    std::string text;
    std::string topic{};
    bool operator==(const Anchor &) const = default;
};

bool permitted(InputContext *ic) {
    using C = CapabilityFlag;
    return ic && ic->hasFocus() &&
           !ic->capabilityFlags().testAny(CapabilityFlags{C::PasswordOrSensitive, C::Disable,
                                                          C::Email, C::Url, C::Number, C::Dialable,
                                                          C::Digit, C::Date, C::Time}) &&
           access((settings / "paused").c_str(), F_OK) != 0;
}

// App names have no bearing on activation or on whether history may be used.
// Only optional, user-supplied topic hints are scoped to a named app.
std::string topicTarget(InputContext *ic, const Anchor &at) {
    std::string name;
    if (access((settings / "topic.json").c_str(), F_OK) == 0) {
        name = ic->program();
        if (name.size() > 100 || name.find_first_not_of(
                "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-") != std::string::npos)
            name.clear();
    }
    return at.topic.empty() ? name : name + "|" + at.topic;
}

class TextContext {
    // The permitted characters below are all three bytes in UTF-8.
    static constexpr size_t maxBytes = 12 * 3;
    static constexpr auto ttl = std::chrono::seconds(6);
    static constexpr auto ttlUs =
        std::chrono::duration_cast<std::chrono::microseconds>(ttl).count();
    std::string recent, recentTopic;
    // At most a category can survive an explicitly sent chat turn. A new
    // field, focus, reset, ordinary clear or failed acknowledgement cancels it.
    std::string sentTopic;
    std::optional<unsigned> committedEnd;
    Clock::time_point sentUntil{};
    bool awaitingClear = false;
    Clock::time_point lastCommit{};
    bool pendingAdvance = false;
    std::unique_ptr<EventSourceTime> expiry;

    static bool direct(InputContext *ic) {
        auto flags = ic->capabilityFlags();
        return flags.test(CapabilityFlag::SurroundingText) &&
               !flags.test(CapabilityFlag::Terminal) && ic->surroundingText().isValid();
    }

    static std::string suffix(const std::string &text) {
        auto it = text.begin(), from = it;
        while (it != text.end()) {
            uint32_t cp;
            it = utf8::getNextChar(it, text.end(), &cp);
            if (!(cp >= 0x4e00 && cp <= 0x9fff) && cp != 0xff0c)
                from = it;
        }
        if (text.end() - from > static_cast<ptrdiff_t>(maxBytes))
            from = text.end() - maxBytes;
        return std::string(from, text.end());
    }

    // Classify only a small local window. Latin tokens, digits and earlier
    // conversation never leave this function. No screen or accessibility API.
    static std::string category(std::string_view text) {
        static constexpr std::pair<std::string_view, std::string_view> tags[] = {
            {"技术", "代码 编译 软件 程序 鼠标 指针 键盘 链接 网络 函数 数据库 开发 服务器 接口 模型"},
            {"硬件", "硬件 电路 电机 无人机 飞控 飞机 旋翼 传感器 串口 相机 机器人 雷达 位姿 电源"},
            {"办公", "表格 项目 会议 合同 文件 邮件 报告 文档 办公 论文 课程 报销"},
            {"生活", "生活 家人 旅行 朋友 地铁 房租 火车 购物 订单 厨房 医院 吃饭 快递"},
        };
        size_t last = 0;
        std::string result;
        for (auto [label, group] : tags) {
            while (!group.empty()) {
                auto n = group.find(' ');
                auto where = text.rfind(group.substr(0,n));
                if (where != std::string_view::npos && where+1 > last) {
                    last = where+1;
                    result = label;
                }
                if (n == std::string_view::npos)
                    break;
                group.remove_prefix(n+1);
            }
        }
        return result;
    }

    static void normalize(std::string_view tail, Anchor &at) {
        std::string token;
        auto flush = [&] {
            if (token.empty())
                return;
            if (token.size() > 24) {
                at.text.clear();
                at.topic.clear();
            } else {
                auto marked = " " + token + " ";
                static constexpr std::pair<std::string_view,std::string_view> english[] = {
                    {"技术", " ai llm code python css api sdk http sql cpu gpu linux python3 git cpp csharp rust json java html debug ui mouse keyboard bug vscode ssh docker db ram "},
                    {"硬件", " usb uart i2c spi pwm stm32 px4 ros ros2 imu gps uav fpv mcu pcb rtk lidar pid esc motor arduino "},
                    {"办公", " pdf word excel ppt pptx docx xlsx mail email office meeting "},
                    {"生活", " hotel train bus taxi flight food "},
                };
                for (auto [label, group] : english) {
                    if (group.find(marked) != std::string_view::npos) {
                        at.topic = label;
                        break;
                    }
                }
            }
            token.clear();
        };
        auto boundary = [&] {
            auto label = category(at.text);
            if (!label.empty())
                at.topic = label;
            at.text.clear();
        };
        for (auto it = tail.begin(); it != tail.end();) {
            uint32_t cp;
            auto start = it;
            it = utf8::getNextChar(it, tail.end(), &cp);
            if ((cp >= 'a' && cp <= 'z') || (cp >= 'A' && cp <= 'Z') ||
                (cp >= '0' && cp <= '9')) {
                token += char(cp >= 'A' && cp <= 'Z' ? cp + 32 : cp);
                continue;
            }
            if (token == "c" && cp == '+' && it != tail.end() && *it == '+') {
                token = "cpp";
                ++it;
                continue;
            }
            if (token == "c" && cp == '#') {
                token = "csharp";
                continue;
            }
            flush();
            if ((cp >= 0x4e00 && cp <= 0x9fff) || cp == 0xff0c)
                at.text.append(start,it);
            else if (cp == ' ' || cp == 0xa0 || cp == 0x3000 || cp == ':' || cp == 0xff1a ||
                     cp == '-' || cp == '(' || cp == ')' || cp == 0xff08 || cp == 0xff09 ||
                     cp == 0x201c || cp == 0x201d || cp == 0x3001 || cp == 0x00b7)
                continue;
            else if (cp == '@' || cp == '/' || cp == '\\' || cp == '\t') {
                at.text.clear();
                at.topic.clear();
            } else
                boundary();
        }
        flush();
        if (at.text.size() > maxBytes) {
            auto label = category(at.text);
            if (!label.empty())
                at.topic = label;
            at.text.erase(0, at.text.size() - maxBytes);
        }
    }

  public:
    void init(Instance *instance, std::function<void()> expired) {
        expiry =
            instance->eventLoop().addTimeEvent(CLOCK_MONOTONIC, now(CLOCK_MONOTONIC) + ttlUs, 1000,
                                               [this, expired](EventSourceTime *, uint64_t) {
                                                   clear();
                                                   expired();
                                                   return true;
                                               });
        expiry->setEnabled(false);
    }

    void clear() {
        recent.clear();
        recentTopic.clear();
        sentTopic.clear();
        committedEnd.reset();
        awaitingClear = false;
        pendingAdvance = false;
        expiry->setEnabled(false);
    }

    std::optional<Anchor> read(InputContext *ic) const {
        if (!permitted(ic))
            return std::nullopt;
        if (!direct(ic)) {
            if (recent.size() >= 3 && Clock::now() - lastCommit < ttl)
                return Anchor{std::nullopt, recent, recentTopic};
            return Anchor{};
        }
        const auto &s = ic->surroundingText();
        if (s.cursor() != s.anchor())
            return std::nullopt;
        Anchor result{s.cursor(), {}};
        if (!s.cursor() && s.text().empty() && !awaitingClear && Clock::now() < sentUntil)
            result.topic = sentTopic;
        // Valid empty or non-Chinese text is authoritative. Never substitute
        // a previously committed word in a new empty field.
        if (!s.cursor() || s.text().size() > 1024*1024 || s.cursor() > s.text().size())
            return result;
        // Character offsets are supplied by the client. Stop at the buffer
        // boundary even for an inconsistent byte-based cursor from a client.
        const auto &text = s.text();
        size_t b = 0;
        for (unsigned n = 0; n < s.cursor(); ++n) {
            if (b == text.size())
                return std::nullopt;
            do {
                ++b;
            } while (b < text.size() && (static_cast<unsigned char>(text[b]) & 0xc0) == 0x80);
        }
        auto a = b;
        for (unsigned n = 0; n < 96 && a; n++) {
            --a;
            while (a && (static_cast<unsigned char>(text[a]) & 0xc0) == 0x80)
                --a;
        }
        const auto tail = std::string_view(text).substr(a, b-a);
        if (!utf8::validate(tail))
            return std::nullopt;
        normalize(tail, result);
        return result;
    }

    void committed(InputContext *ic, const std::string &word) {
        // Called for Rime conversions only. Never cache raw keys, clipboard
        // content, mixed Latin text or an application's surrounding buffer.
        if (direct(ic)) {
            clear();
            const auto &s = ic->surroundingText();
            if (s.cursor() == s.anchor() && isHan(word, 24, 1)) {
                committedEnd = s.cursor() + unsigned(word.size()/3);
                lastCommit = Clock::now();
            }
            return;
        }
        if (word.empty() || word.size() > maxBytes || !utf8::validate(word) ||
            suffix(word) != word) {
            clear();
            return;
        }
        auto t = Clock::now();
        if (t - lastCommit >= ttl) {
            recent.clear();
            recentTopic.clear();
        }
        recent += word;
        auto topic = category(recent);
        if (!topic.empty())
            recentTopic = topic;
        if (recent.size() > maxBytes)
            recent.erase(0, recent.size() - maxBytes);
        lastCommit = t;
        pendingAdvance = true;
        expiry->setNextInterval(ttlUs);
        expiry->setOneShot();
    }

    void submitted(InputContext *ic) {
        auto at = read(ic);
        std::string label;
        if (at && committedEnd && at->cursor == committedEnd &&
            Clock::now()-lastCommit < std::chrono::seconds(20)) {
            label = category(at->text);
            if (label.empty())
                label = at->topic;
        }
        clear();
        if (!label.empty()) {
            sentTopic = std::move(label);
            awaitingClear = true;
            sentUntil = Clock::now() + std::chrono::milliseconds(750);
            expiry->setNextInterval(750000);
            expiry->setOneShot();
        }
    }

    void updated(InputContext *ic) {
        const auto &s = ic->surroundingText();
        if (s.cursor() == s.anchor() && s.cursor() == committedEnd)
            return;
        if (s.text().empty() && !sentTopic.empty() && Clock::now() < sentUntil) {
            if (awaitingClear) {
                awaitingClear = false;
                sentUntil = Clock::now() + std::chrono::seconds(20);
                expiry->setNextInterval(20000000);
                expiry->setOneShot();
            }
            return;
        }
        clear();
    }

    // The client normally moves the caret once as it inserts a commit.
    // Any further movement invalidates the approximation immediately.
    bool moved() {
        if (pendingAdvance && Clock::now() - lastCommit < std::chrono::milliseconds(250)) {
            pendingAdvance = false;
            return false;
        }
        clear();
        return true;
    }

    bool hasCursor(InputContext *ic) const { return direct(ic); }
    void nextKey() { pendingAdvance = false; }
};
