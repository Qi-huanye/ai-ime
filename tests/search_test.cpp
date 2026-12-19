#include "search.hpp"
#include <algorithm>
#include <iostream>
#include <stdexcept>

using namespace ime;
using namespace std;

static void require(bool ok, const string &what) {
    if (!ok)
        throw runtime_error(what);
}

int main(int argc, char **argv) try {
    require(argc == 2, "fixture directory required");
    Search engine(argv[1]);
    vector<Segment> raw = {{"原词", 0, 6, 0},
                           {"前段", 0, 2, 1},
                           {"短语", 0, 2, 2},
                           {"其他", 0, 2, 3},
                           {"尾项", 0, 2, 4}};
    int calls = 0;
    Lookup lookup = [&](const string &s, int) -> vector<Segment> {
        ++calls;
        if (s == "qqww")
            return {{"中间", 0, 2, 0}, {"另外", 0, 4, 1}};
        if (s == "ww")
            return {{"结尾", 0, 2, 0}, {"结尾", 0, 2, 1}};
        return {};
    };
    const string keys = "zzqqww";
    auto paths = engine.expand(keys, raw, lookup, {false, 5, false});
    require(calls == 2, "memoize suffixes");
    for (size_t i = 0; i < raw.size(); ++i)
        require(paths[i].text == raw[i].text && paths[i].original == int(i), "pinned order");
    auto target =
        find_if(paths.begin(), paths.end(), [](auto &p) { return p.text == "前段中间结尾"; });
    require(target != paths.end() && target->parts.size() == 3 && target->parts[1].begin == 2 &&
                target->parts[2].end == 6,
            "three part path");
    require(
        count_if(paths.begin(), paths.end(), [](auto &p) { return p.text == "前段中间结尾"; }) == 1,
        "dedup");
    require(any_of(paths.begin(), paths.end(), [](auto &p) { return p.text == "前段另外"; }),
            "alternative split");
    calls = 0;
    for (string s : vector<string>{"PX4", "abc12", "/home/path", "name.cpp", "https://rime",
                                   "my_ID", string(33, 'a')})
        require(engine.expand(s, raw, lookup).size() == raw.size(), "protected input");
    require(engine.expand(keys, raw, lookup, {true, 0, true}).size() == raw.size() && calls == 0,
            "confirmed prefix");

    auto words = [](const string &s, int) -> vector<Segment> {
        if (s == "nihao")
            return {{"你好", 0, s.size(), 0}};
        return {};
    };
    for (auto [input, edit] : vector<pair<string, string>>{{"niho", "insert"},
                                                           {"nihxao", "delete"},
                                                           {"nihoa", "transpose"},
                                                           {"nihso", "neighbor"}}) {
        vector<Segment> base = {{"原始", 0, input.size(), 0}};
        auto out = engine.expand(input, base, words);
        require(out.size() == 2 && out[0].original == 0 && out[1].text == "你好" &&
                    out[1].edit.kind == edit && out[1].edit.cost > 0 && out[1].spelling == "nihao",
                edit);
        require(engine.expand(input, base, words, {false, 0, false}).size() == 1,
                "zero edit control");
    }
    auto partial = [](const string &, int) -> vector<Segment> { return {{"半句", 0, 2, 0}}; };
    require(engine.expand("niho", {{"原始", 0, 4, 0}}, partial).size() == 1,
            "reject partial correction");
    require(engine.expand("nihpo", {{"原始", 0, 5, 0}}, words).size() == 1,
            "no distant substitution");
    require(engine.expand("nixxhao", {{"原始", 0, 7, 0}}, words).size() == 1, "at most one edit");
    require(engine.expand("nihao", {{"你好", 0, 5, 0}}, words).size() == 1,
            "exact dictionary word");
    return 0;
} catch (const exception &err) {
    cerr << err.what() << '\n';
    return 1;
}
