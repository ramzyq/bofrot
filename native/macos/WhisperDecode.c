#include <math.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include "whisper.h"

// Reject silence, short clicks, and very low-level room noise before loading the model.
static int enough_signal(const float *samples, int count) {
    const int block = 320; // 20 ms at 16 kHz.
    int active = 0;
    for (int start = 0; start + block <= count; start += block) {
        double sum = 0, squares = 0;
        for (int i = start; i < start + block; ++i) {
            const float s = samples[i];
            if (!isfinite(s) || s < -1.01f || s > 1.01f) return 0;
            sum += s;
            squares += s * s;
        }
        if (squares / block - (sum / block) * (sum / block) >= 0.000025) ++active;
    }
    return active >= 10; // at least 200 ms of energy, not just one transient
}

static void suppress_log(enum ggml_log_level level, const char *message, void *opaque) {
    (void)level; (void)message; (void)opaque;
}

static size_t read_model(void *stream, void *out, size_t size) { return fread(out, 1, size, stream); }
static bool model_eof(void *stream) { return feof(stream) != 0; }
static void close_model(void *stream) { fclose(stream); }

// Decode from the verification-opened inode; never reopen a user-supplied model path.
struct whisper_context *bofrot_whisper_open_fd(int fd) {
    if (fd < 0) return NULL;
    whisper_log_set(suppress_log, NULL);
    struct whisper_context_params params = whisper_context_default_params();
    params.use_gpu = false;
    int duplicate = dup(fd);
    if (duplicate < 0) return NULL;
    FILE *stream = fdopen(duplicate, "rb");
    if (stream == NULL) { close(duplicate); return NULL; }
    struct whisper_model_loader loader = {stream, read_model, model_eof, close_model};
    return whisper_init_with_params(&loader, params);
}

int bofrot_whisper_has_signal(const float *samples, int count) {
    // Match the shared recorder's 30-second hard cap.
    return samples && count >= 2400 && count <= 30 * 16000 && enough_signal(samples, count);
}

void bofrot_whisper_close(struct whisper_context *ctx) {
    if (ctx != NULL) whisper_free(ctx);
}

int bofrot_whisper_decode_context(struct whisper_context *ctx, const float *samples,
                                  int count, char *result, int capacity) {
    if (!ctx || !result || capacity < 2) return -1;
    result[0] = '\0';
    if (!bofrot_whisper_has_signal(samples, count)) return 0;
    struct whisper_full_params params = whisper_full_default_params(WHISPER_SAMPLING_GREEDY);
    params.n_threads = 4;
    params.language = "en";
    params.no_context = true;
    params.print_progress = false;
    params.print_realtime = false;
    params.print_timestamps = false;
    params.no_timestamps = true;
    params.suppress_nst = true;
    params.temperature = 0.0f;
    params.temperature_inc = 0.0f;
    if (whisper_full(ctx, params, samples, count) != 0) return -1;
    int used = 0, segments = whisper_full_n_segments(ctx);
    for (int i = 0; i < segments && used < capacity - 1; ++i) {
        const char *text = whisper_full_get_segment_text(ctx, i);
        if (text != NULL) {
            const int length = snprintf(result + used, (size_t)(capacity - used), "%s", text);
            if (length <= 0) break;
            used += length < capacity - used ? length : capacity - used - 1;
        }
    }
    return used > 0;
}
