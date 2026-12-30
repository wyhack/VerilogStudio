// Incremental VCD value parser for Verilog Studio. The host owns all I/O and cancellation.
// This library is independent of Python, Qt and the operating system's file APIs.
#include <algorithm>
#include <cstdint>
#include <cstring>
#include <limits>
#include <memory>
#include <stdexcept>
#include <string>
#include <string_view>
#include <unordered_map>
#include <vector>

#ifdef _WIN32
#define VS_EXPORT extern "C" __declspec(dllexport)
#else
#define VS_EXPORT extern "C" __attribute__((visibility("default")))
#endif

namespace {
using std::size_t;
using std::string;
using view = std::string_view;
using stamp = std::uint64_t;
constexpr size_t max_field = 512 * 1024;
constexpr stamp max_tick = std::numeric_limits<stamp>::max();

enum Status {
    more = 0, end_of_window = 1, truncated = 2,
    bad_time = 3, out_of_range = 4, concatenated = 5, incomplete = 6,
    missing_code = 7, bad_bits = 8, over_limit = 9, oversized = 10,
    internal = 11, invalid_input = 12
};

inline bool space(unsigned char c) noexcept {
    return c == ' ' || (c >= '\t' && c <= '\r');
}

inline char lower(char c) noexcept {
    return (c >= 'A' && c <= 'Z') ? static_cast<char>(c + ('a' - 'A')) : c;
}

struct Track {
    std::vector<stamp> times;
    string lines;
    size_t offset = 0;

    void push(stamp tick, view value, bool before, stamp &events, stamp &payload) {
        if (!times.empty()) {
            const auto prior = view(lines).substr(offset);
            if (before || tick == times.back()) {
                times.back() = tick;
                if (value == prior) return;
                payload -= prior.size();
                lines.resize(offset);
            } else {
                if (value == prior) return;
                times.push_back(tick);
                ++events;
                lines.push_back('\n');
                offset = lines.size();
            }
        } else {
            times.push_back(tick);
            ++events;
        }
        lines.append(value.data(), value.size());
        payload += value.size();
    }
};

class Scanner {
public:
    // Never move this object after initialization. The symbol table borrows spans from keys.
    const string keys;
    std::unordered_map<view, size_t> lookup;
    std::vector<Track> tracks;
    stamp tick = 0, events = 0, payload = 0, raw_count = 0;
    const stamp first, last, event_limit, byte_limit;
    const bool whole;
    bool skipping = false, sealed = false;
    string carry, vector_token, converted;
    Status result = more;

    Scanner(view packed, size_t count, stamp begin, stamp finish, stamp max_events,
            stamp max_bytes, bool full)
        : keys(packed), tracks(count), first(begin), last(finish), event_limit(max_events),
          byte_limit(max_bytes), whole(full) {
        view names(keys);
        lookup.reserve(count);
        for (size_t index = 0; index < count; ++index) {
            const auto pos = names.find('\n');
            if (pos == view::npos || !pos || pos > 256 ||
                !lookup.emplace(names.substr(0, pos), index).second)
                throw std::invalid_argument("variable table");
            names.remove_prefix(pos + 1);
        }
        if (!names.empty()) throw std::invalid_argument("extra variable");
    }

    Status emit(size_t index, view value) {
        tracks[index].push(tick, value, tick < first, events, payload);
        ++raw_count;
        if (payload > byte_limit || (!whole && events > event_limit)) return over_limit;
        if (whole && raw_count >= event_limit) return truncated;
        return more;
    }

    Status vector_change(view key) {
        const auto found = lookup.find(key);
        if (found == lookup.end()) return more;
        const auto op = lower(vector_token[0]);
        if (op == 'b') {
            if (vector_token.size() == 1) return bad_bits;
            for (size_t i = 1; i < vector_token.size(); ++i) {
                char &bit = vector_token[i];
                bit = lower(bit);
                if (bit != '0' && bit != '1' && bit != 'x' && bit != 'z') return bad_bits;
            }
            return emit(found->second, view(vector_token).substr(1));
        }
        vector_token[0] = op;
        return emit(found->second, vector_token);
    }

    Status time_change(view token) {
        if (token.size() < 2 || token.size() > 21) return bad_time;
        stamp now = 0;
        for (size_t i = 1; i < token.size(); ++i) {
            if (token[i] < '0' || token[i] > '9') return bad_time;
            const auto digit = static_cast<stamp>(token[i] - '0');
            if (now > (max_tick - digit) / 10) return out_of_range;
            now = now * 10 + digit;
        }
        if (now < tick) return out_of_range;
        tick = std::min(now, last);
        return now > last ? end_of_window : more;
    }

    Status consume(view token) {
        if (skipping) {
            skipping = token != "$end";
            return more;
        }
        // Codes can themselves be '$', '#', 'b' or similar control-looking tokens.
        if (!vector_token.empty()) {
            const auto status = vector_change(token);
            vector_token.clear();
            return status;
        }
        const char op = lower(token[0]);
        switch (op) {
            case '#':
                return time_change(token);
            case '$':
                if (token == "$end" || token == "$dumpall" || token == "$dumpvars" ||
                    token == "$dumpon" || token == "$dumpoff" || token == "$dumpports") return more;
                if (token == "$var" || token == "$scope" || token == "$timescale") return concatenated;
                skipping = true;
                return more;
            case 's': case 'r': case 'b':
                vector_token.assign(token.data(), token.size());
                return more;
            case '0': case '1': case 'x': case 'z': {
                const auto it = lookup.find(token.substr(1));
                if (it == lookup.end()) return more;
                return emit(it->second, view(&op, 1));
            }
            default:
                return more;
        }
    }

    Status feed(view block, bool final) {
        if (sealed || result != more) return invalid_input;
        size_t pos = 0;
        if (!carry.empty() && !block.empty() && space(static_cast<unsigned char>(block[0]))) {
            const auto s = consume(carry);
            carry.clear();
            if (s != more) return s;
        }
        while (pos < block.size()) {
            while (pos < block.size() && space(static_cast<unsigned char>(block[pos]))) ++pos;
            const auto start = pos;
            while (pos < block.size() && !space(static_cast<unsigned char>(block[pos]))) ++pos;
            if (start == pos) break;
            const auto piece = block.substr(start, pos - start);
            if (carry.size() + piece.size() > max_field) return oversized;
            if (pos == block.size() && !final) {
                carry.append(piece.data(), piece.size());
                break;
            }
            Status s;
            if (carry.empty()) {
                s = consume(piece);
            } else {
                carry.append(piece.data(), piece.size());
                s = consume(carry);
                carry.clear();
            }
            if (s != more) return s;
        }
        if (final) {
            if (!carry.empty()) {
                const auto s = consume(carry);
                carry.clear();
                if (s != more) return s;
            }
            if (skipping) return incomplete;
            if (!vector_token.empty()) return missing_code;
            sealed = true;
        }
        return more;
    }
};
}  // namespace

VS_EXPORT std::uint32_t vs_wave_abi() noexcept { return 1; }

VS_EXPORT void* vs_wave_new(const char *keys, size_t length, size_t count,
                            stamp first, stamp last, stamp max_events, stamp max_payload,
                            int whole) noexcept {
    if (!keys || !count || count > 150000 || length > 257 * count || first > last) return nullptr;
    try {
        return new Scanner(view(keys, length), count, first, last, max_events, max_payload, whole != 0);
    } catch (...) {
        return nullptr;
    }
}

VS_EXPORT int vs_wave_feed(void *ctx, const char *data, size_t length, int final) noexcept {
    if (!ctx || !data) return invalid_input;
    auto &s = *static_cast<Scanner*>(ctx);
    try {
        s.result = s.feed(view(data, length), final != 0);
    } catch (...) {
        s.result = internal;
    }
    return s.result;
}

VS_EXPORT int vs_wave_summary(void *ctx, stamp *result) noexcept {
    if (!ctx || !result) return 0;
    const auto &s = *static_cast<Scanner*>(ctx);
    if ((!s.sealed && s.result == more) || s.result > truncated) return 0;
    result[0] = s.tick;
    result[1] = s.events;
    result[2] = s.raw_count;
    result[3] = s.payload;
    return 1;
}

// Both output spans belong to the reader and are valid until release(index) or delete(ctx).
VS_EXPORT int vs_wave_track(void *ctx, size_t index, const stamp **times, size_t *count,
                            const char **values, size_t *length) noexcept {
    if (!ctx || !times || !count || !values || !length) return 0;
    const auto &s = *static_cast<Scanner*>(ctx);
    if (index >= s.tracks.size() || (!s.sealed && s.result == more) || s.result > truncated) return 0;
    const auto &track = s.tracks[index];
    *times = track.times.data();
    *count = track.times.size();
    *values = track.lines.data();
    *length = track.lines.size();
    return 1;
}

VS_EXPORT void vs_wave_release(void *ctx, size_t index) noexcept {
    if (!ctx) return;
    auto &s = *static_cast<Scanner*>(ctx);
    if (index < s.tracks.size()) s.tracks[index] = Track{};
}

VS_EXPORT void vs_wave_delete(void *ctx) noexcept { delete static_cast<Scanner*>(ctx); }
