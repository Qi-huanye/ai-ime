#include "search.hpp"
#include <algorithm>
#include <array>
#include <charconv>
#include <cmath>
#include <fstream>
#include <stdexcept>
#include <string_view>
#include <unordered_set>

namespace ime {
using namespace std;
namespace {
constexpr size_t beam = 8;
constexpr size_t max_keys = 32;
constexpr double inf = 1e6;

// Three BMP Chinese characters fit in a 64-bit integer. Invalid/non-BMP
// strings have no collocation bonus and still pass through the Rime menu.
uint64_t triple(string_view s) {
    if (s.size() != 9)
        return 0;
    uint64_t k = 0;
    for (int i = 0; i < 9; i += 3) {
        if ((s[i] & 0xf0) != 0xe0 || (s[i + 1] & 0xc0) != 0x80 || (s[i + 2] & 0xc0) != 0x80)
            return 0;
        k = (k << 16) | ((s[i] & 15) << 12) | ((s[i + 1] & 63) << 6) | (s[i + 2] & 63);
    }
    return k;
}

template <class T> void prune(vector<T> &paths, size_t limit) {
    stable_sort(paths.begin(), paths.end(),
                [](const T &a, const T &b) { return a.score > b.score; });
    unordered_set<string> seen;
    paths.erase(remove_if(paths.begin(), paths.end(),
                          [&](const auto &p) {
                              return seen.size() >= limit || !seen.insert(p.text).second;
                          }),
                paths.end());
}

bool phrase(string_view s) {
    if (s.size() < 6 || s.size() % 3)
        return false;
    for (size_t i = 0; i < s.size(); i += 3) {
        unsigned char lead = s[i];
        if (lead < 0xe4 || lead > 0xe9 || (lead == 0xe4 && (unsigned char)s[i + 1] < 0xb8))
            return false;
    }
    return true;
}

bool neighbor(char a, char b) {
    static const string rows[] = {"qwertyuiop", "asdfghjkl", "zxcvbnm"};
    static const double shift[] = {0, 0.25, 0.75};
    for (int i = 0; i < 3; ++i) {
        auto x = rows[i].find(a);
        if (x == string::npos)
            continue;
        for (int j = max(0, i - 1); j <= min(2, i + 1); ++j) {
            auto y = rows[j].find(b);
            if (y != string::npos && a != b && abs((x + shift[i]) - (y + shift[j])) <= 1)
                return true;
        }
    }
    return false;
}
const auto nearby = [] {
    array<string, 26> result;
    for (char a = 'a'; a <= 'z'; ++a)
        for (char b = 'a'; b <= 'z'; ++b)
            if (neighbor(a, b))
                result[a - 'a'] += b;
    return result;
}();
} // namespace

Search::Search(const string &dir) {
    // Build once from the installed public dictionaries, never from evaluation
    // prompts, userdb or live text. Two-column entries have no pronunciation.
    for (string name : {"8105", "base", "ext", "tencent"}) {
        ifstream file(dir + "/" + name + ".dict.yaml");
        if (!file)
            throw runtime_error("Missing Rime Ice dictionary: " + name);
        string line;
        while (getline(file, line)) {
            auto tab = line.find('\t');
            if (tab == string::npos || !tab || line.front() == '#')
                continue;
            if (tab >= 12) {
                auto left = triple(string_view(line).substr(0, 9));
                auto right = triple(string_view(line).substr(tab - 9, 9));
                if (left)
                    joins.push_back(left);
                if (right)
                    endings.push_back(right);
            }
            if (name != "base" && name != "8105")
                continue;
            auto last = line.find('\t', tab + 1);
            if (last == string::npos)
                continue;
            int f = 0;
            from_chars(line.data() + last + 1, line.data() + line.size(), f);
            if (f < 1000)
                continue;
            string spelling = line.substr(tab + 1, last - tab - 1);
            spelling.erase(remove(spelling.begin(), spelling.end(), ' '), spelling.end());
            if (spelling.empty() || spelling.size() > 18 ||
                spelling.find_first_not_of("abcdefghijklmnopqrstuvwxyz") != string::npos)
                continue;
            // Fewer, longer high-frequency words are better spelling evidence.
            double penalty = (name == "8105" ? 6.5 : 3.0) + log(1 + 500000.0 / f);
            auto [it, inserted] = costs.emplace(spelling, penalty);
            if (!inserted)
                it->second = min(it->second, penalty);
        }
    }
    sort(joins.begin(), joins.end());
    joins.erase(unique(joins.begin(), joins.end()), joins.end());
    joins.shrink_to_fit();
    sort(endings.begin(), endings.end());
    endings.shrink_to_fit();
    if (costs.empty())
        throw runtime_error("No spelling data");
}

double Search::affinity(const string &left, const string &right) const {
    if (left.size() < 6 || right.size() < 3)
        return 0;
    auto k = triple(left.substr(left.size() - 6) + right.substr(0, 3));
    auto range = equal_range(joins.begin(), joins.end(), k);
    double bonus = range.first != range.second ? 1.6 : 0;
    if (right.size() == 9) {
        auto tails = equal_range(endings.begin(), endings.end(), triple(right));
        bonus += min(1.5, 0.45 * log1p(tails.second - tails.first));
    }
    return bonus;
}

vector<Suggestion> Search::correct(const string &s, const Lookup &lookup) const {
    const size_t n = s.size();
    if (n < 4 || s.find_first_of("aeiouv") == string::npos)
        return {};
    vector<double> front(n + 1, inf), back(n + 1, inf);
    front[0] = back[n] = 0;
    for (size_t i = 0; i < n; ++i) {
        for (size_t j = i + 1; j <= min(n, i + 18); ++j) {
            auto p = costs.find(s.substr(i, j - i));
            if (p != costs.end())
                front[j] = min(front[j], front[i] + p->second);
        }
    }
    // Do not attempt corrections when a strong exact parse already exists.
    if (front[n] < 11)
        return {};
    for (size_t i = n; i-- > 0;) {
        for (size_t j = i + 1; j <= min(n, i + 18); ++j) {
            auto p = costs.find(s.substr(i, j - i));
            if (p != costs.end())
                back[i] = min(back[i], back[j] + p->second);
        }
    }
    // Only edit a span with exact parses on both sides. Score spellings first,
    // then query Rime for a bounded number of complete corrected strings.
    vector<Suggestion> proposals;
    for (size_t i = 0; i < n; ++i) {
        if (front[i] >= inf)
            continue;
        for (size_t j = i + 1; j <= min(n, i + 19); ++j) {
            if (back[j] >= inf)
                continue;
            if (front[i] + back[j] + 4.0 >= front[n])
                continue;
            string chunk = s.substr(i, j - i);
            auto consider = [&](const string &word, const char *kind, size_t offset, double cost) {
                auto it = costs.find(word);
                if (it == costs.end())
                    return;
                double total = front[i] + back[j] + it->second + cost;
                if (total >= front[n])
                    return;
                string changed = s.substr(0, i) + word + s.substr(j);
                proposals.push_back({changed, changed, {}, -1, {kind, i + offset, cost}, -total});
            };
            for (size_t k = 0; k <= chunk.size(); ++k) {
                string inserted = chunk;
                inserted.insert(k, 1, 'a');
                for (char c = 'a'; c <= 'z'; ++c) {
                    inserted[k] = c;
                    consider(inserted, "insert", k, 1.5);
                }
                if (k == chunk.size())
                    break;
                string shortened = chunk;
                shortened.erase(k, 1);
                consider(shortened, "delete", k, 1.5);
                if (k + 1 < chunk.size() && chunk[k] != chunk[k + 1]) {
                    swap(chunk[k], chunk[k + 1]);
                    consider(chunk, "transpose", k, 1.0);
                    swap(chunk[k], chunk[k + 1]);
                }
                char original = chunk[k];
                for (char c : nearby[original - 'a']) {
                    chunk[k] = c;
                    consider(chunk, "neighbor", k, 1.25);
                }
                chunk[k] = original;
            }
        }
    }
    prune(proposals, 3);
    vector<Suggestion> result;
    for (auto &p : proposals) {
        auto words = lookup(p.spelling, 1);
        if (words.empty() || words[0].end != p.spelling.size() || !phrase(words[0].text))
            continue;
        p.text = words[0].text;
        p.parts = {words[0]};
        // A common beginning AND ending give some independent support to
        // a corrected phrase. This is a soft bonus, not proof of membership.
        if (p.text.size() >= 12 &&
            binary_search(joins.begin(), joins.end(), triple(p.text.substr(0, 9))) &&
            binary_search(endings.begin(), endings.end(), triple(p.text.substr(p.text.size() - 9))))
            p.score += 2.0;
        result.push_back(move(p));
    }
    prune(result, 3);
    return result;
}

vector<Suggestion> Search::expand(const string &keys, const vector<Segment> &original,
                                  const Lookup &lookup, Options options) const {
    vector<Suggestion> raw;
    unordered_set<string> known;
    for (const auto &v : original) {
        raw.push_back({v.text, keys, {v}, v.index, {}, 0});
        known.insert(v.text);
    }
    size_t n = keys.size();
    if (options.confirmed || n < 4 || n > max_keys || raw.empty() ||
        keys.find_first_not_of("abcdefghijklmnopqrstuvwxyz") != string::npos)
        return raw;

    if (costs.count(keys) || count_if(original.begin(), original.end(),
                                      [&](auto &p) { return p.end == n && phrase(p.text); }) >= 3)
        return raw;

    // A suffix DAG uses the real unconsumed keys, independent of Hanzi length.
    // Memoizing the best continuations lets rare prefixes compete before pruning.
    vector<vector<Suggestion>> best(n + 1);
    vector<bool> visited(n + 1);
    int budget = 8;
    function<void(size_t)> solve = [&](size_t i) {
        if (visited[i] || (i && budget <= 0))
            return;
        visited[i] = true;
        if (i)
            --budget;
        auto menu = i ? lookup(keys.substr(i), 12) : original;
        for (auto part : menu) {
            if (part.end == 0 || part.end > n - i || !phrase(part.text))
                continue;
            part.begin = i;
            part.end += i;
            double base = -0.65 * log1p(part.index);
            if (part.end == n) {
                if (i)
                    best[i].push_back({part.text, keys, {part}, -1, {}, base});
                continue;
            }
            // Single-character edges remain available in Rime. Avoid producing
            // a large number of arbitrary one-character combinations.
            if (part.end - i < 2 || n - part.end < 2)
                continue;
            solve(part.end);
            for (const auto &tail : best[part.end]) {
                string text = part.text + tail.text;
                if (!i && known.count(text))
                    continue;
                double score =
                    base + tail.score - 1.25 + affinity(part.text, tail.parts.front().text);
                Suggestion s{text, keys, {part}, -1, {}, score};
                s.parts.insert(s.parts.end(), tail.parts.begin(), tail.parts.end());
                best[i].push_back(move(s));
            }
        }
        prune(best[i], beam);
    };
    solve(0);
    vector<Suggestion> extra;
    if (options.correction) {
        for (auto &p : correct(keys, lookup))
            if (known.insert(p.text).second)
                extra.push_back(move(p));
    }
    for (auto &p : best[0])
        if (known.insert(p.text).second)
            extra.push_back(move(p));
    // All original items keep their relative order and commit indices. A
    // conservative first page reserves the first four positions for Rime.
    bool ambiguous = keys.find_first_of("aeiouv") == string::npos;
    auto pos = min(raw.size(), max<size_t>(ambiguous ? 7 : 4, options.pinned));
    auto early = min<size_t>(2, extra.size());
    raw.insert(raw.begin() + pos, extra.begin(), extra.begin() + early);
    auto later = ambiguous ? pos + early : min(raw.size(), max<size_t>(12, pos + early));
    raw.insert(raw.begin() + later, extra.begin() + early, extra.end());
    return raw;
}
} // namespace ime
