// Four per-session totals allow "ai-ime status" to distinguish scoring from
// promotion. No client names, input text, timestamps or per-key records.
class SessionCounts {
    int directory = -1, file = -1;
    std::string name;
    std::array<uint64_t, 4> totals{};

  public:
    void init() {
        auto *runtime = std::getenv("XDG_RUNTIME_DIR");
        if (!runtime || *runtime != '/')
            return;
        directory = open(runtime, O_DIRECTORY | O_CLOEXEC | O_NOFOLLOW | O_RDONLY);
        struct stat info{};
        struct statfs kind{};
        if (directory < 0 || fstat(directory, &info) || info.st_uid != getuid() ||
            (info.st_mode & 077) || fstatfs(directory, &kind) || kind.f_type != TMPFS_MAGIC)
            return;
        name = "ai-ime-" + std::to_string(getpid()) + ".counts";
        file = openat(directory, name.c_str(), O_CREAT | O_EXCL | O_CLOEXEC | O_NOFOLLOW | O_WRONLY,
                      0600);
        writeTotals();
    }

    void record(bool scored, bool changed, bool promoted) {
        ++totals[0];
        totals[1] += scored;
        totals[2] += changed;
        totals[3] += promoted;
        writeTotals();
    }

    ~SessionCounts() {
        if (file >= 0) {
            unlinkat(directory, name.c_str(), 0);
            close(file);
        }
        if (directory >= 0)
            close(directory);
    }

  private:
    void writeTotals() const {
        if (file >= 0) {
            auto n = pwrite(file, totals.data(), sizeof(totals), 0);
            (void)n;
        }
    }
};
