#pragma once

#include <cstdint>
#include <functional>
#include <string>
#include <unordered_map>
#include <vector>

namespace ime {
struct Segment {
    std::string text;
    size_t begin, end; // byte offsets in the query passed to the lookup
    int index;         // zero-based index in this suffix's Rime menu
};

struct Edit {
    std::string kind;
    size_t offset = 0;
    double cost = 0;
};

struct Suggestion {
    std::string text;
    std::string spelling;
    std::vector<Segment> parts;
    int original = -1; // -1 for generated phrases, otherwise the original commit index
    Edit edit;
    double score = 0;
};

// The lookup must not select or commit. 'end' is relative to its own query.
using Lookup = std::function<std::vector<Segment>(const std::string &, int)>;

struct Options {
    bool confirmed = false;
    size_t pinned = 0; // leading items explicitly protected by the caller
    bool correction = true;
};

class Search {
    std::unordered_map<std::string, double> costs;
    std::vector<uint64_t> joins, endings;
    double affinity(const std::string &left, const std::string &right) const;
    std::vector<Suggestion> correct(const std::string &, const Lookup &) const;

  public:
    explicit Search(const std::string &dict_dir);
    std::vector<Suggestion> expand(const std::string &keys, const std::vector<Segment> &original,
                                   const Lookup &lookup, Options options = {}) const;
};
} // namespace ime
