// Offline librime worker. run.py supplies a private working directory and a
// list of raw spellings. Only explicit practice requests contain choices.
#include "search.hpp"
#include <algorithm>
#include <chrono>
#include <cmath>
#include <ctime>
#include <filesystem>
#include <iostream>
#include <json-c/json.h>
#include <memory>
#include <rime_api.h>
#include <sstream>
#include <stdexcept>
#include <string>
#include <sys/resource.h>
#include <unordered_set>
#include <vector>

namespace fs = std::filesystem;
using Clock = std::chrono::steady_clock;
using Strings = std::vector<std::string>;
using Json = std::unique_ptr<json_object, decltype(&json_object_put)>;

static double micros(Clock::time_point start) {
    return std::chrono::duration<double, std::micro>(Clock::now() - start).count();
}

static void check(bool ok, const std::string &message) {
    if (!ok)
        throw std::runtime_error(message);
}

static json_object *str(const std::string &s) {
    return json_object_new_string_len(s.data(), static_cast<int>(s.size()));
}

static void add(json_object *o, const char *key, json_object *v) {
    json_object_object_add(o, key, v);
}

struct Request {
    std::string keys;
    Strings choices;
};

static std::vector<Request> readRequests(bool practice) {
    std::vector<Request> requests;
    std::string line;
    while (std::getline(std::cin, line)) {
        std::istringstream in(line);
        Request r;
        std::getline(in, r.keys, '\t');
        check(!r.keys.empty() && r.keys.size() <= 128 &&
                  r.keys.find_first_not_of("abcdefghijklmnopqrstuvwxyz") == std::string::npos,
              "Invalid pinyin");
        std::string choice;
        while (std::getline(in, choice, '\t'))
            r.choices.push_back(choice);
        check(practice == !r.choices.empty(), "Unexpected or missing practice choices");
        requests.push_back(std::move(r));
    }
    check(!requests.empty(), "Empty input");
    return requests;
}

class Engine {
  public:
    RimeApi *api = rime_get_api();
    std::unordered_set<std::string> pins;
    void loadPins() {
        RimeConfig cfg{};
        if (!api->schema_open("rime_ice", &cfg))
            return;
        size_t n = api->config_list_size(&cfg, "pin_cand_filter");
        for (size_t i = 0; i < n; ++i) {
            auto path = "pin_cand_filter/@" + std::to_string(i);
            auto line = api->config_get_cstring(&cfg, path.c_str());
            if (!line)
                continue;
            std::istringstream in(line);
            std::string key, word;
            std::getline(in, key, '\t');
            while (in >> word)
                pins.insert(word);
        }
        api->config_close(&cfg);
    }
    const std::string shared;
    const std::string data;
    const std::string staging;

    explicit Engine(const std::string &sharedDir)
        : shared(sharedDir), data(fs::absolute("user").string()),
          staging(fs::absolute("build").string()) {
        check(fs::is_regular_file(".ai-ime-sandbox") && fs::is_directory(data) &&
                  !fs::is_symlink(data) &&
                  fs::is_regular_file(fs::path(staging) / "rime_ice.schema.yaml"),
              "Use eval/run.py with a private sandbox");
        RIME_STRUCT(RimeTraits, traits);
        traits.shared_data_dir = shared.c_str();
        traits.user_data_dir = data.c_str();
        traits.staging_dir = staging.c_str();
        traits.app_name = "rime.ai_ime_eval";
        traits.log_dir = "";
        traits.min_log_level = 2;
        api->setup(&traits);
        api->initialize(&traits);
    }
    ~Engine() { api->finalize(); }
    Engine(const Engine &) = delete;
    Engine &operator=(const Engine &) = delete;
};

class Session {
    RimeApi *api;
    RimeSessionId id;

  public:
    explicit Session(Engine &e) : api(e.api), id(api->create_session()) {
        check(id != 0, "Cannot create Rime session");
        char schema[128]{};
        api->get_current_schema(id, schema, sizeof(schema));
        if (std::string(schema) != "rime_ice")
            check(api->select_schema(id, "rime_ice"), "Cannot select rime_ice");
        RIME_STRUCT(RimeStatus, status);
        check(api->get_status(id, &status), "Cannot read Rime status");
        bool valid =
            !status.is_disabled && status.schema_id && std::string(status.schema_id) == "rime_ice";
        api->free_status(&status);
        check(valid, "rime_ice unavailable");
        api->set_option(id, "ascii_mode", False);
    }
    ~Session() { api->destroy_session(id); }
    Session(const Session &) = delete;
    Session &operator=(const Session &) = delete;
    void clear() { api->clear_composition(id); }
    void press(char c) {
        if (!api->process_key(id, c, 0))
            throw std::runtime_error(std::string("Rime rejected key ") + c);
    }
    // Copy the normal first page, then continue at the next global index.
    Strings candidates(int limit, std::string *preedit = nullptr) {
        RIME_STRUCT(RimeContext, ctx);
        if (!api->get_context(id, &ctx))
            throw std::runtime_error("No Rime context");
        Strings items;
        items.reserve(limit);
        if (preedit)
            *preedit = ctx.composition.preedit ? ctx.composition.preedit : "";
        const int count = std::min(limit, ctx.menu.num_candidates);
        for (int i = 0; i < count; ++i)
            items.emplace_back(ctx.menu.candidates[i].text);
        bool more = !ctx.menu.is_last_page;
        api->free_context(&ctx);
        if (more && count > 0 && count < limit) {
            RimeCandidateListIterator it{};
            if (!api->candidate_list_from_index(id, &it, count))
                throw std::runtime_error("Cannot continue Rime candidate iterator");
            while (static_cast<int>(items.size()) < limit && api->candidate_list_next(&it)) {
                items.emplace_back(it.candidate.text);
            }
            api->candidate_list_end(&it);
        }
        return items;
    }
    std::vector<ime::Segment> preview(const std::string &keys, int limit, bool replace) {
        if (replace) {
            clear();
            check(api->set_input(id, keys.c_str()), "set_input failed");
        }
        const auto words = candidates(limit);
        std::vector<ime::Segment> parts;
        for (size_t i = 0; i < words.size(); ++i) {
            if (i)
                check(api->highlight_candidate(id, i), "Cannot highlight candidate");
            RIME_STRUCT(RimeCandidatePreview, p);
            check(api->get_candidate_preview(id, &p), "Cannot read preview");
            std::string rest = p.text_after_selection ? p.text_after_selection : "";
            std::string text = p.selected_text ? p.selected_text : "";
            api->free_candidate_preview(&p);
            check(rest.size() <= keys.size() &&
                      keys.compare(keys.size() - rest.size(), rest.size(), rest) == 0 &&
                      text == words[i],
                  "Invalid candidate preview: " + keys);
            parts.push_back({text, 0, keys.size() - rest.size(), static_cast<int>(i)});
        }
        if (parts.size() > 1)
            api->highlight_candidate(id, 0);
        return parts;
    }
    std::string popCommit() {
        RIME_STRUCT(RimeCommit, commit);
        if (!api->get_commit(id, &commit))
            return {};
        std::string text(commit.text);
        api->free_commit(&commit);
        return text;
    }
    void select(int index) { check(api->select_candidate(id, index), "Cannot select candidate"); }
};

static void replay(Engine &e, const Request &r, json_object *out) {
    Session session(e);
    auto *times = json_object_new_array();
    add(out, "key_us", times);
    Strings items;
    std::string preedit;
    for (size_t k = 0; k < r.keys.size(); ++k) {
        const auto start = Clock::now();
        session.press(r.keys[k]);
        items = session.candidates(32, k + 1 == r.keys.size() ? &preedit : nullptr);
        json_object_array_add(times, json_object_new_double(micros(start)));
        check(session.popCommit().empty(), "Unexpected auto-commit in " + r.keys);
    }
    add(out, "preedit", str(preedit));
    auto *words = json_object_new_array();
    add(out, "candidates", words);
    for (const auto &item : items)
        json_object_array_add(words, str(item));
    session.clear();
}

static void practice(Engine &e, const Request &r, json_object *out) {
    Session session(e);
    for (auto c : r.keys)
        session.press(c);
    auto *steps = json_object_new_array();
    add(out, "steps", steps);
    std::string expected, committed;
    for (const auto &choice : r.choices) {
        check(committed.empty(), "Unexpected early commit");
        std::string preedit;
        const auto items = session.candidates(32, &preedit);
        const auto pos = std::find(items.begin(), items.end(), choice);
        // A different dictionary may have no matching path. Never choose by
        // a stale numeric rank or silently score a partially trained profile.
        check(pos != items.end(), "Practice path unavailable: " + r.keys + " / " + choice);
        const int index = static_cast<int>(pos - items.begin());
        auto *step = json_object_new_object();
        json_object_array_add(steps, step);
        add(step, "preedit", str(preedit));
        add(step, "rank", json_object_new_int(index + 1));
        add(step, "text", str(choice));
        session.select(index);
        committed = session.popCommit();
        expected += choice;
    }
    check(committed == expected, "Unexpected practice commit for " + r.keys);
    add(out, "commit", str(committed));
}

static void benchmark(Engine &e, const std::vector<Request> &requests, int limit, int rounds,
                      json_object *out) {
    Session s(e);
    std::vector<double> samples;
    size_t count = 0;
    for (const auto &r : requests)
        count += r.keys.size();
    samples.reserve(count * rounds);
    size_t words = 0;
    auto run = [&](bool measure) {
        for (const auto &r : requests) {
            s.clear();
            for (char key : r.keys) {
                auto t = Clock::now();
                s.press(key);
                auto items = s.candidates(limit);
                if (measure) {
                    samples.push_back(micros(t));
                    words += items.size();
                }
            }
        }
    };
    for (int i = 0; i < 3; ++i)
        run(false);
    auto start = Clock::now();
    auto cpu = std::clock();
    for (int i = 0; i < rounds; ++i)
        run(true);
    double cpuMs = 1000.0 * (std::clock() - cpu) / CLOCKS_PER_SEC;
    double wallMs = micros(start) / 1000.0;
    struct rusage usage{};
    check(getrusage(RUSAGE_SELF, &usage) == 0, "Cannot read peak RSS");
    add(out, "peak_rss_kib", json_object_new_int64(usage.ru_maxrss));
    add(out, "cpu_ms", json_object_new_double(cpuMs));
    add(out, "wall_ms", json_object_new_double(wallMs));
    add(out, "words", json_object_new_int64(words));
    add(out, "n", json_object_new_int64(samples.size()));
    std::sort(samples.begin(), samples.end());
    for (int pct : {50, 95, 99}) {
        auto index = (samples.size() * pct + 99) / 100 - 1;
        add(out, ("p" + std::to_string(pct) + "_us").c_str(),
            json_object_new_double(samples[index]));
    }
}

static void enhanced(Engine &e, const ime::Search &search, Session &scratch, const Request &r,
                     json_object *row, bool correct, int repeats) {
    Session session(e);
    auto lookup = [&](const std::string &input, int n) { return scratch.preview(input, n, true); };
    auto *times = json_object_new_array(), *overall = json_object_new_array();
    add(row, "expand_us", times);
    add(row, "final_key_us", overall);
    std::vector<ime::Suggestion> paths;
    size_t protected_count = 0;
    for (int run = 0; run < repeats; ++run) {
        session.clear();
        for (size_t i = 0; i + 1 < r.keys.size(); ++i)
            session.press(r.keys[i]);
        const auto last = Clock::now();
        session.press(r.keys.back());
        auto raw = session.preview(r.keys, 32, false);
        // A pinned shorter spelling can also appear in a longer query. Protect
        // through the last matching text, including any intervening Rime items.
        protected_count = 0;
        for (size_t i = 0; i < raw.size(); ++i)
            if (e.pins.count(raw[i].text))
                protected_count = i + 1;
        const auto start = Clock::now();
        paths = search.expand(r.keys, raw, lookup, {false, protected_count, correct});
        double elapsed = micros(start), total = micros(last);
        json_object_array_add(times, json_object_new_double(elapsed));
        json_object_array_add(overall, json_object_new_double(total));
        check(scratch.popCommit().empty() && session.popCommit().empty(),
              "Unexpected query commit");
    }
    add(row, "protected_count", json_object_new_int64(protected_count));
    auto *items = json_object_new_array(), *detail = json_object_new_array();
    add(row, "candidates", items);
    add(row, "paths", detail);
    for (const auto &p : paths) {
        json_object_array_add(items, str(p.text));
        auto *item = json_object_new_object(), *parts = json_object_new_array();
        json_object_array_add(detail, item);
        add(item, "text", str(p.text));
        add(item, "spelling", str(p.spelling));
        add(item, "source",
            str(p.original >= 0       ? "rime"
                : p.edit.kind.empty() ? "split"
                                      : "correction"));
        add(item, "protected",
            json_object_new_boolean(p.original >= 0 && size_t(p.original) < protected_count));
        add(item, "index", p.original < 0 ? nullptr : json_object_new_int(p.original));
        add(item, "edit", str(p.edit.kind));
        add(item, "offset", p.edit.kind.empty() ? nullptr : json_object_new_int64(p.edit.offset));
        add(item, "cost", json_object_new_double(p.edit.cost));
        add(item, "score", json_object_new_double(p.score));
        add(item, "parts", parts);
        for (const auto &part : p.parts) {
            auto *v = json_object_new_object();
            json_object_array_add(parts, v);
            add(v, "text", str(part.text));
            add(v, "start", json_object_new_int64(part.begin));
            add(v, "end", json_object_new_int64(part.end));
            add(v, "index", json_object_new_int(part.index));
        }
    }
    session.clear();
}

int main(int argc, char **argv) try {
    check(argc >= 3, "Usage: ime-replay SHARED_DIR replay|practice|bench|split|expand [params]");
    const std::string mode = argv[2];
    bool expand = (mode == "expand" || mode == "split");
    check((expand && argc == 4) || (argc == 3 && (mode == "replay" || mode == "practice")) ||
              (argc == 5 && mode == "bench"),
          "Invalid mode");
    auto requests = readRequests(mode == "practice");
    Engine e(argv[1]);
    Json out(json_object_new_object(), json_object_put);
    add(out.get(), "librime", str(e.api->get_version()));
    if (mode == "bench") {
        int limit = std::stoi(argv[3]), rounds = std::stoi(argv[4]);
        check((limit == 7 || limit == 32) && rounds > 0 && rounds <= 1000,
              "Invalid bench settings");
        benchmark(e, requests, limit, rounds, out.get());
    } else {
        auto *rows = json_object_new_array();
        add(out.get(), "rows", rows);
        std::unique_ptr<ime::Search> search;
        std::unique_ptr<Session> scratch;
        int repeats = 1;
        if (expand) {
            repeats = std::stoi(argv[3]);
            check(repeats >= 1 && repeats <= 100, "Invalid repeat count");
            e.loadPins();
            search = std::make_unique<ime::Search>(e.shared + "/cn_dicts");
            scratch = std::make_unique<Session>(e);
        }
        for (const auto &r : requests) {
            auto *row = json_object_new_object();
            json_object_array_add(rows, row);
            add(row, "pinyin", str(r.keys));
            if (expand)
                enhanced(e, *search, *scratch, r, row, mode == "expand", repeats);
            else if (mode == "practice")
                practice(e, r, row);
            else
                replay(e, r, row);
        }
    }
    if (expand) {
        struct rusage usage{};
        getrusage(RUSAGE_SELF, &usage);
        add(out.get(), "peak_rss_kib", json_object_new_int64(usage.ru_maxrss));
    }
    std::cout << json_object_to_json_string_ext(out.get(), JSON_C_TO_STRING_PLAIN) << '\n';
    return 0;
} catch (const std::exception &ex) {
    std::cerr << ex.what() << '\n';
    return 1;
}
